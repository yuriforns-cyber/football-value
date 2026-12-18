"""Bucle de descarga por fuente: rate limit, reintentos con backoff, cortacircuitos,
presupuesto diario y guardado en crudo. Un corte (Ctrl+C) deja el trabajo en
'running' y se reanuda en la siguiente ejecución."""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from footvalue.ingest.clock import Clock, utc_now
from footvalue.ingest.http import (
    FetchError,
    HttpClient,
    HttpResponse,
    RateLimiter,
    backoff_delay,
    classify_status,
)
from footvalue.ingest.jobs import Job, JobQueue
from footvalue.ingest.raw_store import RawArtifact, RawStore
from footvalue.schemas.config import RetryConfig

log = logging.getLogger(__name__)

Validator = Callable[[HttpResponse], FetchError | None]


class DailyBudget:
    """Contador de consumo diario por fuente (tabla api_usage)."""

    def __init__(self, conn: sqlite3.Connection, source: str, limit: int,
                 clock: Clock = utc_now) -> None:
        self.conn, self.source, self.limit, self.clock = conn, source, limit, clock

    def _day(self) -> str:
        return self.clock().date().isoformat()

    def used(self) -> int:
        row = self.conn.execute("SELECT requests FROM api_usage WHERE source = ? AND day = ?",
                                (self.source, self._day())).fetchone()
        return row["requests"] if row else 0

    def available(self) -> bool:
        return self.used() < self.limit

    def consume(self) -> None:
        self.conn.execute(
            "INSERT INTO api_usage (source, day, requests) VALUES (?, ?, 1) "
            "ON CONFLICT (source, day) DO UPDATE SET requests = requests + 1",
            (self.source, self._day()),
        )


@dataclass
class FetchOutcome:
    done: int = 0
    failed: int = 0
    source_down: bool = False
    budget_exhausted: bool = False
    artifacts: list[RawArtifact] = field(default_factory=list)


class SourceFetcher:
    def __init__(self, *, source: str, client: HttpClient, limiter: RateLimiter,
                 queue: JobQueue, store: RawStore, retry: RetryConfig, breaker_threshold: int,
                 timeout: float, headers: Mapping[str, str] | None = None,
                 validate: Validator | None = None, budget: DailyBudget | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.source = source
        self.client = client
        self.limiter = limiter
        self.queue = queue
        self.store = store
        self.retry = retry
        self.breaker_threshold = breaker_threshold
        self.timeout = timeout
        self.headers = dict(headers or {})
        self.validate = validate
        self.budget = budget
        self.sleep = sleep

    def request(self, url: str) -> HttpResponse:
        """Una petición con rate limit, presupuesto y validación (sin reintentos)."""
        self.limiter.wait()
        if self.budget is not None:
            self.budget.consume()
        resp = self.client.get(url, headers=self.headers, timeout=self.timeout)
        error = classify_status(resp.status) or (self.validate(resp) if self.validate else None)
        if error is not None:
            raise error
        return resp

    def run(self, jobs: list[Job]) -> FetchOutcome:
        outcome = FetchOutcome()
        consecutive_failures = 0
        for job in jobs:
            result = self._run_job(job, outcome)
            if result == "budget":
                outcome.budget_exhausted = True
                log.warning("[%s] Límite diario de peticiones alcanzado (%d): el resto de "
                            "trabajos queda pendiente para mañana", self.source,
                            self.budget.limit if self.budget else 0)
                break
            if result == "done":
                consecutive_failures = 0
                continue
            consecutive_failures += 1
            if result == "down" or consecutive_failures >= self.breaker_threshold:
                outcome.source_down = True
                log.error("[%s] Fuente no disponible (%d fallos consecutivos): se detiene su "
                          "descarga en esta ejecución", self.source, consecutive_failures)
                break
        return outcome

    def _run_job(self, job: Job, outcome: FetchOutcome) -> str:
        attempt = job.attempts
        while True:
            attempt += 1
            if self.budget is not None and not self.budget.available():
                return "budget"
            self.queue.mark_running(job.job_id)
            try:
                resp = self.request(job.url)
                artifact = self.store.save(
                    source=self.source, name=job.raw_name, ext=job.raw_ext, content=resp.content,
                    url=job.url, http_status=resp.status, content_type=resp.content_type,
                    context=job.context,
                )
            except FetchError as exc:
                delay = backoff_delay(attempt, self.retry.backoff_base_seconds,
                                      self.retry.backoff_max_seconds)
                status = self.queue.record_failure(
                    job.job_id, error=str(exc), http_status=exc.http_status,
                    permanent=exc.permanent, max_attempts=self.retry.max_attempts, retry_in=delay,
                )
                log.warning("[%s] %s: intento %d fallido (%s)%s", self.source, job.job_key,
                            attempt, exc, "" if status == "failed" else f"; reintento en {delay:.0f} s")
                if status == "failed":
                    outcome.failed += 1
                    return "down" if exc.source_down else "failed"
                self.sleep(delay)
                continue
            self.queue.mark_done(job.job_id, http_status=resp.status, sha256=artifact.sha256,
                                 raw_path=artifact.path)
            outcome.done += 1
            outcome.artifacts.append(artifact)
            return "done"
