"""Runner de migraciones SQL versionadas. Idempotente: aplica solo las pendientes."""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_NAME_RE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")

_BOOKKEEPING = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    applied_at  TEXT NOT NULL
);
"""


def available_migrations(migrations_dir: Path = MIGRATIONS_DIR) -> list[Path]:
    files = sorted(p for p in migrations_dir.glob("*.sql") if _NAME_RE.match(p.name))
    versions = [p.stem for p in files]
    if len(versions) != len({v[:4] for v in versions}):
        raise RuntimeError("hay migraciones con el mismo número de versión")
    return files


def applied_versions(conn: sqlite3.Connection) -> set[str]:
    conn.executescript(_BOOKKEEPING)
    return {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}


def migrate(conn: sqlite3.Connection, migrations_dir: Path = MIGRATIONS_DIR) -> list[str]:
    """Aplica las migraciones pendientes, cada una en su propia transacción."""
    done = applied_versions(conn)
    applied: list[str] = []
    for path in available_migrations(migrations_dir):
        version = path.stem
        if version in done:
            continue
        sql = path.read_text(encoding="utf-8")
        now = datetime.now(UTC).isoformat()
        try:
            conn.execute("BEGIN")
            # executescript haría COMMIT implícito; se ejecuta sentencia a sentencia.
            for statement in _split_statements(sql):
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)", (version, now)
            )
            conn.execute("COMMIT")
        except sqlite3.Error:
            conn.execute("ROLLBACK")
            log.error("Error aplicando la migración %s; se revierte", version)
            raise
        log.info("Migración aplicada: %s", version)
        applied.append(version)
    if not applied:
        log.info("Base de datos al día; no hay migraciones pendientes")
    return applied


def _split_statements(sql: str) -> list[str]:
    """Divide un script en sentencias completas (respeta bloques de TRIGGER)."""
    statements: list[str] = []
    buffer = ""
    for line in sql.splitlines(keepends=True):
        if line.lstrip().startswith("--") and not buffer.strip():
            continue
        buffer += line
        if sqlite3.complete_statement(buffer):
            if buffer.strip():
                statements.append(buffer.strip())
            buffer = ""
    if buffer.strip():
        raise RuntimeError("la migración termina con una sentencia incompleta")
    return statements
