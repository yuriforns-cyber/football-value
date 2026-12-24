"""Radar: próximos partidos (fixture REAL recortado del 2026-12-24) y cuota mínima con valor."""

from __future__ import annotations

from datetime import UTC, date, datetime, time

import pandas as pd
import pytest

from footvalue.ingest.http import FetchError, HttpResponse
from footvalue.ingest.parsers import football_data as fd
from footvalue.ingest.parsers.base import ParseError
from footvalue.models.production import fit_league
from footvalue.schemas.enums import MarketId, Selection
from footvalue.ui import radar
from footvalue.ui import service as svc

from .conftest import ROOT, FakeClient, _client_for_tests, fixture_bytes
from .synthetic import synthetic_league

NOW = datetime(2026, 12, 24, 20, 0, tzinfo=UTC)
CSV = "football_data/fixtures_2026-12-24.trim.csv"
# Como en la calibración real: el encogimiento cambia por tramos de cuota.
CALIBRATION = {"markets": {
    "match_odds_1x2": {"intercept": 0.0, "slope": 0.56, "calibrated_threshold": 0.0, "buckets": [
        {"lo": 2.0, "hi": 3.0, "n": 900, "intercept": 0.0, "slope": 0.9},
        {"lo": 3.0, "hi": 5.0, "n": 900, "intercept": -0.02, "slope": 0.5}]},
    "total_goals": {"intercept": 0.0, "slope": 0.86, "calibrated_threshold": None, "buckets": []}}}


def _no_models(_league):
    raise AssertionError("con w = 0 el radar no debe ajustar modelos")


@pytest.fixture
def market_only(monkeypatch):
    """Pesos reales del proyecto: w = 0 en 1X2 y goles (ADR 0004)."""
    monkeypatch.setattr(radar, "blend_weights", lambda _c: {"match_odds_1x2": 0.0, "total_goals": 0.0})
    monkeypatch.setattr(svc, "blend_weights", lambda _c: {"match_odds_1x2": 0.0, "total_goals": 0.0})


@pytest.fixture
def loaded(ingest_config, make_pipeline):
    pipe = make_pipeline(ingest_config, _client_for_tests())
    pipe.run(sources_=["football_data"], leagues=["E0"], seasons=["2023-2024"])
    fixtures = radar.fetch_fixtures(_client(ingest_config), ingest_config).fixtures
    matches = radar.upcoming(fixtures, ingest_config, pipe.conn, NOW)
    # Liga SINTÉTICA (el modelo de tarjetas exige 200 partidos) con los equipos de la prueba.
    df, _ = synthetic_league()
    ids = dict(zip((101, 102, 103, 104), (i for m in matches[1:] for i in (m.home_id, m.away_id))))
    df[["home_id", "away_id"]] = df[["home_id", "away_id"]].replace(ids)
    as_of = df["match_date"].max() + pd.Timedelta(days=1)
    return pipe.conn, ingest_config, fit_league(df, "E0", as_of, ingest_config), matches


def _client(config, body=None):
    return FakeClient({config.sources.football_data.fixtures_url: body or fixture_bytes(CSV)})


def _by_home(matches, home):
    return next(m for m in matches if m.fixture.home == home)


def test_parse_fixtures_reads_average_odds(config):
    odds = config.sources.football_data.odds_columns["market_avg"]
    rows, stats = fd.parse_fixtures(fixture_bytes(CSV), odds=odds)
    assert len(rows) == 4 and not stats.counts["rows_invalid"]
    villa = next(r for r in rows if r.home == "Aston Villa")
    assert (villa.match_date, villa.kickoff_local, villa.referee) == (date(2026, 12, 26), time(12, 30),
                                                                      "R Jones")
    assert villa.odds[MarketId.MATCH_ODDS_1X2, Selection.HOME] == 2.16
    assert villa.odds[MarketId.TOTAL_GOALS, Selection.UNDER] == 1.91


