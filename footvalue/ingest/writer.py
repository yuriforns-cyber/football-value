"""Escritura idempotente al esquema canónico. Toda fila pasa por su modelo pydantic.

Reglas por tabla:
  * Entidades y partidos: clave natural; reejecutar no duplica.
  * Estadísticas, árbitros, disparos, alineaciones: upsert por clave natural; solo
    se actualiza si algún valor cambia (corrección de la fuente).
  * odds_snapshots y lesiones: solo inserción (ON CONFLICT DO NOTHING).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from datetime import date, datetime
from enum import Enum
from typing import Any

from footvalue.ingest.clock import iso
from footvalue.schemas.canonical import (
    CanonicalRow,
    InjurySuspension,
    Lineup,
    Match,
    MatchExternalId,
    MatchReferee,
    MatchStats,
    OddsSnapshot,
    PlayerMatchStats,
    Shot,
)
from footvalue.schemas.config import LeagueConfig

# Claves primarias autoincrementales: no se insertan si son None.
_AUTO_PK = {"competition_id", "team_id", "player_id", "referee_id", "match_id", "shot_id",
            "absence_id", "snapshot_id", "output_id", "decision_id", "result_id", "job_id",
            "raw_file_id", "entity_map_id"}


def to_db(model: CanonicalRow) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in type(model).model_fields:
        value = getattr(model, name)
        if value is None and name in _AUTO_PK:
            continue
        if isinstance(value, datetime):
            value = iso(value)
        elif isinstance(value, date):
            value = value.isoformat()
        elif isinstance(value, bool):
            value = int(value)
        elif isinstance(value, Enum):
            value = value.value
        out[name] = value
    return out


def _upsert(conn: sqlite3.Connection, model: CanonicalRow, conflict: Sequence[str],
            touch: Sequence[str] = ("fetched_at",)) -> int:
    """INSERT o UPDATE si cambia algún valor (fuera de la clave y de `touch`)."""
    row = to_db(model)
    cols = list(row)
    compare = [c for c in cols if c not in conflict and c not in touch]
    sets = ", ".join(f"{c} = excluded.{c}" for c in compare + [t for t in touch if t in row])
    where = " OR ".join(f"{model.table}.{c} IS NOT excluded.{c}" for c in compare) or "0"
    sql = (f"INSERT INTO {model.table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
           f"ON CONFLICT ({', '.join(conflict)}) DO UPDATE SET {sets} WHERE {where}")
    return conn.execute(sql, tuple(row.values())).rowcount


def _insert_ignore(conn: sqlite3.Connection, models: Iterable[CanonicalRow]) -> int:
    before = conn.total_changes
    batch: dict[str, list[tuple]] = {}
    for model in models:
        row = to_db(model)
        sql = (f"INSERT INTO {model.table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))}) "
               f"ON CONFLICT DO NOTHING")
        batch.setdefault(sql, []).append(tuple(row.values()))
    for sql, rows in batch.items():
        conn.executemany(sql, rows)
    return conn.total_changes - before


def sync_competitions(conn: sqlite3.Connection, leagues: Iterable[LeagueConfig]) -> dict[str, int]:
    for lg in leagues:
        conn.execute(
            "INSERT INTO competitions (code, name, country, tier) VALUES (?,?,?,?) "
            "ON CONFLICT (code) DO UPDATE SET name = excluded.name, country = excluded.country, "
            "tier = excluded.tier",
            (lg.code, lg.name, lg.country, lg.tier),
        )
    return {r["code"]: r["competition_id"]
            for r in conn.execute("SELECT code, competition_id FROM competitions")}


def upsert_match(conn: sqlite3.Connection, match: Match) -> tuple[int, bool]:
    """Devuelve (match_id, es_nuevo). Un partido existente solo completa la hora."""
    key = (match.competition_id, match.match_date.isoformat(), match.home_team_id,
           match.away_team_id)
    row = conn.execute(
        "SELECT match_id, kickoff_utc FROM matches WHERE competition_id = ? AND match_date = ? "
        "AND home_team_id = ? AND away_team_id = ?", key,
    ).fetchone()
    if row is not None:
        if row["kickoff_utc"] is None and match.kickoff_utc is not None:
            conn.execute("UPDATE matches SET kickoff_utc = ? WHERE match_id = ?",
                         (iso(match.kickoff_utc), row["match_id"]))
        return row["match_id"], False
    data = to_db(match)
    cur = conn.execute(f"INSERT INTO matches ({', '.join(data)}) VALUES "
                       f"({', '.join('?' * len(data))})", tuple(data.values()))
    return cur.lastrowid, True


def find_match(conn: sqlite3.Connection, competition_id: int, home_team_id: int,
               away_team_id: int, match_date: date, tolerance_days: int) -> int | None:
    rows = conn.execute(
        "SELECT match_id FROM matches WHERE competition_id = ? AND home_team_id = ? "
        "AND away_team_id = ? AND ABS(julianday(match_date) - julianday(?)) <= ?",
        (competition_id, home_team_id, away_team_id, match_date.isoformat(), tolerance_days),
    ).fetchall()
    return rows[0]["match_id"] if len(rows) == 1 else None


def match_by_external_id(conn: sqlite3.Connection, source: str, external_id: str) -> int | None:
    row = conn.execute("SELECT match_id FROM match_external_ids WHERE source = ? AND external_id = ?",
                       (source, external_id)).fetchone()
    return row["match_id"] if row else None


def upsert_match_stats(conn: sqlite3.Connection, stats: MatchStats) -> int:
    return _upsert(conn, stats, ("match_id", "source"))


def upsert_match_referee(conn: sqlite3.Connection, ref: MatchReferee) -> int:
    return _upsert(conn, ref, ("match_id", "source"))


def upsert_shot(conn: sqlite3.Connection, shot: Shot) -> int:
    return _upsert(conn, shot, ("source", "external_shot_id"))


def upsert_player_match_stats(conn: sqlite3.Connection, row: PlayerMatchStats) -> int:
    return _upsert(conn, row, ("match_id", "player_id", "source"))


def upsert_lineup(conn: sqlite3.Connection, row: Lineup) -> int:
    return _upsert(conn, row, ("match_id", "player_id", "source"))


def insert_odds(conn: sqlite3.Connection, rows: Iterable[OddsSnapshot]) -> int:
    return _insert_ignore(conn, rows)


def insert_injuries(conn: sqlite3.Connection, rows: Iterable[InjurySuspension]) -> int:
    return _insert_ignore(conn, rows)


def link_external_match(conn: sqlite3.Connection, link: MatchExternalId) -> int:
    return _insert_ignore(conn, [link])
