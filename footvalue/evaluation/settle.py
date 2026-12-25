"""Liquidación automática desde los resultados ingeridos (match_stats).

Se liquidan las decisiones ACEPTADAS y también las RECHAZADAS con señal del sistema
(stake sugerido > 0): estas últimas de forma hipotética, para medir tus vetos. El
bankroll solo usa las aceptadas.

Tarjetas: regla de Winamax (card_points). En Inglaterra/Escocia la fuente no cuenta
la primera amarilla de una doble amarilla (ADR 0008): si no hay corrección medida,
la liquidación automática puede quedarse corta en 1 en partidos con esa expulsión.
Por eso, en esas ligas, si hubo roja y la línea queda a <= 1 punto del total, la
apuesta NO se liquida sola: se deja para liquidación manual.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime

import pandas as pd

from footvalue.ingest.clock import iso
from footvalue.models import derived
from footvalue.models.counts import card_points
from footvalue.schemas.config import AppConfig

log = logging.getLogger(__name__)

PUSH = "devuelta: el resultado cayó justo en la línea"

_PENDING_SQL = """
SELECT d.decision_id, d.action, d.stake_suggested, mo.market, mo.selection, mo.line,
       m.match_id, m.match_date, c.code AS league,
       s.home_goals_ft AS hg, s.away_goals_ft AS ag, s.home_yellow AS hy, s.away_yellow AS ay,
       s.home_red AS hr, s.away_red AS ar, s.home_corners AS hc, s.away_corners AS ac
FROM decisions d
JOIN model_outputs mo ON mo.output_id = d.output_id
JOIN matches m ON m.match_id = mo.match_id
JOIN competitions c ON c.competition_id = m.competition_id
LEFT JOIN match_stats s ON s.match_id = m.match_id AND s.source = (
    SELECT s2.source FROM match_stats s2 WHERE s2.match_id = m.match_id
    ORDER BY s2.source <> 'football_data', s2.source LIMIT 1)
LEFT JOIN results r ON r.decision_id = d.decision_id
WHERE r.result_id IS NULL AND (d.action = 'accepted' OR d.stake_suggested > 0)
"""


@dataclass
class SettleReport:
    settled: int = 0
    pending_no_data: int = 0
    manual_needed: int = 0
    postponed: int = 0        # solo papel: jugados en otra fecha (nulas)
    overdue: int = 0          # solo papel: ya deberían tener resultado y no lo tienen


def outcome_for(row: pd.Series, config: AppConfig) -> tuple[str | None, str]:
    """('win'|'loss'|'void'|None, motivo). None = no se puede liquidar automáticamente."""
    market, sel, line = row["market"], row["selection"], row["line"]
    if pd.isna(row["hg"]) or pd.isna(row["ag"]):
        return None, "sin resultado del partido"
    if market == "match_odds_1x2":
        res = "home" if row["hg"] > row["ag"] else "away" if row["hg"] < row["ag"] else "draw"
        return ("win" if sel == res else "loss"), "1X2"
    if market == "total_goals":
        total = row["hg"] + row["ag"]
    elif market == "total_cards":
        if any(pd.isna(row[c]) for c in ("hy", "ay", "hr", "ar")):
            return None, "sin datos de tarjetas"
        reds = row["hr"] + row["ar"]
        total = float(card_points(pd.Series([row["hy"] + row["ay"]]), pd.Series([reds]),
                                  pd.Series([row["league"]]), config)[0])
        uk = not config.league(row["league"]).yellow_includes_second_yellow
        if uk and reds > 0 and config.cards_counting.uk_second_yellow_share is None \
                and abs(total - line) <= 1:
            return None, "tarjetas en liga británica con roja cerca de la línea: liquidar a mano"
    elif market == "total_corners":
        if pd.isna(row["hc"]) or pd.isna(row["ac"]):
            return None, "sin datos de córners"
        total = row["hc"] + row["ac"]
    elif market in derived.MARKETS:
        d = float(derived.margin(market, sel, None if pd.isna(line) else line, row["hg"], row["ag"]))
        if d == 0:
            return "void", PUSH
        return ("win" if d > 0 else "loss"), market
    else:
        return None, f"mercado desconocido {market}"
    over = total > line
    return ("win" if (over and sel == "over") or (not over and sel == "under") else "loss"), market


def is_manual(why: str) -> bool:
    """¿El motivo de outcome_for pide liquidar a mano (y no solo esperar al resultado)?"""
    return why.startswith("tarjetas en liga británica")


def settle_pending(conn: sqlite3.Connection, config: AppConfig, now: datetime) -> SettleReport:
    rows = pd.read_sql_query(_PENDING_SQL, conn)
    rep = SettleReport()
    for _, row in rows.iterrows():
        outcome, why = outcome_for(row, config)
        if outcome is None:
            if is_manual(why):
                rep.manual_needed += 1
                log.warning("Decisión %d: %s", row["decision_id"], why)
            else:
                rep.pending_no_data += 1
            continue
        conn.execute("INSERT INTO results (decision_id, outcome, settled_at, settlement_source) "
                     "VALUES (?, ?, ?, 'auto')", (int(row["decision_id"]), outcome, iso(now)))
        rep.settled += 1
    log.info("Liquidación automática: %d liquidadas, %d sin resultado aún, %d para revisión manual",
             rep.settled, rep.pending_no_data, rep.manual_needed)
    return rep
