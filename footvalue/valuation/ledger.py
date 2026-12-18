"""Libro de apuestas: bankroll, P&L realizado y exposición abierta.

Todo se DERIVA de `decisions` + `results` (nada calculado se guarda):
  * apuesta = decisión 'accepted'; importe = stake_real (o el sugerido si aún no
    se registró el real: conservador para la exposición).
  * P&L por resultado: win = stake·(cuota_efectiva − 1); loss = −stake; void = 0;
    half_win = la mitad del win; half_loss = −stake/2.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from footvalue.ingest.clock import parse_iso
from footvalue.schemas.config import AppConfig
from footvalue.valuation.ev import effective_odds

_BETS_SQL = """
SELECT d.decision_id, d.bookmaker, d.odds_offered, d.decided_at,
       COALESCE(d.stake_real, d.stake_suggested) AS stake,
       mo.market, mo.match_id, m.home_team_id, m.away_team_id, c.code AS league,
       r.outcome, r.settled_at
FROM decisions d
JOIN model_outputs mo ON mo.output_id = d.output_id
JOIN matches m ON m.match_id = mo.match_id
JOIN competitions c ON c.competition_id = m.competition_id
LEFT JOIN results r ON r.decision_id = d.decision_id
WHERE d.action = 'accepted'
"""


def bet_pnl(stake: float, odds: float, outcome: str | None, commission: float = 0.0) -> float:
    if outcome is None or pd.isna(outcome):  # pendiente de liquidar
        return 0.0
    win = stake * (effective_odds(odds, commission) - 1.0)
    return {"win": win, "loss": -stake, "void": 0.0, "half_win": win / 2,
            "half_loss": -stake / 2}[outcome]


@dataclass(frozen=True)
class LedgerState:
    bankroll: float
    peak_bankroll: float
    pnl_today: float
    pnl_week: float
    staked_today: float
    open_by: dict[str, dict]          # dimensión -> {clave: importe abierto}
    recent_outcomes: list[str]        # resultados liquidados, del más reciente al más antiguo
    last_settled_at: datetime | None
    n_settled: int


def load_bets(conn: sqlite3.Connection, config: AppConfig) -> pd.DataFrame:
    bets = pd.read_sql_query(_BETS_SQL, conn)
    commission = {b.id: b.exchange_commission for b in config.bookmakers.operating}
    bets["commission"] = bets["bookmaker"].map(commission).fillna(0.0)
    bets["pnl"] = [bet_pnl(s, o, r, c) for s, o, r, c in
                   zip(bets["stake"], bets["odds_offered"], bets["outcome"], bets["commission"])]
    return bets


def ledger_state(conn: sqlite3.Connection, config: AppConfig, now: datetime) -> LedgerState:
    bets = load_bets(conn, config)
    tz = ZoneInfo(config.risk.timezone)
    local_now = now.astimezone(tz)
    day_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = day_start - timedelta(days=local_now.weekday())

    settled = bets[bets["outcome"].notna()].copy()
    settled["settled_dt"] = [parse_iso(s) for s in settled["settled_at"]]
    settled = settled.sort_values("settled_dt", kind="mergesort")
    equity = config.bankroll.initial + settled["pnl"].cumsum()
    peak = max(config.bankroll.initial, float(equity.max()) if len(equity) else config.bankroll.initial)
    bankroll = config.bankroll.initial + float(settled["pnl"].sum())

    def pnl_since(start: datetime) -> float:
        return float(settled.loc[settled["settled_dt"] >= start, "pnl"].sum())

    decided = [parse_iso(s) for s in bets["decided_at"]]
    staked_today = float(sum(st for st, d in zip(bets["stake"], decided) if d >= day_start))

    open_bets = bets[bets["outcome"].isna()]
    open_by: dict[str, dict] = {"match": {}, "team": {}, "league": {}, "market": {}}
    for b in open_bets.itertuples(index=False):
        for dim, key in (("match", b.match_id), ("league", b.league), ("market", b.market)):
            open_by[dim][key] = open_by[dim].get(key, 0.0) + b.stake
        for team in (b.home_team_id, b.away_team_id):
            open_by["team"][team] = open_by["team"].get(team, 0.0) + b.stake

    recent = settled.sort_values("settled_dt", ascending=False, kind="mergesort")
    return LedgerState(
        bankroll=bankroll, peak_bankroll=peak, pnl_today=pnl_since(day_start),
        pnl_week=pnl_since(week_start), staked_today=staked_today, open_by=open_by,
        recent_outcomes=recent["outcome"].tolist(),
        last_settled_at=recent["settled_dt"].iloc[0] if len(recent) else None,
        n_settled=len(settled))
