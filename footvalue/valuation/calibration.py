"""Calibración del encogimiento del EV y del umbral por mercado (`make calibrate-value`).

Pregunta empírica: si ves un EV pre-cierre de X frente a la línea sharp, ¿cuánto EV
queda medido contra el cierre? Con datos históricos (football-data):
  p_pre   = Pinnacle pre-cierre sin margen   (lo que sabrías al decidir)
  p_close = Pinnacle cierre sin margen       (mejor estimación de la probabilidad real)
  cuota   = máximo del mercado pre-cierre    (aproximación a una casa blanda)
  EV_pre = p_pre·cuota − 1 ;  EV_cierre = p_close·cuota − 1
Ajuste por mercado y tramo de cuota (MCO, EV_pre en (0, max]): EV_cierre ≈ a + b·EV_pre.
Umbral calibrado: menor EV encogido cuyo EV_cierre medio tiene IC inferior > 0.

LIMITACIÓN: medido con la mejor cuota del mercado y la línea del viernes; con Winamax
y decidiendo más cerca del partido la relación puede ser otra. Se recalibrará con
tus propias apuestas registradas (Fase 5).
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from footvalue.calibration.evaluate import sharp_probs
from footvalue.ingest.clock import iso, utc_now
from footvalue.models.dataset import load_dataset
from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import MarketId
from footvalue.valuation.ev import Shrinkage

log = logging.getLogger(__name__)

CALIBRATED_MARKETS = {MarketId.MATCH_ODDS_1X2.value: ("home", "draw", "away"),
                      MarketId.TOTAL_GOALS.value: ("over", "under")}
FILE_NAME = "value_calibration.json"


@dataclass(frozen=True)
class BucketFit:
    lo: float
    hi: float
    n: int
    intercept: float
    slope: float
    slope_se: float


def fit_shrinkage(ev_pre: np.ndarray, ev_close: np.ndarray, max_ev: float) -> tuple[float, float, float, int]:
    """MCO de EV_cierre sobre EV_pre en (0, max_ev]. Devuelve (a, b, se_b, n); b en [0, 1]."""
    m = (ev_pre > 0) & (ev_pre <= max_ev) & np.isfinite(ev_close)
    x, y = ev_pre[m], ev_close[m]
    n = int(m.sum())
    if n < 3:
        return 0.0, 0.0, np.inf, n
    X = np.column_stack([np.ones(n), x])
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    sigma2 = resid @ resid / max(n - 2, 1)
    cov = sigma2 * np.linalg.inv(X.T @ X)
    slope = float(np.clip(beta[1], 0.0, 1.0))
    return float(beta[0]), slope, float(np.sqrt(cov[1, 1])), n


def calibrated_threshold(ev_pre: np.ndarray, ev_close: np.ndarray, shrink_fn,
                         edges: list[float], z: float = 1.96) -> float | None:
    """Menor EV encogido (borde de tramo) a partir del cual EV_cierre medio > 0 con IC."""
    shr = np.array([shrink_fn(e) for e in ev_pre])
    for lo in edges:
        sel = shr >= lo
        if sel.sum() < 30:
            return None
        y = ev_close[sel]
        if y.mean() - z * y.std(ddof=1) / np.sqrt(len(y)) > 0:
            return float(lo)
    return None


def fit_market(ev_pre: np.ndarray, ev_close: np.ndarray, odds: np.ndarray, config: AppConfig) -> dict:
    """Encogimiento de un mercado, global y por tramo de cuota, y su umbral calibrado."""
    edges = config.backtest.odds_buckets
    a, b, se, n = fit_shrinkage(ev_pre, ev_close, config.value.calibration_max_ev)
    buckets = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        sel = (odds > lo) & (odds <= hi)
        ba, bb, bse, bn = fit_shrinkage(ev_pre[sel], ev_close[sel], config.value.calibration_max_ev)
        if bn >= config.value.calibration_min_n:
            buckets.append(asdict(BucketFit(lo, hi, bn, ba, bb, bse)))
    thr = calibrated_threshold(ev_pre, ev_close, Shrinkage(a, b, "mercado").apply,
                               [0.0, 0.005, 0.01, 0.015, 0.02, 0.03, 0.04, 0.05])
    return {"intercept": a, "slope": b, "slope_se": se, "n": n, "buckets": buckets,
            "calibrated_threshold": thr}


def build_calibration(conn: sqlite3.Connection, config: AppConfig) -> dict:
    df = load_dataset(conn)
    mx = pd.read_sql_query(
        "SELECT match_id, market, selection, odds FROM odds_snapshots WHERE bookmaker = 'market_max' "
        "AND snapshot_kind = 'pre_closing' AND (market = 'match_odds_1x2' OR "
        "(market = 'total_goals' AND line = 2.5))", conn)
    out = {"created_at": iso(utc_now()), "method": "MCO EV_cierre ~ EV_pre (cuota máx. del mercado; "
           "Pinnacle pre-cierre y cierre sin margen)", "markets": {}}
    for market, sels in CALIBRATED_MARKETS.items():
        method = config.market(MarketId(market)).devig_method.value
        pre = sharp_probs(df, "pinnacle", "pre_closing", market, method)
        close = sharp_probs(df, "pinnacle", "closing", market, method)
        odds = mx[mx["market"] == market].pivot_table(index="match_id", columns="selection",
                                                      values="odds")
        rows = []
        for s in sels:
            d = pd.DataFrame({"p_pre": pre[s], "p_close": close[s], "o": odds.get(s)}).dropna()
            rows.append(d)
        d = pd.concat(rows)
        ev_pre = (d["p_pre"] * d["o"] - 1).to_numpy()
        ev_close = (d["p_close"] * d["o"] - 1).to_numpy()
        fit = fit_market(ev_pre, ev_close, d["o"].to_numpy(), config)
        out["markets"][market] = fit
        log.info("Calibración %s: EV_cierre = %.4f + %.3f·EV_pre (n=%d), umbral calibrado %s",
                 market, fit["intercept"], fit["slope"], fit["n"], fit["calibrated_threshold"])
    return out


def save_calibration(calibration: dict, models_dir: Path) -> Path:
    models_dir.mkdir(parents=True, exist_ok=True)
    path = models_dir / FILE_NAME
    path.write_text(json.dumps(calibration, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def load_calibration(models_dir: Path) -> dict | None:
    path = models_dir / FILE_NAME
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def shrinkage_for(calibration: dict | None, market: str, odds: float, config: AppConfig) -> Shrinkage:
    """Tramo de cuota si tiene muestra; si no, el mercado; si no, el valor por defecto."""
    m = (calibration or {}).get("markets", {}).get(market)
    if m:
        for b in m["buckets"]:
            if b["lo"] < odds <= b["hi"]:
                return Shrinkage(b["intercept"], b["slope"],
                                 f"calibrado {market} cuota ({b['lo']:g}, {b['hi']:g}] n={b['n']}")
        return Shrinkage(m["intercept"], m["slope"], f"calibrado {market} (todas las cuotas)")
    return Shrinkage(config.value.default_shrink_intercept, config.value.default_shrink_slope,
                     "por defecto (sin datos de calibración: SUPUESTO)")


def threshold_for(calibration: dict | None, market: str, config: AppConfig) -> tuple[float, str]:
    floor = config.market(MarketId(market)).ev_threshold
    cal = ((calibration or {}).get("markets", {}).get(market) or {}).get("calibrated_threshold")
    if cal is None:
        return floor, f"suelo de config ({floor:.1%})"
    if cal > floor:
        return cal, f"calibrado ({cal:.1%} > suelo {floor:.1%})"
    return floor, f"suelo de config ({floor:.1%} ≥ calibrado {cal:.1%})"
