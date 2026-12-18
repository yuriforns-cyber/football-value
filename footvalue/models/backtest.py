"""Backtest con validación temporal (walk-forward), nunca aleatoria.

Por liga: se reentrena cada `refit_every_days`. Para el bloque [d, d + paso) los
modelos se ajustan SOLO con partidos de fecha < d, y el bloque se predice
viendo únicamente sus columnas pre-partido (`pre_match_view`). Los resultados
del bloque se adjuntan después, solo para puntuar.
Las primeras `min_train_seasons` temporadas de cada liga son solo de entrenamiento.
"""

from __future__ import annotations

import logging
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass

import numpy as np
import pandas as pd

from footvalue.models.counts import card_points, fit_count_model
from footvalue.models.dataset import ODDS_BOOKS, Timing, column_registry, pre_match_view
from footvalue.models.goals import fit_goals
from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import MarketId

log = logging.getLogger(__name__)

PRED_COLUMNS = ["match_id", "market", "selection", "line", "p_model", "p_naive"]


@dataclass(frozen=True)
class BacktestOptions:
    """Variantes para ablaciones (medir el efecto de cada variable fuera de muestra)."""

    use_rest: bool | None = None
    xg_weight: float | None = None
    prior_sd: float | None = None
    half_life_days: float | None = None
    use_pace: bool | None = None
    use_fouls_offset: bool | None = None
    count_models: bool = True
    end: pd.Timestamp | None = None  # para ventanas de validación (ajuste de hiperparámetros)


def _apply_options(config: AppConfig, opts: BacktestOptions) -> AppConfig:
    m = config.model
    goals = m.goals.model_copy(update={k: v for k, v in (("use_rest", opts.use_rest),
                                                         ("prior_sd", opts.prior_sd)) if v is not None})
    cards = m.cards.model_copy(update={} if opts.use_fouls_offset is None
                               else {"use_fouls_offset": opts.use_fouls_offset})
    corners = m.corners.model_copy(update={} if opts.use_pace is None else {"use_pace": opts.use_pace})
    upd = {"goals": goals, "cards": cards, "corners": corners}
    if opts.xg_weight is not None:
        upd["xg_weight"] = opts.xg_weight
    if opts.half_life_days is not None:
        upd["time_decay_half_life_days"] = opts.half_life_days
    return config.model_copy(update={"model": m.model_copy(update=upd)})


def test_start(df: pd.DataFrame, min_train_seasons: int) -> pd.Timestamp | None:
    seasons = sorted(df["season"].unique())
    if len(seasons) <= min_train_seasons:
        return None
    return df.loc[df["season"] == seasons[min_train_seasons], "match_date"].min()


def _lines(config: AppConfig, market: MarketId) -> list[float]:
    m = config.market(market)
    return list(m.lines) if m.enabled else []


def _naive_over(train: pd.DataFrame, total: pd.Series, lines: list[float], as_of) -> dict:
    recent = total[(train["match_date"] >= as_of - pd.Timedelta(days=365)) & total.notna()]
    if len(recent) < 30:
        return {line: np.nan for line in lines}
    return {line: float((recent > line).mean()) for line in lines}


def predict_block(block_pre: pd.DataFrame, train: pd.DataFrame, as_of: pd.Timestamp,
                  config: AppConfig, warm: dict) -> list[tuple]:
    """Ajusta con `train` (fecha < as_of) y predice `block_pre` (solo columnas pre-partido)."""
    reg = column_registry()
    leaked = [c for c in block_pre.columns if reg.get(c) != Timing.PRE_MATCH]
    if leaked:
        raise AssertionError(f"el bloque a predecir trae columnas no pre-partido: {leaked}")
    if (train["match_date"] >= as_of).any():
        raise AssertionError("el entrenamiento contiene partidos del bloque o posteriores")

    goals = fit_goals(train, as_of, config.model, warm.get("goals"))
    warm["goals"] = goals
    counts = {}
    if warm.get("_count_models", True):
        for kind in ("cards", "corners"):
            counts[kind] = fit_count_model(kind, train, as_of, goals, config, warm.get(kind))
            if counts[kind] is not None:
                warm[kind] = counts[kind]

    ou_lines = _lines(config, MarketId.TOTAL_GOALS)
    card_lines = _lines(config, MarketId.TOTAL_CARDS)
    corner_lines = _lines(config, MarketId.TOTAL_CORNERS)
    tr_goals = train["hg"] + train["ag"]
    naive_1x2 = {
        "home": float((train["hg"] > train["ag"]).mean()),
        "draw": float((train["hg"] == train["ag"]).mean()),
        "away": float((train["hg"] < train["ag"]).mean()),
    }
    naive_ou = _naive_over(train, tr_goals, ou_lines, as_of)
    tr_cards = card_points(train["hy"] + train["ay"], train["hr"] + train["ar"], train["league"], config)
    naive_cards = _naive_over(train, tr_cards, card_lines, as_of)
    naive_corners = _naive_over(train, train["hc"] + train["ac"], corner_lines, as_of)

    rows: list[tuple] = []
    lh_all, la_all = goals.rates_vec(block_pre["home_id"].to_numpy(), block_pre["away_id"].to_numpy(),
                                     block_pre["rest_home"].to_numpy(), block_pre["rest_away"].to_numpy())
    for i, r in enumerate(block_pre.itertuples(index=False)):
        lh, la = float(lh_all[i]), float(la_all[i])
        probs = goals.market_probs(lh, la, ou_lines)
        for sel in ("home", "draw", "away"):
            rows.append((r.match_id, MarketId.MATCH_ODDS_1X2.value, sel, np.nan, probs[sel],
                         naive_1x2[sel]))
        for line in ou_lines:
            rows.append((r.match_id, MarketId.TOTAL_GOALS.value, "over", line,
                         probs[f"over_{line}"], naive_ou[line]))
        for kind, market, lines, naive in (
                ("cards", MarketId.TOTAL_CARDS, card_lines, naive_cards),
                ("corners", MarketId.TOTAL_CORNERS, corner_lines, naive_corners)):
            model = counts.get(kind)
            if model is None or not lines:
                continue
            referee = r.referee_id if kind == "cards" else None
            over = model.over_probs(r.home_id, r.away_id, lh, la, lines,
                                    None if pd.isna(referee) else referee)
            for line in lines:
                rows.append((r.match_id, market.value, "over", line, over[line], naive[line]))
    return rows


