"""Validación de las señales reales: detectadas antes del partido y guardadas en papel.

Usa la cuota guardada al detectar, nunca una posterior. Nada de aquí se mezcla con el
backtest: son otra casa, otras fechas y cuotas tomadas de verdad.
"""

from __future__ import annotations

import sqlite3
from datetime import date

import pandas as pd

from footvalue.evaluation import paper
from footvalue.schemas.config import AppConfig
from footvalue.validation import stats
from footvalue.valuation.ev import effective_odds


def bets(frame: pd.DataFrame, config: AppConfig) -> pd.DataFrame:
    """Señales liquidadas (sin nulas) con las columnas que pide `stats`."""
    f = frame[frame["outcome"].isin(["win", "loss"])]
    commission = {b.id: b.exchange_commission for b in config.bookmakers.operating}
    return pd.DataFrame({
        "match_id": f["competition_id"].astype(str) + "|" + f["match_date"] + "|"
                    + f["home_team_id"].astype(str) + "|" + f["away_team_id"].astype(str),
        "match_date": f["match_date"], "sport": f["sport"], "market": f["market"],
        "league": f["league"], "house": f["bookmaker"], "model_version": f["model_version"],
        "odds": [effective_odds(o, commission.get(b) or 0.0) for o, b in zip(f["odds"], f["bookmaker"])],
        "y": (f["outcome"] == "win").astype(float), "p": f["p_final"].astype(float),
        "ev": f["ev_shrunk"].astype(float), "clv": f["clv_sharp"].astype(float)})


def build(conn: sqlite3.Connection, config: AppConfig, today: date) -> dict:
    frame = paper.paper_frame(conn, config)
    if frame.empty:
        return {"senales": 0, "estados": {}, "total": None}
    states = pd.Series([paper.status(r, today, config) for _, r in frame.iterrows()])
    b = bets(frame, config)
    cal = None
    if len(b) >= config.validation.min_signals and 0 < b["y"].mean() < 1:
        cal = stats.calibration(b["p"].to_numpy(), b["y"].to_numpy(), b["match_id"].to_numpy(),
                                config.backtest.reliability_bins, config.evaluation.confidence_level)
        cal["problema"] = stats.calibration_problem(cal, config)
    return {"senales": len(frame), "estados": states.value_counts().to_dict(),
            "desde": frame["detected_at"].min()[:10], "total": stats.summarize(b, config),
            "por_deporte": stats.grouped(b, "sport", config),
            "por_mercado": stats.grouped(b, "market", config),
            "por_liga": stats.grouped(b, "league", config),
            "por_modelo": stats.grouped(b, "model_version", config),
            "bankroll": stats.bankroll_curve(b, config) if len(b) else None, "calibracion": cal}
