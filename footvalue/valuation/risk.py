"""Bloqueos de riesgo: si hay alguno activo, NO se propone stake.

  kill switch   manual, de un comando (`make kill` / `make unkill`), auditado.
  stop diario   P&L realizado del día <= −daily_stop_loss_pct · bankroll inicial del día.
  stop semanal  igual, semana (lunes a domingo, zona horaria de config).
  drawdown      bankroll <= pico · (1 − max_drawdown_pct).
  enfriamiento  últimas N apuestas liquidadas perdidas -> bloqueo durante H horas
                desde la última liquidación (se registra aparte: con EV+ las rachas
                largas son normales y hay que medir si el enfriamiento cuesta dinero).
  stop CLV      CLV medio de las últimas N apuestas <= umbral ("modelo roto"). Necesita
                el CLV de la Fase 5: hasta entonces, sin datos -> inactivo.
  cuenta        cuenta de la casa cerrada.
Cada bloqueo nuevo se registra una vez en risk_events (solo inserción).
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from footvalue.ingest.clock import iso, parse_iso
from footvalue.schemas.config import AppConfig
from footvalue.valuation.ledger import LedgerState

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Block:
    kind: str
    reason: str


@dataclass(frozen=True)
class AccountState:
    bookmaker: str
    status: str
    max_stake: float | None


# --------------------------------------------------------------- kill switch
def kill_active(conn: sqlite3.Connection) -> tuple[bool, str | None]:
    row = conn.execute("SELECT kind, reason FROM risk_events WHERE kind IN ('kill_on', 'kill_off') "
                       "ORDER BY event_id DESC LIMIT 1").fetchone()
    if row is None or row["kind"] == "kill_off":
        return False, None
    return True, row["reason"]


def record_event(conn: sqlite3.Connection, kind: str, reason: str, now: datetime,
                 details: dict | None = None, run_id: str | None = None) -> None:
    conn.execute("INSERT INTO risk_events (kind, reason, details_json, created_at, run_id) "
                 "VALUES (?, ?, ?, ?, ?)",
                 (kind, reason, json.dumps(details, ensure_ascii=False) if details else None,
                  iso(now), run_id))


def set_kill(conn: sqlite3.Connection, on: bool, reason: str, now: datetime,
             run_id: str | None = None) -> None:
    if not reason.strip():
        raise ValueError("el kill switch necesita un motivo")
    record_event(conn, "kill_on" if on else "kill_off", reason, now, run_id=run_id)
    log.warning("KILL SWITCH %s: %s", "ACTIVADO" if on else "DESACTIVADO", reason)


# --------------------------------------------------------------- cuentas
def set_account(conn: sqlite3.Connection, bookmaker: str, status: str, max_stake: float | None,
                valid_from: datetime, note: str | None, now: datetime) -> None:
    from footvalue.schemas.canonical import BookmakerAccount
    from footvalue.ingest.writer import to_db

    row = to_db(BookmakerAccount(bookmaker=bookmaker, status=status, max_stake=max_stake,
                                 valid_from=valid_from, note=note, created_at=now))
    conn.execute(f"INSERT INTO bookmaker_accounts ({', '.join(row)}) VALUES "
                 f"({', '.join('?' * len(row))})", tuple(row.values()))


def account_state(conn: sqlite3.Connection, bookmaker: str, now: datetime) -> AccountState:
    rows = conn.execute("SELECT status, max_stake, valid_from FROM bookmaker_accounts "
                        "WHERE bookmaker = ? ORDER BY valid_from DESC, account_id DESC",
                        (bookmaker,)).fetchall()
    for r in rows:
        if parse_iso(r["valid_from"]) <= now:
            return AccountState(bookmaker, r["status"], r["max_stake"])
    return AccountState(bookmaker, "normal", None)


# --------------------------------------------------------------- evaluación
def evaluate_blocks(conn: sqlite3.Connection, config: AppConfig, ledger: LedgerState,
                    now: datetime, account: AccountState, recent_clv: Sequence[float] = (),
                    record: bool = True, run_id: str | None = None) -> list[Block]:
    r = config.risk
    blocks: list[Block] = []
    on, why = kill_active(conn)
    if on:
        blocks.append(Block("kill_switch", f"kill switch activo: {why}"))
    if account.status == "closed":
        blocks.append(Block("account_closed", f"cuenta de {account.bookmaker} cerrada"))

    day_base = ledger.bankroll - ledger.pnl_today
    week_base = ledger.bankroll - ledger.pnl_week
    if ledger.pnl_today <= -r.daily_stop_loss_pct * day_base:
        blocks.append(Block("stop_daily", f"stop diario: P&L de hoy {ledger.pnl_today:.2f} € "
                                          f"(límite −{r.daily_stop_loss_pct:.0%})"))
    if ledger.pnl_week <= -r.weekly_stop_loss_pct * week_base:
        blocks.append(Block("stop_weekly", f"stop semanal: P&L de la semana {ledger.pnl_week:.2f} € "
                                           f"(límite −{r.weekly_stop_loss_pct:.0%})"))
    if ledger.bankroll <= ledger.peak_bankroll * (1 - r.max_drawdown_pct):
        dd = 1 - ledger.bankroll / ledger.peak_bankroll
        blocks.append(Block("stop_drawdown", f"drawdown {dd:.1%} desde el máximo "
                                             f"{ledger.peak_bankroll:.2f} € (límite {r.max_drawdown_pct:.0%})"))
    streak = ledger.recent_outcomes[:r.losing_streak]
    if (len(streak) == r.losing_streak and all(o in ("loss", "half_loss") for o in streak)
            and ledger.last_settled_at is not None
            and now < ledger.last_settled_at + timedelta(hours=r.cooldown_hours)):
        until = ledger.last_settled_at + timedelta(hours=r.cooldown_hours)
        blocks.append(Block("cooldown", f"enfriamiento: {r.losing_streak} pérdidas seguidas; "
                                        f"hasta {iso(until)}"))
    window = list(recent_clv)[:r.clv_window]
    if len(window) == r.clv_window and sum(window) / len(window) <= r.clv_stop_threshold:
        blocks.append(Block("stop_clv", f"CLV medio {sum(window) / len(window):+.2%} en las últimas "
                                        f"{r.clv_window} apuestas: posible modelo roto"))
    if record:
        _record_new(conn, blocks, now, run_id, r.timezone)
    return blocks


_EVENT_KIND = {"stop_daily": "stop_daily", "stop_weekly": "stop_weekly",
               "stop_drawdown": "stop_drawdown", "stop_clv": "stop_clv", "cooldown": "cooldown"}


def _record_new(conn: sqlite3.Connection, blocks: list[Block], now: datetime,
                run_id: str | None, timezone: str) -> None:
    """Registra cada stop automático una sola vez por día LOCAL (el mismo día que usan
    los stops), para tener auditoría sin ruido."""
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(timezone)
    local = now.astimezone(tz)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    for b in blocks:
        kind = _EVENT_KIND.get(b.kind)
        if kind is None:
            continue
        seen = next((1 for (created,) in conn.execute(
            "SELECT created_at FROM risk_events WHERE kind = ?", (kind,))
            if parse_iso(created) >= start and parse_iso(created) < start + timedelta(days=1)), None)
        if seen is None:
            record_event(conn, kind, b.reason, now, run_id=run_id)
            log.warning("BLOQUEO DE RIESGO: %s", b.reason)