def run_league(df: pd.DataFrame, config: AppConfig, opts: BacktestOptions = BacktestOptions(),
               start: pd.Timestamp | None = None, end: pd.Timestamp | None = None) -> pd.DataFrame:
    """Predicciones fuera de muestra de una liga. `df` contiene solo esa liga."""
    config = _apply_options(config, opts)
    df = df.sort_values(["match_date", "match_id"], kind="mergesort").reset_index(drop=True)
    first = test_start(df, config.backtest.min_train_seasons)
    if first is None:
        return pd.DataFrame(columns=[*PRED_COLUMNS, "refit_date"])
    first = max(first, start) if start is not None else first
    end = end if end is not None else opts.end
    last = df["match_date"].max() if end is None else min(end, df["match_date"].max())
    step = pd.Timedelta(days=config.backtest.refit_every_days)
    warm: dict = {"_count_models": opts.count_models}
    out = []
    d = first
    while d <= last:
        block = df[(df["match_date"] >= d) & (df["match_date"] < d + step)]
        if len(block):
            train = df[df["match_date"] < d]
            rows = predict_block(pre_match_view(block), train, d, config, warm)
            frame = pd.DataFrame(rows, columns=PRED_COLUMNS)
            frame["refit_date"] = d
            out.append(frame)
        d += step
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame(
        columns=[*PRED_COLUMNS, "refit_date"])


def _worker(args):
    from threadpoolctl import threadpool_limits

    league, df, config, opts = args
    with threadpool_limits(limits=1):  # evita sobresuscripción de hilos BLAS entre procesos
        preds = run_league(df, config, opts)
    preds.insert(0, "league", league)
    return preds


def run_backtest(df: pd.DataFrame, config: AppConfig, opts: BacktestOptions = BacktestOptions(),
                 leagues: list[str] | None = None) -> pd.DataFrame:
    """Todas las ligas (en paralelo si workers > 1; el resultado no depende de ello)."""
    codes = [c for c in sorted(df["league"].unique()) if not leagues or c in leagues]
    tasks = [(c, df[df["league"] == c], config, opts) for c in codes]
    if config.backtest.workers > 1 and len(tasks) > 1:
        with ProcessPoolExecutor(max_workers=config.backtest.workers) as pool:
            parts = list(pool.map(_worker, tasks))
    else:
        parts = [_worker(t) for t in tasks]
    preds = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    return preds


def attach_outcomes(preds: pd.DataFrame, df: pd.DataFrame, config: AppConfig) -> pd.DataFrame:
    """Añade el resultado (0/1) DESPUÉS de predecir. NaN si falta el dato."""
    m = df.set_index("match_id")
    out = preds.copy()
    hg, ag = out["match_id"].map(m["hg"]), out["match_id"].map(m["ag"])
    goals = hg + ag
    cards = pd.Series(card_points(out["match_id"].map(m["hy"]) + out["match_id"].map(m["ay"]),
                                  out["match_id"].map(m["hr"]) + out["match_id"].map(m["ar"]),
                                  out["match_id"].map(m["league"]), config), index=out.index)
    corners = out["match_id"].map(m["hc"]) + out["match_id"].map(m["ac"])
    y = pd.Series(np.nan, index=out.index)
    is_1x2 = out["market"] == MarketId.MATCH_ODDS_1X2.value
    for sel, cond in (("home", hg > ag), ("draw", hg == ag), ("away", hg < ag)):
        mask = is_1x2 & (out["selection"] == sel) & hg.notna() & ag.notna()
        y[mask] = cond[mask].astype(float)
    for market, total in ((MarketId.TOTAL_GOALS, goals), (MarketId.TOTAL_CARDS, cards),
                          (MarketId.TOTAL_CORNERS, corners)):
        mask = out["market"] == market.value
        y[mask] = np.where(total[mask].notna(), (total[mask] > out.loc[mask, "line"]).astype(float),
                           np.nan)
    out["y"] = y
    for col in ("season", "match_date", "home_id", "away_id"):
        out[col] = out["match_id"].map(m[col])
    return out


__all__ = ["BacktestOptions", "ODDS_BOOKS", "attach_outcomes", "run_backtest", "run_league"]
