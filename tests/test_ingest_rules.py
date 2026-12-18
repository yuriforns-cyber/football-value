"""Reglas de arquitectura y piezas sueltas de la ingesta."""

from __future__ import annotations

import ast
import shutil
import sqlite3
from pathlib import Path

import pytest

from footvalue.db.migrate import MIGRATIONS_DIR, migrate
from footvalue.ingest.entities import normalize_name
from footvalue.ingest.parsers import understat
from footvalue.ingest.parsers.api_football import absence_kind
from footvalue.ingest.parsers.base import ParseError
from footvalue.ingest.sources import football_data_code, is_current_season

from .conftest import ROOT, fixture_bytes

PARSERS_DIR = ROOT / "footvalue" / "ingest" / "parsers"
NETWORK_MODULES = {"requests", "urllib", "http", "socket", "httpx", "aiohttp",
                   "footvalue.ingest.http", "footvalue.ingest.fetch"}


@pytest.mark.parametrize("path", sorted(PARSERS_DIR.glob("*.py")), ids=lambda p: p.name)
def test_parsers_never_import_network_code(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    bad = {m for m in imported if m.split(".")[0] in NETWORK_MODULES or m in NETWORK_MODULES}
    assert not bad, f"{path.name} importa código de red: {bad}"


def test_parsers_do_not_hardcode_team_names():
    """Los nombres de equipo se corrigen en entity_map, nunca en el parser."""
    for path in PARSERS_DIR.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for name in ("Man United", "Manchester United", "Nott'm Forest", "Wolves"):
            assert name not in text, f"{path.name} contiene el nombre '{name}'"


def test_normalize_name():
    assert normalize_name("Atlético de Madrid") == "atletico de madrid"
    assert normalize_name("AFC Bournemouth", ["afc"]) == "bournemouth"
    assert normalize_name("Nott'm Forest") == "nott m forest"
    assert normalize_name("FC", ["fc"]) == "fc"  # no deja el nombre vacío


def test_season_helpers():
    from datetime import date

    assert football_data_code("2016-2017") == "1617" and football_data_code("2099-2100") == "9900"
    assert is_current_season("2026-2027", date(2026, 12, 18))
    assert not is_current_season("2025-2026", date(2026, 12, 18))


def test_understat_legacy_html_format():
    """Formato histórico (datos incrustados con escapes \\xNN), MOCK sintético."""
    payload = ('[{"id":"1","isResult":true,"h":{"id":"9","title":"Atl\\xc3\\xa9tico"},'
               '"a":{"id":"8","title":"Getafe"},"goals":{"h":"1","a":"0"},'
               '"xG":{"h":"1.2","a":"0.4"},"datetime":"2023-08-14 20:00:00"}]')
    escaped = payload.replace('"', "\\x22")
    html = f"<script>var datesData = JSON.parse('{escaped}');</script>".encode()
    matches = understat.parse_league(html)
    assert matches[0].home_name == "Atlético" and matches[0].home_xg == 1.2


def test_understat_maintenance_page_rejected():
    with pytest.raises(ParseError):
        understat.parse_league(fixture_bytes("understat/maintenance_REAL.html"))


def test_understat_league_mock_skips_unplayed():
    matches = understat.parse_league(fixture_bytes("understat/league_E0_2023_MOCK.json"))
    assert len(matches) == 30  # el partido sin jugar (isResult=false) se descarta


@pytest.mark.parametrize("reason,kind", [("Knee Injury", "injury"), ("Red Card", "suspension"),
                                         ("Suspended", "suspension"), ("Illness", "injury")])
def test_absence_kind(config, reason, kind):
    assert absence_kind(reason, "Missing Fixture",
                        config.sources.api_football.suspension_keywords) == kind


def test_migration_0002_preserves_existing_rows(tmp_path):
    only_first = tmp_path / "m"
    only_first.mkdir()
    shutil.copy(MIGRATIONS_DIR / "0001_initial.sql", only_first)
    conn = sqlite3.connect(tmp_path / "t.sqlite", isolation_level=None)
    conn.execute("PRAGMA foreign_keys = ON")
    migrate(conn, only_first)
    now = "2026-01-01T00:00:00+00:00"
    conn.execute("INSERT INTO competitions (code, name, country, tier) VALUES ('E0','PL','ENG',1)")
    conn.execute("INSERT INTO teams (canonical_name, created_at) VALUES ('A', ?), ('B', ?)", (now, now))
    conn.execute("INSERT INTO matches (competition_id, season, match_date, home_team_id, "
                 "away_team_id, source, fetched_at) VALUES (1,'2025-2026','2025-08-16',1,2,'manual',?)",
                 (now,))
    conn.execute("INSERT INTO odds_snapshots (match_id, bookmaker, market, selection, line, odds, "
                 "captured_at, snapshot_kind, source, fetched_at) VALUES "
                 "(1,'pinnacle','match_odds_1x2','home',NULL,2.0,?,'closing','manual',?)", (now, now))
    assert migrate(conn)[0] == "0002_ingest"
    assert conn.execute("SELECT odds, captured_at_exact FROM odds_snapshots").fetchone() == (2.0, 1)
    with pytest.raises(sqlite3.DatabaseError, match="solo inserción"):
        conn.execute("UPDATE odds_snapshots SET odds = 3.0")
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()
