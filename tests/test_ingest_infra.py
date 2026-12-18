"""HTTP, rate limit, backoff, almacén de crudo inmutable y cola de trabajos."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from footvalue.ingest.http import RateLimiter, backoff_delay, build_user_agent, classify_status
from footvalue.ingest.jobs import JobQueue, JobSpec
from footvalue.ingest.raw_store import RawStore

from .conftest import FixedClock


# --------------------------------------------------------------- http
def test_backoff_is_exponential_with_cap():
    assert [backoff_delay(a, 2.0, 300.0) for a in range(1, 6)] == [2, 4, 8, 16, 32]
    assert backoff_delay(20, 2.0, 300.0) == 300.0
    with pytest.raises(ValueError):
        backoff_delay(0, 2.0, 300.0)


@pytest.mark.parametrize("status,permanent", [(404, True), (403, True), (400, True),
                                              (429, False), (500, False), (503, False)])
def test_classify_status(status, permanent):
    assert classify_status(200) is None
    assert classify_status(status).permanent is permanent


def test_rate_limiter_enforces_min_interval():
    now = [100.0]
    slept = []

    def sleep(s):
        slept.append(s)
        now[0] += s

    limiter = RateLimiter(2.5, clock=lambda: now[0], sleep=sleep)
    limiter.wait()           # primera petición: sin espera
    now[0] += 1.0
    limiter.wait()           # 1 s después: espera 1,5 s
    now[0] += 3.0
    limiter.wait()           # 3 s después: sin espera
    assert slept == [pytest.approx(1.5)]


def test_user_agent_identifiable(config, caplog):
    assert build_user_agent(config.http, "yo@ejemplo.org").startswith("footvalue/")
    assert "yo@ejemplo.org" in build_user_agent(config.http, "yo@ejemplo.org")
    assert "sin contacto" in build_user_agent(config.http, None)
    assert "vacío" in caplog.text


# --------------------------------------------------------------- raw store
@pytest.fixture
def store(db, tmp_path):
    return RawStore(db, tmp_path / "raw", FixedClock())


def _save(store, content: bytes, name="E0_2023-2024"):
    return store.save(source="football_data", name=name, ext="csv", content=content,
                      url="https://x/E0.csv", http_status=200, content_type="text/csv",
                      context={"kind": "fd_season"})


def test_raw_store_layout_and_meta(store, tmp_path):
    art = _save(store, b"Div,HomeTeam\nE0,Arsenal\n")
    assert art.is_new and art.path == "football_data/2026-12-18/E0_2023-2024.csv"
    meta = json.loads((tmp_path / "raw" / (art.path + ".meta.json")).read_text())
    assert {"url", "fetched_at", "sha256", "http_status", "size_bytes"} <= set(meta)
    assert meta["sha256"] == art.sha256 and meta["size_bytes"] == art.size_bytes
    assert not list((tmp_path / "raw").rglob(".tmp-*"))  # escritura atómica


def test_raw_store_same_content_not_rewritten(store, tmp_path):
    first = _save(store, b"a,b\n1,2\n")
    mtime = (tmp_path / "raw" / first.path).stat().st_mtime_ns
    second = _save(store, b"a,b\n1,2\n")
    assert not second.is_new and second.path == first.path
    assert (tmp_path / "raw" / first.path).stat().st_mtime_ns == mtime
    assert len(list((tmp_path / "raw").rglob("*.csv"))) == 1


def test_raw_store_never_overwrites(store, tmp_path):
    first = _save(store, b"version 1\n")
    second = _save(store, b"version 2\n")
    assert second.is_new and second.path != first.path and "__" in second.path
    assert (tmp_path / "raw" / first.path).read_bytes() == b"version 1\n"


def test_raw_store_reuses_disk_copy_when_db_lost(db, tmp_path, tmp_config):
    from footvalue.db.connection import connect
    from footvalue.db.migrate import migrate

    first = _save(RawStore(db, tmp_path / "raw", FixedClock()), b"x\n")
    other_db = tmp_config.database.model_copy(update={"path": tmp_path / "other.sqlite"})
    conn2 = connect(other_db)
    migrate(conn2)
    again = _save(RawStore(conn2, tmp_path / "raw", FixedClock()), b"x\n")
    assert again.path == first.path
    assert len(list((tmp_path / "raw").rglob("*.csv"))) == 1
    conn2.close()


def test_raw_store_detects_tampering(store, tmp_path):
    art = _save(store, b"original\n")
    (tmp_path / "raw" / art.path).write_bytes(b"alterado\n")
    with pytest.raises(RuntimeError, match="alterado"):
        store.read(art.path, art.sha256)


# --------------------------------------------------------------- jobs
def _spec(key="E0/2023-2024", mutable=False):
    return JobSpec(source="football_data", job_key=key, url=f"https://x/{key}", raw_name="n",
                   raw_ext="csv", is_mutable=mutable, context={"kind": "fd_season"})


def test_enqueue_is_idempotent(db):
    q = JobQueue(db, FixedClock())
    assert q.enqueue(_spec()) == "new"
    assert q.enqueue(_spec()) == "kept"
    assert db.execute("SELECT COUNT(*) FROM ingest_jobs").fetchone()[0] == 1


def test_mutable_job_refreshes_after_ttl(db):
    clock = FixedClock()
    q = JobQueue(db, clock)
    q.enqueue(_spec(mutable=True))
    job = q.pending("football_data")[0]
    q.mark_done(job.job_id, http_status=200, sha256="a" * 64, raw_path="p")
    assert q.enqueue(_spec(mutable=True), timedelta(hours=24)) == "kept"
    clock.now += timedelta(hours=25)
    assert q.enqueue(_spec(mutable=True), timedelta(hours=24)) == "refresh"
    assert len(q.pending("football_data")) == 1


def test_recover_interrupted_and_retryable(db):
    q = JobQueue(db, FixedClock())
    for key in ("a", "b", "c"):
        q.enqueue(_spec(key))
    a, b, c = q.pending("football_data")
    q.mark_running(a.job_id)                                   # corte a mitad
    q.record_failure(b.job_id, error="HTTP 503", http_status=503, permanent=False,
                     max_attempts=1, retry_in=2)               # reintentable agotado
    q.record_failure(c.job_id, error="HTTP 404", http_status=404, permanent=True,
                     max_attempts=5, retry_in=2)               # permanente
    assert q.counts("football_data") == {"running": 1, "failed": 2}
    assert q.recover("football_data") == (1, 1)
    assert q.counts("football_data") == {"pending": 2, "failed": 1}


def test_failure_schedules_backoff(db):
    clock = FixedClock()
    q = JobQueue(db, clock)
    q.enqueue(_spec())
    job = q.pending("football_data")[0]
    assert q.record_failure(job.job_id, error="HTTP 500", http_status=500, permanent=False,
                            max_attempts=5, retry_in=60) == "pending"
    assert q.pending("football_data") == []          # aún no toca
    clock.now += timedelta(seconds=61)
    assert len(q.pending("football_data")) == 1


def test_retry_permanent_is_explicit(db):
    q = JobQueue(db, FixedClock())
    q.enqueue(_spec())
    job = q.pending("football_data")[0]
    q.record_failure(job.job_id, error="cuenta suspendida", http_status=None, permanent=True,
                     max_attempts=5, retry_in=1)
    assert q.recover("football_data") == (0, 0)          # no se reintenta solo
    assert q.retry_permanent("football_data") == 1       # solo si se pide
    assert len(q.pending("football_data")) == 1
