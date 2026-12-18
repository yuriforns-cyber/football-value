"""Parser de football-data con fixtures REALES recortados."""

from __future__ import annotations

from datetime import date, time

import pytest

from footvalue.ingest.parsers import football_data as fd
from footvalue.ingest.parsers.base import ParseError
from footvalue.schemas.enums import MarketId, Selection, SnapshotKind

from .conftest import fixture_bytes


def _parse(config, rel):
    src = config.sources.football_data
    return fd.parse(fixture_bytes(rel), odds_columns=src.odds_columns,
                    closing_suffix=src.closing_suffix)


def test_modern_file_full_stats_and_odds(config):
    parsed = _parse(config, "football_data/E0_2023-2024.trim.csv")
    assert parsed.total_rows == 30 and len(parsed.rows) == 30
    row = parsed.rows[0]
    assert (row.match_date, row.kickoff_local, row.home, row.away) == (
        date(2023, 8, 11), time(20, 0), "Burnley", "Man City")
    assert row.referee == "C Pawson"
    assert row.stats["home_goals_ft"] == 0 and row.stats["away_goals_ft"] == 3
    assert row.stats["home_red"] == 1 and row.stats["away_shots"] == 17
    assert row.stats["home_xg"] is None  # 2023-24 no trae xG
    quotes = {(q.bookmaker, q.kind, q.market, q.selection): q.odds for q in row.odds}
    # Valores leídos del CSV real (PSCH, PC>2.5, MaxH)
    assert quotes[("pinnacle", SnapshotKind.CLOSING, MarketId.MATCH_ODDS_1X2, Selection.HOME)] > 1
    assert {q.bookmaker for q in row.odds} == {"pinnacle", "market_max", "market_avg"}
    assert len(row.odds) == 3 * 10  # 3 casas x (pre-cierre + cierre) x (1X2 + O/U)


def test_old_file_two_digit_year_no_time_no_stats(config):
    parsed = _parse(config, "football_data/SP2_2016-2017.trim.csv")
    row = parsed.rows[0]
    assert row.match_date == date(2016, 8, 19) and row.kickoff_local is None
    assert row.stats["home_corners"] is None and row.stats["home_yellow"] is None
    assert row.referee is None
    books = {q.bookmaker for q in row.odds}
    assert {"betbrain_max", "betbrain_avg"} <= books and "market_max" not in books
    assert not any(q.bookmaker == "pinnacle" and q.market == MarketId.TOTAL_GOALS for q in row.odds)


def test_current_season_has_xg_and_no_pinnacle(config):
    parsed = _parse(config, "football_data/SP1_2026-2027.trim.csv")
    row = parsed.rows[0]
    assert row.stats["home_xg"] == pytest.approx(1.93) and row.stats["away_xg"] == pytest.approx(0.24)
    books = {q.bookmaker for r in parsed.rows for q in r.odds}
    assert "pinnacle" not in books and "betfair_exchange" in books


def test_pinnacle_disappears_mid_season(config):
    parsed = _parse(config, "football_data/G1_2025-2026.trim.csv")
    # Las filas del fixture se eligieron por PSH (pre-cierre). Dato real: en G1 hay
    # 54 partidos con PSH y 55 con PSCH, así que una fila sin PSH sí tiene cierre.
    pre = [any(q.bookmaker == "pinnacle" and q.kind == SnapshotKind.PRE_CLOSING for q in r.odds)
           for r in parsed.rows]
    assert pre.count(True) == 5 and pre.count(False) == 5


def test_html_or_missing_columns_rejected(config):
    src = config.sources.football_data
    with pytest.raises(ParseError):
        fd.parse(b"<html>error</html>", odds_columns=src.odds_columns, closing_suffix="C")
    with pytest.raises(ParseError):
        fd.parse(b"Date,HomeTeam,AwayTeam\n01/01/2024,A,B\n", odds_columns=src.odds_columns,
                 closing_suffix="C")


def test_invalid_rows_counted_not_crashing(config):
    content = (b"Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,HC,AC,PSH,PSD,PSA\n"
               b"E0,99/99/2024,A,B,1,0,5,3,2.0,3.0,4.0\n"
               b"E0,10/08/2024,A,B,1,0,x,3,0.5,3.0,4.0\n")
    parsed = fd.parse(content, odds_columns=config.sources.football_data.odds_columns,
                      closing_suffix="C")
    assert parsed.stats.counts["rows_invalid"] == 1
    assert parsed.stats.counts["values_invalid"] == 1 and parsed.stats.counts["odds_invalid"] == 1
    assert parsed.rows[0].stats["home_corners"] is None


def test_corrupt_source_row_discards_stats_block(config):
    """Fila real corrupta en football-data (G1 2026-27): no se carga como dato válido."""
    parsed = _parse(config, "football_data/G1_2026-2027_corrupt_row.trim.csv")
    good, bad = parsed.rows
    assert good.stats["home_shots"] == 13 and good.stats["home_xg"] == pytest.approx(0.55)
    assert bad.stats["home_goals_ft"] == 0 and bad.stats["away_goals_ft"] == 3  # goles coherentes
    for field_name in fd.BLOCK_FIELDS:
        assert bad.stats[field_name] is None, field_name
    assert parsed.stats.counts["stat_blocks_discarded"] == 1


def test_half_time_goals_above_full_time_are_dropped(config):
    content = b"Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,HTHG,HTAG,HS,HST\nE0,10/08/2024,A,B,1,0,2,0,5,3\n"
    parsed = fd.parse(content, odds_columns=config.sources.football_data.odds_columns,
                      closing_suffix="C")
    row = parsed.rows[0]
    assert row.stats["home_goals_ht"] is None and row.stats["home_goals_ft"] == 1
    assert row.stats["home_shots"] == 5  # el resto del bloque es coherente: se conserva