def test_parse_fixtures_tolerates_bad_rows(config):
    odds = config.sources.football_data.odds_columns["market_avg"]
    body = ("Div,Date,Time,HomeTeam,AwayTeam,AvgH,AvgD,AvgA\n"
            "E0,ayer,12:30,A,B,2,3,4\nE0,26/12/2026,,C,D,,x,0.5\nE0,26/12/2026,15:00,,F,2,3,4\n")
    rows, stats = fd.parse_fixtures(body.encode(), odds=odds)
    assert [r.home for r in rows] == ["C"] and rows[0].kickoff_local is None and rows[0].odds == {}
    assert stats.counts["rows_invalid"] == 2 and stats.counts["odds_invalid"] == 2
    with pytest.raises(ParseError):
        fd.parse_fixtures(b"Div,Date\nE0,26/12/2026\n", odds=odds)


def test_fetch_reports_errors_and_update_time(config):
    url = config.sources.football_data.fixtures_url
    for bad in ((503, b""), b"<html>HomeTeam en mantenimiento</html>"):
        with pytest.raises(FetchError):
            radar.fetch_fixtures(FakeClient({url: bad}), config)

    class Dated:
        def get(self, url, *, headers, timeout):
            return HttpResponse(200, fixture_bytes(CSV), url,
                                {"Last-Modified": "Thu, 24 Dec 2026 14:45:11 GMT"})

    assert radar.fetch_fixtures(Dated(), config).updated_at == datetime(2026, 12, 24, 14, 45, 11, tzinfo=UTC)
    assert radar.fetch_fixtures(_client(config), config).updated_at is None


def test_upcoming_filters_and_converts_time(loaded):
    conn, config, _, matches = loaded
    assert {m.league for m in matches} == {"E0"}                  # la National League (EC) no se sigue
    assert [m.fixture.home for m in matches] == ["Aston Villa", "Fulham", "Newcastle"]
    villa = matches[0]
    assert f"{villa.kickoff:%H:%M}" == "13:30"                    # 12:30 de Londres
    assert villa.home_id is not None and villa.away_id is None    # Leeds no está en la base de prueba
    before = conn.total_changes
    later = datetime(2026, 12, 26, 12, 30, tzinfo=UTC)            # justo al empezar el Villa
    left = radar.upcoming([m.fixture for m in matches], config, conn, later)
    assert [m.fixture.home for m in left] == ["Fulham", "Newcastle"]
    assert conn.total_changes == before


@pytest.mark.parametrize("calibration", [None, CALIBRATION])
def test_minimum_odds_agree_with_the_sheet(loaded, market_only, calibration):
    """En la cuota mínima la ficha dice APOSTAR; un céntimo menos, no."""
    conn, config, models, matches = loaded
    match = _by_home(matches, "Fulham")
    prices = radar.market_prices(match, config, calibration, _no_models)
    assert len(prices) == 5
    cards = [p for p in radar.card_prices(match, config, calibration, lambda _l: models) if p.min_odds]
    assert cards
    reference = {m: {p.selection: p.reference for p in prices if p.market == m}
                 for m in ("match_odds_1x2", "total_goals")}
    minput = svc.MatchInput("E0", match.home_id, match.away_id, match.fixture.match_date,
                            referee_id=match.referee_id)

    def signal(p, odds):
        inp = svc.OddsInput(p.market, p.line, {p.selection: odds}, reference.get(p.market, {}))
        cand, = svc.build_candidates(models, minput, [inp], config, conn, NOW, "winamax", calibration)
        assert cand.p_final == pytest.approx(p.p_final)
        return cand.assessment.signal

    checked = 0
    for p in prices + cards:
        if p.min_odds is None:
            continue
        mcfg = config.market(MarketId(p.market))
        assert signal(p, p.min_odds) and signal(p, mcfg.max_odds)
        assert not signal(p, round(p.min_odds - 0.01, 2))
        checked += 1
    assert checked >= 5


