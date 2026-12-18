"""Cola de revisión manual de entity_map.

Al resolver una entrada, los crudos con filas pendientes de esa fuente se marcan
para volver a parsear: la siguiente `make ingest` carga lo que faltaba.
"""

from __future__ import annotations

import logging
import sqlite3

from footvalue.ingest.clock import Clock, iso, utc_now

log = logging.getLogger(__name__)

_TABLES = {"team": ("teams", "team_id"), "player": ("players", "player_id"),
           "referee": ("referees", "referee_id")}


def pending(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT q.*, COALESCE(t.canonical_name, r.canonical_name, p.canonical_name) AS suggested_name "
        "FROM v_review_queue q "
        "LEFT JOIN teams t ON q.entity_type = 'team' AND t.team_id = q.suggested_id "
        "LEFT JOIN referees r ON q.entity_type = 'referee' AND r.referee_id = q.suggested_id "
        "LEFT JOIN players p ON q.entity_type = 'player' AND p.player_id = q.suggested_id"
    ).fetchall()


def _entry(conn: sqlite3.Connection, entity_map_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM entity_map WHERE entity_map_id = ?",
                       (entity_map_id,)).fetchone()
    if row is None:
        raise ValueError(f"no existe la entrada {entity_map_id} en entity_map")
    if row["status"] != "pending_review":
        raise ValueError(f"la entrada {entity_map_id} no está pendiente (estado {row['status']})")
    return row


def _requeue(conn: sqlite3.Connection, source: str) -> int:
    return conn.execute(
        "UPDATE raw_files SET parse_status = 'pending' WHERE pending_entities > 0 AND "
        "(source = ? OR (source = 'manual' AND ? = 'manual'))", (source, source),
    ).rowcount


def confirm(conn: sqlite3.Connection, entity_map_id: int, internal_id: int,
            clock: Clock = utc_now) -> int:
    row = _entry(conn, entity_map_id)
    table, col = _TABLES[row["entity_type"]]
    if conn.execute(f"SELECT 1 FROM {table} WHERE {col} = ?", (internal_id,)).fetchone() is None:
        raise ValueError(f"no existe {row['entity_type']} con id {internal_id}")
    conn.execute("UPDATE entity_map SET internal_id = ?, status = 'confirmed', match_method = "
                 "'manual', reviewed_at = ? WHERE entity_map_id = ?",
                 (internal_id, iso(clock()), entity_map_id))
    return _requeue(conn, row["source"])


def create_new(conn: sqlite3.Connection, entity_map_id: int, country: str | None = None,
               clock: Clock = utc_now) -> int:
    row = _entry(conn, entity_map_id)
    table, _ = _TABLES[row["entity_type"]]
    cols = {"canonical_name": row["external_name"], "created_at": iso(clock())}
    if table == "teams":
        cols["country"] = country
    cur = conn.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES "
                       f"({', '.join('?' * len(cols))})", tuple(cols.values()))
    confirm(conn, entity_map_id, cur.lastrowid, clock)
    return cur.lastrowid


def reject(conn: sqlite3.Connection, entity_map_id: int, clock: Clock = utc_now) -> None:
    _entry(conn, entity_map_id)
    conn.execute("UPDATE entity_map SET status = 'rejected', reviewed_at = ? "
                 "WHERE entity_map_id = ?", (iso(clock()), entity_map_id))
