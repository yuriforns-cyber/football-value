"""Copias de seguridad con restauración real y health check."""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta

import pytest

from footvalue.ops.backup import BackupError, backup, latest_manifest, restore, table_counts
from footvalue.ops.health import check_health

from .conftest import FixedClock, _client_for_tests


@pytest.fixture
def loaded(ingest_config, make_pipeline, tmp_path):
    pipe = make_pipeline(ingest_config, _client_for_tests())
    pipe.run(sources_=["football_data"], leagues=["E0"], seasons=["2023-2024"])
    return pipe, tmp_path / "data" / "test.sqlite", tmp_path / "data" / "raw"


def test_backup_and_real_restore(loaded, tmp_path):
    pipe, db, raw = loaded
    clock = FixedClock()
    res = backup(db, tmp_path / "bk", raw_dir=raw, keep_last=3, clock=clock)
    meta = json.loads(res.manifest.read_text())
    assert meta["restore_test"] == "ok" and res.table_counts["matches"] == 30
    assert not list((tmp_path / "bk").glob("*-wal"))

    # se corrompe el estado actual: se borran partidos y un crudo
    pipe.conn.execute("DELETE FROM match_stats")
    pipe.conn.close()
    victim = next(p for p in raw.rglob("*.csv"))
    victim.unlink()

    clock.now += timedelta(minutes=1)
    aside = restore(latest_manifest(tmp_path / "bk"), db, raw_dir=raw, clock=clock)
    assert table_counts(db) == res.table_counts
    assert victim.exists()                          # crudo que faltaba, restaurado
    assert table_counts(aside)["match_stats"] == 0  # la base anterior no se borra


def test_restore_rejects_tampered_backup(loaded, tmp_path):
    _, db, raw = loaded
    res = backup(db, tmp_path / "bk", raw_dir=None, keep_last=3, clock=FixedClock())
    conn = sqlite3.connect(res.db_file)
    conn.execute("DELETE FROM matches WHERE 0")  # no cambia filas...
    conn.execute("CREATE TABLE intruso (x)")     # ...pero sí el fichero
    conn.commit()
    conn.close()
    with pytest.raises(BackupError, match="sha256"):
        restore(res.manifest, db, raw_dir=None)


def test_backup_rotation(loaded, tmp_path):
    _, db, _ = loaded
    clock = FixedClock()
    for _ in range(4):
        backup(db, tmp_path / "bk", raw_dir=None, keep_last=2, clock=clock)
        clock.now += timedelta(hours=1)
    assert len(list((tmp_path / "bk").glob("*.json"))) == 2
    assert len(list((tmp_path / "bk").glob("*.sqlite"))) == 2


def test_health_flags_silent_sources_and_stale_league(ingest_config, loaded):
    pipe, _, _ = loaded
    # 2026-12-18: en temporada; Understat/API sin datos; E0 2026-27 sin partidos cargados
    rep = check_health(ingest_config, pipe.conn, FixedClock())
    assert not rep.ok
    text = " ".join(rep.errors)
    assert "understat: nunca" in text and "api_football: nunca" in text
    assert "E0: sin partidos de la temporada 2026-2027" in text


def test_health_stale_source_only_errors_in_season(ingest_config, loaded):
    pipe, _, _ = loaded
    cfg = ingest_config.model_copy(update={"sources": ingest_config.sources.model_copy(update={
        "understat": ingest_config.sources.understat.model_copy(update={"enabled": False}),
        "api_football": ingest_config.sources.api_football.model_copy(update={"enabled": False})})})
    late = FixedClock()
    late.now += timedelta(days=30)                      # enero: en temporada
    assert any("football_data: 30 días" in e for e in check_health(cfg, pipe.conn, late).errors)
    summer = FixedClock()
    summer.now = summer.now.replace(year=2027, month=6, day=20)   # fuera de temporada
    rep = check_health(cfg, pipe.conn, summer)
    assert not any("football_data" in e for e in rep.errors)
    assert any("football_data" in w for w in rep.warnings)