def test_minimum_odds_hold_for_every_higher_price(config):
    """Aunque el encogimiento salte entre tramos, «esta cuota o más» siempre da señal."""
    market, mcfg = "match_odds_1x2", config.market(MarketId.MATCH_ODDS_1X2)
    for p in (0.30, 0.345, 0.36, 0.45, 0.60):
        best = radar.min_signal_odds(p, market, config, CALIBRATION)
        for cents in range(round(best * 100), round(mcfg.max_odds * 100) + 1):
            odds = cents / 100
            ev = radar.cal.shrinkage_for(CALIBRATION, market, odds, config).apply(p * odds - 1)
            assert ev >= mcfg.ev_threshold, (p, odds)
    assert radar.min_signal_odds(0.01, market, config, CALIBRATION) is None        # fuera de rango
    assert radar.min_signal_odds(0.9, "total_corners", config, CALIBRATION) is None  # no se apuesta


def test_unknown_team_and_missing_odds(loaded, market_only):
    _, config, models, matches = loaded
    villa = _by_home(matches, "Aston Villa")
    assert len(radar.market_prices(villa, config, None, _no_models)) == 5  # basta con el mercado
    assert radar.card_prices(villa, config, None, lambda _l: models) == []  # el modelo no lo conoce
    del villa.fixture.odds[MarketId.MATCH_ODDS_1X2, Selection.DRAW]
    assert {p.market for p in radar.market_prices(villa, config, None, _no_models)} == {"total_goals"}


def test_model_weight_is_respected(loaded, monkeypatch):
    _, config, models, matches = loaded
    monkeypatch.setattr(radar, "blend_weights", lambda _c: {"match_odds_1x2": 1.0, "total_goals": 0.0})
    fulham = _by_home(matches, "Fulham")
    home = radar.market_prices(fulham, config, None, lambda _l: models)[0]
    expected = {(p.market, p.selection): p.p_model
                for p in svc.price_match(models, fulham.home_id, fulham.away_id, config, fulham.referee_id)}
    assert home.p_final == pytest.approx(expected["match_odds_1x2", "home"])


def test_streamlit_radar_page(loaded, market_only, ingest_raw_config, tmp_path, monkeypatch):
    """La página muestra los partidos, las tarjetas y un aviso claro si la fuente falla."""
    import streamlit as st
    import yaml
    from streamlit.testing.v1 import AppTest

    ingest_raw_config["paths"]["models_dir"] = str(tmp_path / "models")  # sin calibración local
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(yaml.safe_dump(ingest_raw_config, allow_unicode=True), encoding="utf-8")
    monkeypatch.setenv("FOOTVALUE_CONFIG", str(cfg_file))
    monkeypatch.setattr("footvalue.ingest.clock.utc_now", lambda: NOW)
    fake = _client(loaded[1])
    monkeypatch.setattr("footvalue.ingest.http.RequestsClient", lambda _ua: fake)
    monkeypatch.setattr("footvalue.models.production.fit_league", lambda *_a: loaded[2])
    st.cache_data.clear()
    st.cache_resource.clear()
    app = AppTest.from_file(str(ROOT / "footvalue" / "ui" / "app.py"), default_timeout=60).run()
    app.sidebar.radio[0].set_value("Radar").run()
    assert not app.exception
    table = app.dataframe[0].value
    assert list(table["Partido"]) == ["Aston Villa – Leeds", "Fulham – Brighton", "Newcastle – Man City"]
    assert table["Cuándo"][0] == "sáb 26/12 13:30"
    villa = radar.market_prices(loaded[3][0], loaded[1], None, _no_models)[0]
    assert table["Local"][0] == f"{villa.min_odds:.2f}".replace(".", ",")
    next(r for r in app.radio if r.label == "Mercado").set_value("Tarjetas").run()
    assert not app.exception
    cards = app.dataframe[0].value
    assert cards["+3,5"][0] == "" and cards["+3,5"][1]
    assert len(fake.calls) == 1                                   # una sola descarga por hora
    fake.routes = {k: (503, b"") for k in fake.routes}
    next(b for b in app.button if b.label == "Volver a descargar").click().run()
    assert not app.exception and "No se han podido descargar" in app.error[0].value
    st.cache_data.clear()
    st.cache_resource.clear()
