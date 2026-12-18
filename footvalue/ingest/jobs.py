"""Cola de trabajos de descarga sobre `ingest_jobs`: reanudable y con reintentos.

Ciclo de vida: pending -> running -> done | failed.
  * Un corte deja el trabajo en 'running'; `recover` lo devuelve a 'pending'.
  * Los fallos reintentables vuelven a 'pending' en la siguiente ejecución.
  * Los fallos permanentes (404, plan sin acceso...) no se reintentan solos.
  * Los recursos mutables (temporada en curso) se refrescan pasado un plazo.
Cada cambio de estado se confirma al momento (autocommit).
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from footvalue.ingest.clock import Clock, iso, parse_iso, utc_now

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class JobSpec:
    source: str
    job_key: str
    url: str
    raw_name: str
    raw_ext: str
    is_mutable: bool = False
    context: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Job:
    job_id: int
    source: str
    job_key: str
    url: str
    attempts: int
    raw_name: str
    raw_ext: str
    context: dict[str, Any]


class JobQueue:
    def __init__(self, conn: sqlite3.Connection, clock: Clock = utc_now) -> None:
        self.conn = conn
        self.clock = clock

    def retry_permanent(self, source: str) -> int:
        """Devuelve a la cola los fallos permanentes (p. ej. tras reactivar una cuenta)."""
        n = self.conn.execute(
            "UPDATE ingest_jobs SET status = 'pending', attempts = 0, permanent_failure = 0, "
            "next_attempt_at = NULL, updated_at = ? WHERE source = ? AND status = 'failed' "
            "AND permanent_failure = 1", (iso(self.clock()), source)).rowcount
        if n:
            log.info("[%s] %d fallos permanentes vuelven a la cola (petición explícita)", source, n)
        return n

    def recover(self, source: str) -> tuple[int, int]:
        """Reanuda: 'running' (corte) y fallos reintentables vuelven a 'pending'."""
        now = iso(self.clock())
        interrupted = self.conn.execute(
            "UPDATE ingest_jobs SET status = 'pending', updated_at = ? "
            "WHERE source = ? AND status = 'running'", (now, source),
        ).rowcount
        retried = self.conn.execute(
            "UPDATE ingest_jobs SET status = 'pending', attempts = 0, next_attempt_at = NULL, "
            "updated_at = ? WHERE source = ? AND status = 'failed' AND permanent_failure = 0",
            (now, source),
        ).rowcount
        if interrupted:
            log.warning("[%s] %d trabajos interrumpidos en una ejecución anterior: se reanudan",
                        source, interrupted)
        if retried:
            log.info("[%s] %d trabajos fallidos (reintentables) vuelven a la cola", source, retried)
        return interrupted, retried

    def enqueue(self, spec: JobSpec, refresh_after: timedelta | None = None) -> str:
        """Inserta o refresca un trabajo. Devuelve 'new', 'refresh' o 'kept'."""
        now = self.clock()
        payload = json.dumps({"raw_name": spec.raw_name, "raw_ext": spec.raw_ext,
                              **spec.context}, sort_keys=True)
        row = self.conn.execute(
            "SELECT job_id, status, updated_at FROM ingest_jobs WHERE source = ? AND job_key = ?",
            (spec.source, spec.job_key),
        ).fetchone()
        if row is None:
            self.conn.execute(
                "INSERT INTO ingest_jobs (source, job_key, url, status, attempts, created_at, "
                "updated_at, context_json, is_mutable) VALUES (?,?,?,'pending',0,?,?,?,?)",
                (spec.source, spec.job_key, spec.url, iso(now), iso(now), payload,
                 int(spec.is_mutable)),
            )
            return "new"
        self.conn.execute(
            "UPDATE ingest_jobs SET url = ?, context_json = ?, is_mutable = ? WHERE job_id = ?",
            (spec.url, payload, int(spec.is_mutable), row["job_id"]),
        )
        stale = (
            spec.is_mutable
            and refresh_after is not None
            and row["status"] == "done"
            and parse_iso(row["updated_at"]) <= now - refresh_after
        )
        if stale:
            self.conn.execute(
                "UPDATE ingest_jobs SET status = 'pending', attempts = 0, updated_at = ? "
                "WHERE job_id = ?", (iso(now), row["job_id"]),
            )
            return "refresh"
        return "kept"

    def pending(self, source: str, limit: int | None = None,
                key_prefix: str | None = None) -> list[Job]:
        now = iso(self.clock())
        sql = ("SELECT job_id, source, job_key, url, attempts, context_json FROM ingest_jobs "
               "WHERE source = ? AND status = 'pending' "
               "AND (next_attempt_at IS NULL OR next_attempt_at <= ?)")
        params: list[Any] = [source, now]
        if key_prefix:
            sql += " AND job_key LIKE ?"
            params.append(key_prefix + "%")
        sql += " ORDER BY job_id"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        jobs = []
        for r in self.conn.execute(sql, params):
            ctx = json.loads(r["context_json"] or "{}")
            jobs.append(Job(r["job_id"], r["source"], r["job_key"], r["url"], r["attempts"],
                            ctx.pop("raw_name"), ctx.pop("raw_ext"), ctx))
        return jobs

    def mark_running(self, job_id: int) -> None:
        self.conn.execute("UPDATE ingest_jobs SET status = 'running', updated_at = ? "
                          "WHERE job_id = ?", (iso(self.clock()), job_id))

    def mark_done(self, job_id: int, *, http_status: int | None, sha256: str,
                  raw_path: str) -> None:
        self.conn.execute(
            "UPDATE ingest_jobs SET status = 'done', http_status = ?, content_sha256 = ?, "
            "raw_path = ?, last_error = NULL, next_attempt_at = NULL, updated_at = ? "
            "WHERE job_id = ?",
            (http_status, sha256, raw_path, iso(self.clock()), job_id),
        )

    def record_failure(self, job_id: int, *, error: str, http_status: int | None,
                       permanent: bool, max_attempts: int, retry_in: float) -> str:
        """Registra un intento fallido. Devuelve el nuevo estado ('pending' o 'failed')."""
        now = self.clock()
        attempts = self.conn.execute("SELECT attempts FROM ingest_jobs WHERE job_id = ?",
                                     (job_id,)).fetchone()["attempts"] + 1
        exhausted = permanent or attempts >= max_attempts
        status = "failed" if exhausted else "pending"
        self.conn.execute(
            "UPDATE ingest_jobs SET status = ?, attempts = ?, last_error = ?, http_status = ?, "
            "permanent_failure = ?, next_attempt_at = ?, updated_at = ? WHERE job_id = ?",
            (status, attempts, error[:1000], http_status, int(permanent),
             None if exhausted else iso(now + timedelta(seconds=retry_in)), iso(now), job_id),
        )
        return status

    def counts(self, source: str) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM ingest_jobs WHERE source = ? GROUP BY status",
            (source,),
        )
        return {r["status"]: r["n"] for r in rows}
