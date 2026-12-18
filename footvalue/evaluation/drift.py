"""Detección de drift: ¿la temporada en curso se parece a lo que vio el modelo?

Por liga y métrica (goles, puntos de tarjeta, córners por partido y % de victorias
locales): z = (media actual − media histórica) / (sd histórica / √n_actual), con el
histórico de las temporadas anteriores. |z| > evaluation.drift_z -> aviso. Un drift
no invalida el modelo por sí solo, pero indica que conviene revisarlo (o reentrenar).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from footvalue.models.counts import card_points
from footvalue.schemas.config import AppConfig


def drift_table(df: pd.DataFrame, config: AppConfig, current_season: str,
                history_seasons: int = 5) -> pd.DataFrame:
    df = df.copy()
    df["goles"] = df["hg"] + df["ag"]
    df["tarjetas"] = card_points(df["hy"] + df["ay"], df["hr"] + df["ar"], df["league"], config)
    df["córners"] = df["hc"] + df["ac"]
    df["victoria_local"] = (df["hg"] > df["ag"]).astype(float)
    rows = []
    for league, g in df.groupby("league"):
        seasons = sorted(g["season"].unique())
        if current_season not in seasons:
            continue
        prev = [s for s in seasons if s < current_season][-history_seasons:]
        cur, hist = g[g["season"] == current_season], g[g["season"].isin(prev)]
        for metric in ("goles", "tarjetas", "córners", "victoria_local"):
            c, h = cur[metric].dropna(), hist[metric].dropna()
            if len(c) < 20 or len(h) < 100:
                continue
            se = h.std(ddof=1) / np.sqrt(len(c))
            z = (c.mean() - h.mean()) / se if se > 0 else 0.0
            rows.append({"liga": league, "métrica": metric, "partidos": len(c),
                         "media actual": round(c.mean(), 3), "media histórica": round(h.mean(), 3),
                         "z": round(float(z), 2), "drift": "SÍ" if abs(z) > config.evaluation.drift_z else ""})
    return pd.DataFrame(rows)
