"""Precio en directo a partir de las cuotas PREVIAS al partido, el minuto y el marcador (ADR 0010).

1. Las cuotas previas sin margen dan los goles esperados de cada equipo.
2. Los goles que faltan siguen una Poisson con la parte de partido que queda. El equipo que
   va perdiendo y el que va ganando tienen un factor propio, estimado con segundas partes.
3. `draw_logit` corrige que la Poisson independiente se queda corta en empates.

Qué está medido: solo el DESCANSO, el único momento intermedio con datos (marcador al
descanso y final). Entre medias se supone un ritmo constante dentro de cada parte, sin
comprobar. No hay datos de cuándo llegan las rojas: con expulsados no se da precio.
Nunca genera señales: no hay cuotas en directo con las que medir si hay valor.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import minimize_scalar
from scipy.stats import poisson

from footvalue.calibration.devig import devig_rows
from footvalue.models.dataset import load_dataset, odds_col
from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import MarketId

log = logging.getLogger(__name__)

FILE_NAME = "inplay.json"
HALF = 45
MAX_GOALS = 15
PRE_LINE = 2.5
SELS = ("home", "draw", "away")


@dataclass(frozen=True)
class InplayParams:
    first_half: float    # parte de los goles esperados que cae en la 1.ª parte
    second_half: float   # ídem en la 2.ª con empate en el marcador
    leading: float       # factor (log) del equipo que va ganando
    trailing: float      # factor (log) del equipo que va perdiendo
    draw_logit: float    # corrección del empate final (log de la razón)
    n_matches: int
    trained_until: str


@dataclass(frozen=True)
class InplayPrice:
    p: dict[str, float]            # 1X2 al final del partido
    over: dict[float, float]       # más de cada línea de goles totales
    remaining: tuple[float, float]  # goles que se esperan aún de cada equipo


# ------------------------------------------------------------------ goles esperados
def _pmf(rate: np.ndarray) -> np.ndarray:
    return poisson.pmf(np.arange(MAX_GOALS + 1)[None, :], np.asarray(rate, dtype=float)[:, None])


def _win_minus_loss(lh: np.ndarray, la: np.ndarray) -> np.ndarray:
    a, b = _pmf(lh), _pmf(la)
    home = (a[:, 1:] * np.cumsum(b, axis=1)[:, :-1]).sum(axis=1)
    return home - (b[:, 1:] * np.cumsum(a, axis=1)[:, :-1]).sum(axis=1)


def implied_rates(p_home, p_away, p_over) -> tuple[np.ndarray, np.ndarray]:
    """Goles esperados (local, visitante) que reproducen el más de 2,5 y la ventaja en 1X2."""
    p_home, p_away, p_over = (np.atleast_1d(np.asarray(x, dtype=float)) for x in (p_home, p_away, p_over))
    lo, hi = np.full(len(p_over), 0.05), np.full(len(p_over), 12.0)
    for _ in range(45):
        mid = (lo + hi) / 2
        low = poisson.sf(math.floor(PRE_LINE), mid) < p_over
        lo, hi = np.where(low, mid, lo), np.where(low, hi, mid)
    total, target = (lo + hi) / 2, p_home - p_away
    lo, hi = np.full(len(total), 0.005), np.full(len(total), 0.995)
    for _ in range(30):
        mid = (lo + hi) / 2
        low = _win_minus_loss(total * mid, total * (1 - mid)) < target
        lo, hi = np.where(low, mid, lo), np.where(low, hi, mid)
    share = (lo + hi) / 2
    return total * share, total * (1 - share)


# ------------------------------------------------------------------ precio
def _final_probs(rate_h: np.ndarray, rate_a: np.ndarray, diff: np.ndarray,
                 draw_logit: float) -> np.ndarray:
    """P(local, empate, visitante) al final, dada la diferencia de goles actual."""
    a, b = _pmf(rate_h), _pmf(rate_a)
    out = np.zeros((len(rate_h), 3))
    for i in range(MAX_GOALS + 1):
        for j in range(MAX_GOALS + 1):
            pr, final = a[:, i] * b[:, j], diff + i - j
            for col, hit in enumerate((final > 0, final == 0, final < 0)):
                out[:, col] += pr * hit
    out[:, 1] *= math.exp(draw_logit)
    return out / out.sum(axis=1, keepdims=True)


def _state(diff: np.ndarray, params: InplayParams) -> np.ndarray:
    return params.leading * (diff > 0) + params.trailing * (diff < 0)


def price(lh: float, la: float, minute: int, home_goals: int, away_goals: int,
          params: InplayParams, lines: list[float]) -> InplayPrice:
    """`minute`: 0 a 90. El 45 es el descanso. El añadido no se conoce: en el 90 no hay precio."""
    if not 0 <= minute < 2 * HALF:
        raise ValueError("el minuto debe estar entre 0 y 89")
    if home_goals < 0 or away_goals < 0:
        raise ValueError("el marcador no puede ser negativo")
    left = (params.first_half * max(HALF - minute, 0) / HALF
            + params.second_half * min(2 * HALF - minute, HALF) / HALF)
    diff = np.array([home_goals - away_goals])
    rh = np.array([lh]) * left * np.exp(_state(diff, params))
    ra = np.array([la]) * left * np.exp(_state(-diff, params))
    probs = _final_probs(rh, ra, diff, params.draw_logit)[0]
    scored = home_goals + away_goals
    over = {line: 1.0 if scored > line else float(poisson.sf(math.floor(line - scored), rh[0] + ra[0]))
            for line in lines}
    return InplayPrice(dict(zip(SELS, map(float, probs))), over, (float(rh[0]), float(ra[0])))


# ------------------------------------------------------------------ ajuste y medición
def halftime_frame(conn: sqlite3.Connection, config: AppConfig) -> pd.DataFrame:
    """Partidos con marcador al descanso, final y cuota media previa (Betbrain hasta 2018-19)."""
    df = load_dataset(conn)
    ht = pd.read_sql_query("SELECT match_id, home_goals_ht AS hh, away_goals_ht AS ha FROM match_stats "
                           "WHERE source = 'football_data'", conn)
    df = df.merge(ht, on="match_id")
    for sel in (*SELS, "over", "under"):
        df[f"q_{sel}"] = df[odds_col("market_avg", "pre_closing", sel)].fillna(
            df[odds_col("betbrain_avg", "pre_closing", sel)])
    keep = ["match_id", "league", "season", "match_date", "hg", "ag", "hh", "ha"]
    odds = [f"q_{s}" for s in (*SELS, "over", "under")]
    return with_rates(df[keep + odds].dropna().reset_index(drop=True), config)


def with_rates(df: pd.DataFrame, config: AppConfig) -> pd.DataFrame:
    # Proporcional y no Shin: aquí solo se busca la ventaja y el total, y es vectorizable.
    p = devig_rows(df[[f"q_{s}" for s in SELS]].to_numpy(float), "multiplicative")
    o = devig_rows(df[["q_over", "q_under"]].to_numpy(float),
                   config.market(MarketId.TOTAL_GOALS).devig_method.value)
    lh, la = implied_rates(p[:, 0], p[:, 2], o[:, 0])
    return df.assign(lh=lh, la=la)


def fit(train: pd.DataFrame) -> InplayParams:
    """Regresión de Poisson de los goles de la 2.ª parte y corrección del empate."""
    lead = (train["hh"] - train["ha"]).to_numpy(float)
    diff = np.concatenate([lead, -lead])
    y = np.concatenate([train["hg"] - train["hh"], train["ag"] - train["ha"]]).astype(float)
    rate = np.concatenate([train["lh"], train["la"]]).astype(float)
    x = np.column_stack([np.ones(len(diff)), diff > 0, diff < 0]).astype(float)
    beta = np.array([math.log(max(y.sum(), 1.0) / rate.sum()), 0.0, 0.0])
    for _ in range(25):
        mu = rate * np.exp(x @ beta)
        step = np.linalg.solve(x.T @ (x * mu[:, None]), x.T @ (y - mu))
        beta += step
        if np.abs(step).max() < 1e-10:
            break
    else:
        raise RuntimeError("el ajuste en directo no ha convergido")
    base = InplayParams(float((train["hh"] + train["ha"]).sum() / (train["lh"] + train["la"]).sum()),
                        float(np.exp(beta[0])), float(beta[1]), float(beta[2]), 0.0, len(train),
                        str(train["match_date"].max().date()))
    p = halftime_probs(train, base)[0]
    draw = (train["hg"] == train["ag"]).to_numpy()

    def nll(delta: float) -> float:
        norm = 1 + p[:, 1] * (math.exp(delta) - 1)
        return float(np.log(norm).sum() - delta * draw.sum())

    delta = minimize_scalar(nll, bounds=(-0.5, 0.5), method="bounded", options={"xatol": 1e-6}).x
    return InplayParams(**{**asdict(base), "draw_logit": float(delta)})


def halftime_probs(df: pd.DataFrame, params: InplayParams) -> tuple[np.ndarray, np.ndarray]:
    """(P 1X2, P más de 2,5) desde el descanso. No mira los goles finales."""
    diff = (df["hh"] - df["ha"]).to_numpy(float)
    rh = df["lh"].to_numpy() * params.second_half * np.exp(_state(diff, params))
    ra = df["la"].to_numpy() * params.second_half * np.exp(_state(-diff, params))
    scored = (df["hh"] + df["ha"]).to_numpy(float)
    over = np.where(scored > PRE_LINE, 1.0, poisson.sf(np.floor(PRE_LINE - scored), rh + ra))
    return _final_probs(rh, ra, diff, params.draw_logit), over


def _score_key(df: pd.DataFrame) -> pd.Series:
    return df["hh"].clip(upper=3).astype(int) * 10 + df["ha"].clip(upper=3).astype(int)


def _by_score(train: pd.DataFrame, test: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Referencia ingenua: qué pasó antes con ese mismo marcador al descanso."""
    key, new = _score_key(train), _score_key(test)
    cols = [np.where(hit, 1.0, 0.0) for hit in (train["hg"] > train["ag"], train["hg"] == train["ag"],
                                              train["hg"] < train["ag"],
                                              train["hg"] + train["ag"] > PRE_LINE)]
    g = pd.DataFrame(np.column_stack(cols)).groupby(key.to_numpy())
    n, total = g.size(), g.sum()
    p = total[[0, 1, 2]].add(1).div(n + 3, axis=0).reindex(new).fillna(1 / 3)
    o = total[3].add(1).div(n + 2).reindex(new).fillna(0.5)
    return p.to_numpy(), o.to_numpy()


