"""Métricas de rendimiento con intervalos de confianza.

  yield    = P&L / importe apostado (sin nulas)            IC bootstrap por apuesta
  ROI      = P&L / bankroll inicial
  acierto  = ganadas / (ganadas + perdidas) (medias = 0,5)  IC de Wilson
  CLV      = media de clv_sharp (y clv_close)               IC bootstrap
  drawdown = máxima caída de la curva de capital (por orden de liquidación)
Regla anti-overfitting: con menos de evaluation.min_bets_per_market apuestas en un
mercado, el resultado se marca como NO CONCLUYENTE.
"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.stats import norm

from footvalue.evaluation.clv import clv_table
from footvalue.schemas.config import AppConfig
from footvalue.valuation.ledger import bet_pnl

_SQL = """
SELECT d.decision_id, d.action, d.bookmaker, d.odds_offered, d.ev, d.ev_shrunk, d.stake_suggested,
       d.stake_real, d.reject_reason, d.decided_at, mo.market, mo.selection, mo.line,
       mo.match_id, c.code AS league, r.outcome, r.settled_at, r.settlement_source
FROM decisions d JOIN model_outputs mo USING (output_id)
JOIN matches m ON m.match_id = mo.match_id
JOIN competitions c ON c.competition_id = m.competition_id
LEFT JOIN results r ON r.decision_id = d.decision_id
"""


def bets_frame(conn: sqlite3.Connection, config: AppConfig) -> pd.DataFrame:
    df = pd.read_sql_query(_SQL, conn)
    if df.empty:
        return df
    df = df.merge(clv_table(conn, config), on="decision_id", how="left")
    commission = {b.id: b.exchange_commission for b in config.bookmakers.operating}
    df["commission"] = df["bookmaker"].map(commission).fillna(0.0)
    df["signal"] = df["stake_suggested"] > 0
    df["stake_actual"] = df["stake_real"].fillna(df["stake_suggested"])
    df["template"] = df["reject_reason"].str.extract(r"^\[(.*?)\]", expand=False)
    return df


def _pnl(df: pd.DataFrame, stake_col: str) -> pd.Series:
    return pd.Series([bet_pnl(s, o, r, c) for s, o, r, c in
                      zip(df[stake_col], df["odds_offered"], df["outcome"], df["commission"])],
                     index=df.index, dtype=float)


def wilson(k: float, n: float, z: float) -> tuple[float, float]:
    if n == 0:
        return (np.nan, np.nan)
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (centre - half, centre + half)


def _boot_ratio(num: np.ndarray, den: np.ndarray, n_boot: int, seed: int, level: float):
    if len(num) == 0 or den.sum() == 0:
        return (np.nan, np.nan)
    rng = np.random.default_rng(seed)
    n = len(num)
    stats = np.empty(n_boot)
    for i in range(n_boot):
        w = np.bincount(rng.integers(0, n, n), minlength=n)
        d = w @ den
        stats[i] = (w @ num) / d if d else np.nan
    a = (1 - level) / 2
    return tuple(np.nanquantile(stats, [a, 1 - a]))


def max_drawdown(pnl_in_order: np.ndarray, start: float) -> tuple[float, float]:
    """(caída máxima en €, en % del pico)."""
    if len(pnl_in_order) == 0:
        return 0.0, 0.0
    equity = start + np.cumsum(pnl_in_order)
    peaks = np.maximum.accumulate(np.concatenate([[start], equity]))[1:]
    dd = peaks - equity
    i = int(np.argmax(dd))
    return float(dd[i]), float(dd[i] / peaks[i]) if peaks[i] else 0.0


@dataclass
class Summary:
    label: str
    n_bets: int
    n_settled: int
    staked: float
    pnl: float
    yield_: float
    yield_ci: tuple[float, float]
    roi: float
    hit_rate: float
    hit_ci: tuple[float, float]
    clv_sharp: float
    clv_sharp_ci: tuple[float, float]
    n_clv: int
    clv_close: float
    drawdown_eur: float
    drawdown_pct: float
    conclusive: bool

    def as_row(self) -> dict:
        f = lambda x: None if x is None or (isinstance(x, float) and math.isnan(x)) else round(x, 4)  # noqa: E731
        return {"grupo": self.label, "apuestas": self.n_bets, "liquidadas": self.n_settled,
                "apostado €": round(self.staked, 2), "P&L €": round(self.pnl, 2),
                "yield": f(self.yield_), "yield IC": tuple(f(x) for x in self.yield_ci),
                "ROI s/ bankroll": f(self.roi), "acierto": f(self.hit_rate),
                "acierto IC": tuple(f(x) for x in self.hit_ci),
                "CLV sharp": f(self.clv_sharp), "CLV IC": tuple(f(x) for x in self.clv_sharp_ci),
                "n CLV": self.n_clv, "CLV vs cierre medio": f(self.clv_close),
                "drawdown €": round(self.drawdown_eur, 2), "drawdown %": f(self.drawdown_pct),
                "concluyente (≥ mín.)": "sí" if self.conclusive else "NO"}


def summarize(df: pd.DataFrame, label: str, stake_col: str, config: AppConfig) -> Summary:
    ev = config.evaluation
    z = float(norm.ppf(0.5 + ev.confidence_level / 2))
    settled = df[df["outcome"].notna()].copy()
    settled["pnl"] = _pnl(settled, stake_col)
    turnover = settled.loc[settled["outcome"] != "void", stake_col]
    pnl_arr = settled.loc[settled["outcome"] != "void", "pnl"].to_numpy()
    staked = float(turnover.sum())
    pnl = float(settled["pnl"].sum())
    wins = float((settled["outcome"] == "win").sum() + 0.5 * (settled["outcome"] == "half_win").sum())
    decided = float(((settled["outcome"] != "void")).sum())
    clv = df["clv_sharp"].dropna().to_numpy()
    clv_ci = _boot_ratio(clv, np.ones_like(clv), ev.bootstrap_samples, config.model.seed,
                         ev.confidence_level) if len(clv) else (np.nan, np.nan)
    order = settled.sort_values("settled_at", kind="mergesort")
    dd_eur, dd_pct = max_drawdown(order["pnl"].to_numpy(), config.bankroll.initial)
    yield_ci = _boot_ratio(pnl_arr, turnover.to_numpy(), ev.bootstrap_samples, config.model.seed,
                           ev.confidence_level)
    # Tener muchas apuestas no basta: si el intervalo incluye el 0, aún puede ser suerte.
    conclusive = len(turnover) >= ev.min_bets_per_market and (yield_ci[0] > 0 or yield_ci[1] < 0)
    return Summary(
        label=label, n_bets=len(df), n_settled=len(settled), staked=staked, pnl=pnl,
        yield_=pnl / staked if staked else np.nan,
        yield_ci=yield_ci,
        roi=pnl / config.bankroll.initial, hit_rate=wins / decided if decided else np.nan,
        hit_ci=wilson(wins, decided, z), clv_sharp=float(clv.mean()) if len(clv) else np.nan,
        clv_sharp_ci=clv_ci, n_clv=len(clv),
        clv_close=float(df["clv_close"].dropna().mean()) if df["clv_close"].notna().any() else np.nan,
        drawdown_eur=dd_eur, drawdown_pct=dd_pct, conclusive=conclusive)


def performance(conn: sqlite3.Connection, config: AppConfig) -> dict[str, pd.DataFrame]:
    """Tablas del informe: global y por mercado (lo que hiciste), y vetos."""
    df = bets_frame(conn, config)
    if df.empty:
        return {}
    accepted = df[df["action"] == "accepted"]
    out = {"global": pd.DataFrame([summarize(accepted, "tus apuestas (aceptadas)", "stake_actual",
                                             config).as_row()])}
    out["por_mercado"] = pd.DataFrame([summarize(g, m, "stake_actual", config).as_row()
                                       for m, g in accepted.groupby("market")])
    system = df[df["signal"]]
    vetoed = df[(df["action"] == "rejected") & df["signal"]]
    override = df[(df["action"] == "accepted") & ~df["signal"]]
    out["vetos"] = pd.DataFrame([
        summarize(df[(df["action"] == "accepted") & df["signal"]], "CON tus vetos (aceptadas con señal)",
                  "stake_suggested", config).as_row(),
        summarize(system, "SIN vetos (todas las señales del sistema)", "stake_suggested", config).as_row(),
        summarize(vetoed, "solo las VETADAS (hipotético)", "stake_suggested", config).as_row(),
        summarize(override, "aceptadas SIN señal (tu criterio)", "stake_actual", config).as_row(),
    ])
    out["vetos_por_motivo"] = pd.DataFrame([summarize(g, t, "stake_suggested", config).as_row()
                                            for t, g in vetoed.groupby("template")])
    pending = df[df["outcome"].isna() & ((df["action"] == "accepted") | df["signal"])]
    out["pendientes"] = pending[["decision_id", "league", "match_id", "market", "selection", "line",
                                 "action", "decided_at"]]
    return out
