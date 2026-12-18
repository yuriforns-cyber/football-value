"""Champion/challenger: una config nueva (challenger) solo sustituye a la actual
(champion) si la BATE fuera de muestra, con IC, en las temporadas de holdout.

No cambia nada por sí solo: informa del veredicto por mercado; tú decides.
"""

from __future__ import annotations

import logging
import sqlite3

import pandas as pd

from footvalue.calibration.report import SHARP_MARKETS, _compare, _market_frame
from footvalue.calibration.tuning import split_seasons
from footvalue.models.backtest import attach_outcomes, run_backtest
from footvalue.models.dataset import load_dataset
from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import MarketId

log = logging.getLogger(__name__)


def compare_configs(conn: sqlite3.Connection, champion: AppConfig, challenger: AppConfig,
                    leagues: list[str] | None = None) -> pd.DataFrame:
    df = load_dataset(conn, leagues)
    _, holdout = split_seasons(df, champion)
    preds = {}
    for name, cfg in (("champion", champion), ("challenger", challenger)):
        p = attach_outcomes(run_backtest(df, cfg), df, cfg)
        preds[name] = p[p["season"].isin(holdout)]
    rows = []
    for market in [m.value for m in MarketId]:
        line = 2.5 if market == MarketId.TOTAL_GOALS.value else None
        a = _market_frame(preds["challenger"], market, line)
        b = _market_frame(preds["champion"], market, line)
        merged = b[["match_id", "market", "selection", "line", "y", "season", "p_model"]].merge(
            a[["match_id", "market", "selection", "line", "p_model"]].rename(columns={"p_model": "p_alt"}),
            on=["match_id", "market", "selection", "line"])
        c = _compare(merged, "p_alt", "p_model", champion)
        if not c.get("n_partidos"):
            continue
        better = c["ci_hi"] < 0
        rows.append({"mercado": market, "partidos": c["n_partidos"],
                     "LL champion": round(c["ll_p_model"], 4), "LL challenger": round(c["ll_p_alt"], 4),
                     "challenger − champion": round(c["diff"], 4),
                     "IC": f"[{c['ci_lo']:+.4f}, {c['ci_hi']:+.4f}]",
                     "veredicto": "PROMOVER" if better else "mantener champion",
                     "w aplica": "sí" if market in SHARP_MARKETS else "no"})
    return pd.DataFrame(rows)