def walk_forward(df: pd.DataFrame, min_train_seasons: int) -> pd.DataFrame:
    """Log-loss por partido; cada temporada se predice solo con partidos anteriores a su inicio."""
    out = []
    for season in sorted(df["season"].unique())[min_train_seasons:]:
        test = df[df["season"] == season]
        train = df[df["match_date"] < test["match_date"].min()]
        p, o = halftime_probs(test, fit(train))
        pn, on = _by_score(train, test)
        y = np.select([test["hg"] > test["ag"], test["hg"] == test["ag"]], [0, 1], 2)
        over = (test["hg"] + test["ag"] > PRE_LINE).to_numpy()
        live = (test["hh"] + test["ha"] < PRE_LINE).to_numpy()  # si ya está decidido, no cuenta
        rows = np.arange(len(test))

        def ll_ou(prob, over=over, live=live):
            q = np.clip(prob, 1e-9, 1 - 1e-9)
            return np.where(live, -np.where(over, np.log(q), np.log(1 - q)), np.nan)

        out.append(pd.DataFrame({
            "match_id": test["match_id"].to_numpy(), "season": season,
            "ll_1x2": -np.log(p[rows, y]), "ll_1x2_naive": -np.log(pn[rows, y]),
            "ll_ou": ll_ou(o), "ll_ou_naive": ll_ou(on), "p_draw": p[:, 1], "draw": y == 1,
            "p_home": p[:, 0], "home": y == 0, "p_over": np.where(live, o, np.nan),
            "over": np.where(live, over, np.nan)}))
    return pd.concat(out, ignore_index=True)


