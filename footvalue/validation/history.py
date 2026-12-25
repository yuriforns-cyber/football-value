"""Backtest de rentabilidad con cuotas previas reales y sin información del futuro.

Tres periodos separados, para cada temporada de prueba S (desde validation.test_from):
  entrenamiento  los modelos se reajustan cada semana solo con partidos anteriores
                 (predicciones guardadas por `make backtest`);
  calibración    el peso modelo/mercado y el encogimiento del EV salen solo de temporadas
                 anteriores a S;
  prueba         S: aquí no se ajusta nada, solo se mide.
La decisión usa cuotas PREVIAS. El cierre solo sirve para medir el CLV.

Métodos (de dónde sale la probabilidad):
  propio    solo el modelo de Footvalue
  pinnacle  la regla del escáner: mezcla calibrada con Pinnacle
  mercado   la regla de la ficha: mezcla calibrada con la media del mercado
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import norm

from footvalue.calibration.evaluate import SELS, events, sharp_probs
from footvalue.models.dataset import load_dataset
from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import MarketId
from footvalue.validation import stats
from footvalue.valuation import calibration as cal

log = logging.getLogger(__name__)

METHODS = ("propio", "pinnacle", "mercado")
BEST, AVERAGE = "mejor_cuota", "cuota_media"   # no son casas: referencias del mercado
AGGREGATES = {BEST: "market_max", AVERAGE: "market_avg"}
ONE_X_TWO, GOALS = MarketId.MATCH_ODDS_1X2.value, MarketId.TOTAL_GOALS.value
UNPRICED = (MarketId.TOTAL_CARDS.value, MarketId.TOTAL_CORNERS.value)


class NoBacktest(RuntimeError):
    """Falta un backtest con predicciones guardadas."""


@dataclass
class Backtest:
    run_id: str
    created_at: str
    dataset_hash: str
    model_version: str
    preds: pd.DataFrame
    weights: dict[str, dict[str, float]]   # mercado -> temporada -> w elegido con datos previos


def _latest(config: AppConfig) -> tuple[Path, dict]:
    """Carpeta y manifiesto del último `make backtest` de todas las ligas activas."""
    wanted = {lg.code for lg in config.enabled_leagues}
    for folder in sorted((config.paths.reports_dir / "backtest").glob("*"), reverse=True):
        files = [folder / n for n in ("manifest.json", "metrics.json", "predictions.csv.gz")]
        if not all(f.exists() for f in files):
            continue
        manifest = json.loads(files[0].read_text(encoding="utf-8"))
        if not wanted <= set(manifest["leagues"]):
            continue
        return folder, manifest
    raise NoBacktest("no hay ningún backtest completo guardado: ejecuta `make backtest`")


def latest_backtest_id(config: AppConfig) -> str:
    return _latest(config)[1]["run_id"]


def latest_backtest(config: AppConfig) -> Backtest:
    folder, manifest = _latest(config)
    metrics = json.loads((folder / "metrics.json").read_text(encoding="utf-8"))
    weights = {m: (metrics["markets"].get(m, {}).get("blend") or {}).get("w_by_season") or {}
               for m in SELS}
    return Backtest(manifest["run_id"], manifest["created_at"], manifest["dataset_hash"],
                    manifest["model_version"], pd.read_csv(folder / "predictions.csv.gz"), weights)


def season_weight(weights: dict[str, float], season: str) -> float:
    """w elegido para esa temporada con datos anteriores. Si la temporada no tiene línea de
    Pinnacle, el último elegido antes de ella."""
    known = [s for s in weights if s <= season]
    if not known:
        raise NoBacktest(f"el backtest no eligió ningún peso antes de {season}")
    return float(weights[max(known)])


# ------------------------------------------------------------------ probabilidades y cuotas
def _long(probs: pd.DataFrame, name: str) -> pd.DataFrame:
    return probs.rename_axis("match_id").reset_index().melt(
        "match_id", var_name="selection", value_name=name)


def market_probs(df: pd.DataFrame, config: AppConfig) -> pd.DataFrame:
    """Por partido, mercado y selección: referencias previas y cierre, sin margen."""
    out = []
    for market in SELS:
        method = config.market(MarketId(market)).devig_method.value
        needed = [("pinnacle", "pre_closing"), ("market_avg", "pre_closing"), ("pinnacle", "closing"),
                  *((book, "closing") for book in config.evaluation.sharp_close_priority)]
        probs = {key: sharp_probs(df, *key, market, method) for key in dict.fromkeys(needed)}
        pinnacle = probs["pinnacle", "pre_closing"]
        frame = _long(pinnacle, "p_pinnacle")
        frame["p_media"] = _long(probs["market_avg", "pre_closing"], "x")["x"]
        frame["p_pinnacle_cierre"] = _long(probs["pinnacle", "closing"], "x")["x"]
        close = pd.DataFrame(np.nan, index=pinnacle.index, columns=pinnacle.columns)
        for book in config.evaluation.sharp_close_priority:
            source = probs[book, "closing"]
            # Una sola fuente por partido: no se mezclan selecciones de casas distintas.
            full = close.isna().all(axis=1) & source.notna().all(axis=1)
            close[full] = source[full]
        frame["p_cierre"] = _long(close, "x")["x"]
        frame["market"] = market
        out.append(frame)
    return pd.concat(out, ignore_index=True)


def expand_under(preds: pd.DataFrame) -> pd.DataFrame:
    """Las predicciones de goles guardan solo «más de»; se añade la contraria."""
    keep = ["match_id", "league", "season", "match_date", "market", "selection", "line", "p_model",
            "p_naive", "y"]
    p = preds.loc[preds["market"].isin(SELS), keep]
    under = p[p["market"] == GOALS].copy()
    under["selection"] = "under"
    under[["p_model", "p_naive", "y"]] = 1 - under[["p_model", "p_naive", "y"]]
    return pd.concat([p, under], ignore_index=True)


def load_prices(conn: sqlite3.Connection, config: AppConfig) -> pd.DataFrame:
    """Cuotas PREVIAS por casa: match_id, market, selection, house, odds."""
    books = {v: k for k, v in AGGREGATES.items()}
    agg = pd.read_sql_query(
        "SELECT match_id, market, selection, bookmaker AS house, odds FROM odds_snapshots WHERE "
        f"bookmaker IN ({','.join('?' * len(books))}) AND snapshot_kind = 'pre_closing' AND "
        "(market = 'match_odds_1x2' OR (market = 'total_goals' AND line = 2.5))", conn,
        params=list(books))
    agg["house"] = agg["house"].map(books)
    wide = pd.read_sql_query(
        "SELECT match_id, market, bookmaker AS house, odds_home AS home, odds_draw AS draw, "
        "odds_away AS away, odds_over AS over, odds_under AS under FROM house_odds "
        "WHERE snapshot_kind = 'pre_closing'", conn)
    wide = wide[wide["house"].isin(config.validation.houses)]
    long = wide.melt(["match_id", "market", "house"], var_name="selection", value_name="odds").dropna(
        subset=["odds"])
    return pd.concat([agg, long[agg.columns]], ignore_index=True)


# ------------------------------------------------------------------ calibración por temporada
def shrinkage_by_season(probs: pd.DataFrame, prices: pd.DataFrame, seasons: pd.Series,
                        test_seasons: list[str], config: AppConfig) -> dict[str, dict]:
    """Encogimiento del EV para cada temporada, ajustado SOLO con temporadas anteriores."""
    best = prices[prices["house"] == BEST]
    d = best.merge(probs, on=["match_id", "market", "selection"]).dropna(
        subset=["p_pinnacle", "p_pinnacle_cierre"])
    d["season"] = d["match_id"].map(seasons)
    d["pre"], d["close"] = d["p_pinnacle"] * d["odds"] - 1, d["p_pinnacle_cierre"] * d["odds"] - 1
    out = {}
    for season in test_seasons:
        past = d[d["season"] < season]
        doc = {}
        for market in SELS:
            m = past[past["market"] == market]
            doc[market] = cal.fit_market(m["pre"].to_numpy(), m["close"].to_numpy(),
                                         m["odds"].to_numpy(), config)
        out[season] = {"markets": doc, "ajustado_hasta": past["season"].max() if len(past) else None}
    return out


def _shrink(bets: pd.DataFrame, documents: dict[str, dict], config: AppConfig) -> pd.Series:
    out = pd.Series(np.nan, index=bets.index)
    edges = [0.0, *config.backtest.odds_buckets, np.inf]
    for (season, market, _), g in bets.groupby(["season", "market", pd.cut(bets["odds"], sorted(set(edges)))],
                                               observed=True):
        s = cal.shrinkage_for(documents[season], market, float(g["odds"].iloc[0]), config)
        out[g.index] = np.where(g["ev_bruto"] <= 0, g["ev_bruto"],
                                np.minimum(g["ev_bruto"], s.intercept + s.slope * g["ev_bruto"]))
    return out


# ------------------------------------------------------------------ apuestas simuladas
def simulate(frame: pd.DataFrame, prices: pd.DataFrame, documents: dict[str, dict],
             config: AppConfig) -> pd.DataFrame:
    """Todas las señales que habría dado cada método en cada casa, con los filtros de la app."""
    priced = prices.merge(frame, on=["match_id", "market", "selection"])
    out = []
    for method in METHODS:
        b = priced[priced[method].notna()].copy()
        b["ev_bruto"] = b[method] * b["odds"] - 1
        b = b[(b["ev_bruto"] > 0) & (b["ev_bruto"] <= config.scanner.max_plausible_ev)]
        b["ev"] = _shrink(b, documents, config)
        limits = {}
        for (season, market), _ in b.groupby(["season", "market"]):
            m = config.market(MarketId(market))
            limits[season, market] = (m.min_odds, m.max_odds,
                                      cal.threshold_for(documents[season], market, config)[0])
        if b.empty:
            continue
        lo, hi, thr = np.array([limits[k] for k in zip(b["season"], b["market"])]).T
        b = b[(b["odds"] >= lo) & (b["odds"] <= hi) & (b["ev"] >= thr)]
        out.append(b.assign(method=method, p=b[method], clv=b["odds"] * b["p_cierre"] - 1))
    cols = ["method", "house", "market", "selection", "line", "league", "season", "match_id",
            "match_date", "odds", "p", "p_cierre", "ev_bruto", "ev", "clv", "y"]
    return pd.concat(out, ignore_index=True)[cols] if out else pd.DataFrame(columns=cols)


# ------------------------------------------------------------------ calidad de las probabilidades
def _paired(a: pd.DataFrame, b: pd.DataFrame, level: float) -> list[float]:
    d = (a.groupby("match_id")["ll"].mean() - b.groupby("match_id")["ll"].mean()).to_numpy()
    half = norm.ppf(0.5 + level / 2) * d.std(ddof=1) / np.sqrt(len(d))
    return [float(d.mean()), float(d.mean() - half), float(d.mean() + half)]


def quality(frame: pd.DataFrame, columns: dict[str, str], reference: str, config: AppConfig) -> list[dict]:
    """Brier, log-loss y calibración de cada método en los MISMOS partidos."""
    ok = frame[list(columns.values())].notna().all(axis=1) & frame["y"].notna()
    size = frame.assign(ok=ok).groupby(["match_id", "line"], dropna=False)["ok"].transform("all")
    f = frame[ok & size]
    if f.empty:
        return []
    level = config.evaluation.confidence_level
    # En «más/menos» las dos filas son el mismo suceso: se puntúa una.
    scored = f[f["selection"] != "under"]
    ref = events(scored, columns[reference])
    out = []
    for name, col in columns.items():
        ev = events(scored, col)
        c = stats.calibration(scored[col].to_numpy(), scored["y"].to_numpy(),
                              scored["match_id"].to_numpy(), config.backtest.reliability_bins, level)
        out.append({"metodo": name, "partidos": int(ev["match_id"].nunique()),
                    "log_loss": float(ev["ll"].mean()), "brier": float(ev["brier"].mean()),
                    "vs_referencia": None if name == reference else _paired(ev, ref, level),
                    "referencia": reference, "problema": stats.calibration_problem(c, config), **c})
    return sorted(out, key=lambda r: r["log_loss"])


# ------------------------------------------------------------------ todo junto
def build(conn: sqlite3.Connection, config: AppConfig, backtest: Backtest) -> tuple[dict, pd.DataFrame]:
    df = load_dataset(conn)
    start = config.validation.test_from
    seasons = df.set_index("match_id")["season"]
    preds = expand_under(backtest.preds)
    preds = preds[(preds["season"] >= start) & preds["y"].notna()]
    tests = sorted(preds["season"].unique())
    if not tests:
        raise NoBacktest(f"el backtest no tiene predicciones desde {start}")
    probs, prices = market_probs(df, config), load_prices(conn, config)
    documents = shrinkage_by_season(probs, prices, seasons, tests, config)
    frame = preds.merge(probs, on=["match_id", "market", "selection"], how="left")
    w = np.array([season_weight(backtest.weights[m], s) for m, s in zip(frame["market"], frame["season"])])
    frame["propio"] = frame["p_model"]
    frame["pinnacle"] = w * frame["p_model"] + (1 - w) * frame["p_pinnacle"]
    frame["mercado"] = w * frame["p_model"] + (1 - w) * frame["p_media"]
    bets = simulate(frame, prices, documents, config)

    names = {"propio": "propio", "pinnacle": "pinnacle", "mercado": "mercado",
             "cierre de Pinnacle": "p_pinnacle_cierre", "frecuencia de la liga": "p_naive"}
    calib = {m: quality(frame[frame["market"] == m], names, "pinnacle", config) for m in SELS}
    raw = backtest.preds[(backtest.preds["season"] >= start) & backtest.preds["y"].notna()]
    for m in UNPRICED:
        f = raw[raw["market"] == m]
        if "p_recal" in f and f["p_recal"].notna().any():
            calib[m] = quality(f, {"propio": "p_recal", "frecuencia de la liga": "p_naive"},
                               "frecuencia de la liga", config)
    offered = prices.merge(frame[["match_id", "market", "selection"]]).groupby(
        ["house", "market"])["match_id"].nunique().rename("partidos_con_cuota").reset_index()
    summary = stats.grouped(bets, ["method", "house", "market"], config)
    for r in summary:
        r["partidos_con_cuota"] = int(offered.loc[(offered["house"] == r["house"]) & (
            offered["market"] == r["market"]), "partidos_con_cuota"].iloc[0])
    curves = [{"method": m, "house": h} | stats.bankroll_curve(g, config)
              for (m, h), g in bets.groupby(["method", "house"])]
    result = {
        "backtest": {"run_id": backtest.run_id, "created_at": backtest.created_at,
                     "model_version": backtest.model_version, "dataset_hash": backtest.dataset_hash},
        "periodos": {"prueba": tests, "calibracion": {
            s: {"hasta": documents[s]["ajustado_hasta"],
                "peso_modelo": {m: season_weight(backtest.weights[m], s) for m in SELS}} for s in tests}},
        "resumen": summary,
        "por_metodo": stats.grouped(bets, ["method", "house"], config),
        "por_liga": stats.grouped(bets, ["method", "house", "league"], config),
        "por_temporada": stats.grouped(bets, ["method", "house", "season"], config),
        "bankroll": curves, "calibracion": calib,
    }
    return result, bets
