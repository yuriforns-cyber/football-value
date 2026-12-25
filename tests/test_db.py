from __future__ import annotations

import sqlite3

import pytest

from footvalue.db.connection import connect
from footvalue.db.migrate import available_migrations, migrate
from footvalue.schemas.canonical import ALL_ROW_MODELS

EXPECTED_TABLES = {
    "competitions", "teams", "players", "referees", "entity_map", "matches", "match_referees",
    "match_stats", "shots", "player_match_stats", "lineups", "injuries_suspensions",
    "odds_snapshots", "model_outputs", "decisions", "results", "ingest_jobs", "schema_migrations",
    "raw_files", "api_usage", "match_external_ids",
    "risk_events", "bookmaker_accounts", "config_snapshots", "runs", "paper_bets",
    "scan_runs", "scan_evaluations", "alerts", "house_odds", "house_odds_files",
}
EXPECTED_VIEWS = {"v_player_stats_90", "v_match_xg", "v_review_queue"}
RAW_TABLES = {
    "raw_files", "matches", "match_referees", "match_stats", "shots", "player_match_stats", "lineups",
    "injuries_suspensions", "odds_snapshots",
}
NOW = "2026-12-18T10:00:00+00:00"


def _objects(conn, kind):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = ?", (kind,))}


def _columns(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def test_all_tables_and_views_created(db):
    assert _objects(db, "table") == EXPECTED_TABLES
    assert _objects(db, "view") == EXPECTED_VIEWS
    for view in EXPECTED_VIEWS:
        db.execute(f"SELECT * FROM {view}").fetchall()  # las vistas compilan


def test_database_starts_empty(db):
    for table in EXPECTED_TABLES - {"schema_migrations"}:
        assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_migrate_is_idempotent(tmp_config):
    conn = connect(tmp_config.database)
    first = migrate(conn)
    second = migrate(conn)
    conn.close()
    conn = connect(tmp_config.database)
    third = migrate(conn)
    assert first == [p.stem for p in available_migrations()]
    assert second == [] and third == []
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == len(first)


def test_raw_tables_have_provenance(db):
    for table in RAW_TABLES:
        assert {"source", "fetched_at"} <= _columns(db, table), table


@pytest.mark.parametrize("model", ALL_ROW_MODELS, ids=lambda m: m.table)
def test_pydantic_models_match_tables(db, model):
    assert set(model.model_fields) == _columns(db, model.table)


@pytest.fixture
def seeded(db):
    db.execute("INSERT INTO competitions (code, name, country, tier) VALUES ('E0','Premier League','Inglaterra',1)")
    db.execute("INSERT INTO teams (canonical_name, created_at) VALUES ('Arsenal', ?), ('Chelsea', ?)", (NOW, NOW))
    db.execute(
        "INSERT INTO matches (competition_id, season, match_date, home_team_id, away_team_id, source, fetched_at) "
        "VALUES (1, '2025-2026', '2025-08-16', 1, 2, 'manual', ?)", (NOW,)
    )
    return db


def _insert_odds(conn, *, market="match_odds_1x2", selection="home", line=None, odds=2.0):
    conn.execute(
        "INSERT INTO odds_snapshots (match_id, bookmaker, market, selection, line, odds, captured_at, "
        "snapshot_kind, source, fetched_at) VALUES (1, 'pinnacle', ?, ?, ?, ?, ?, 'closing', 'manual', ?)",
        (market, selection, line, odds, NOW, NOW),
    )


def test_odds_snapshots_are_append_only(seeded):
    _insert_odds(seeded)
    with pytest.raises(sqlite3.DatabaseError, match="solo inserción"):
        seeded.execute("UPDATE odds_snapshots SET odds = 3.0")
    with pytest.raises(sqlite3.DatabaseError, match="solo inserción"):
        seeded.execute("DELETE FROM odds_snapshots")


def test_odds_natural_key_blocks_duplicates(seeded):
    _insert_odds(seeded)
    with pytest.raises(sqlite3.IntegrityError):
        _insert_odds(seeded)
    _insert_odds(seeded, market="total_goals", selection="over", line=2.5)
    with pytest.raises(sqlite3.IntegrityError):  # NULL-safe también con línea
        _insert_odds(seeded, market="total_goals", selection="over", line=2.5)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"odds": 1.0},                                              # cuota imposible
        {"market": "total_goals", "selection": "over", "line": None},  # falta línea
        {"market": "match_odds_1x2", "selection": "over"},          # selección incoherente
    ],
)
def test_odds_checks(seeded, kwargs):
    with pytest.raises(sqlite3.IntegrityError):
        _insert_odds(seeded, **kwargs)


def test_foreign_keys_enforced(db):
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO match_stats (match_id, source, fetched_at) VALUES (999, 'manual', ?)", (NOW,)
        )


def test_entity_map_review_queue(db):
    db.execute(
        "INSERT INTO entity_map (source, entity_type, external_key, external_name, status, "
        "created_at) VALUES ('football_data', 'team', 'name:Inglaterra|Man United', 'Man United', "
        "'pending_review', ?)", (NOW,)
    )
    assert db.execute("SELECT COUNT(*) FROM v_review_queue").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError):  # auto sin internal_id
        db.execute(
            "INSERT INTO entity_map (source, entity_type, external_key, external_name, status, "
            "created_at) VALUES ('football_data', 'team', 'name:Inglaterra|Man City', 'Man City', "
            "'auto', ?)", (NOW,)
        )


def test_player_stats_90_view(seeded):
    seeded.execute("INSERT INTO players (canonical_name, created_at) VALUES ('Jugador X', ?)", (NOW,))
    seeded.execute(
        "INSERT INTO player_match_stats (match_id, player_id, team_id, source, fetched_at, minutes, goals) "
        "VALUES (1, 1, 1, 'manual', ?, 45, 1)", (NOW,)
    )
    row = seeded.execute("SELECT goals_90, minutes FROM v_player_stats_90").fetchone()
    assert row["minutes"] == 45 and row["goals_90"] == pytest.approx(2.0)