def summary(res: pd.DataFrame) -> dict:
    out: dict = {"partidos": len(res), "temporadas": [res["season"].min(), res["season"].max()]}
    for market in ("1x2", "ou"):
        d = (res[f"ll_{market}"] - res[f"ll_{market}_naive"]).dropna()
        half = 1.96 * d.std() / math.sqrt(len(d))
        out[market] = {"modelo": float(res[f"ll_{market}"].mean()),
                       "frecuencia": float(res[f"ll_{market}_naive"].mean()),
                       "diferencia": float(d.mean()), "ic": [float(d.mean() - half), float(d.mean() + half)],
                       "n": len(d)}
    for name in ("home", "draw", "over"):
        ok = res[f"p_{name}"].notna()
        out[f"sesgo_{name}"] = float(res.loc[ok, f"p_{name}"].mean() - res.loc[ok, name].astype(float).mean())
    return out


def run_backtest(conn: sqlite3.Connection, config: AppConfig, created_at: str) -> tuple[Path, dict]:
    df = halftime_frame(conn, config)
    metrics = summary(walk_forward(df, config.backtest.min_train_seasons))
    doc = {"created_at": created_at, "model_version": config.model.version,
           "params": asdict(fit(df)), "metrics": metrics}
    path = config.paths.models_dir / FILE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    return path, metrics


def load_params(config: AppConfig) -> tuple[InplayParams, dict] | None:
    path = config.paths.models_dir / FILE_NAME
    if not path.exists():
        return None
    doc = json.loads(path.read_text(encoding="utf-8"))
    return InplayParams(**doc["params"]), doc["metrics"]
