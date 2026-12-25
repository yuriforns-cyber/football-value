"""Escáner con respuestas SIMULADAS de OddsPapi (según su documentación; no hay ninguna real)."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from footvalue.evaluation import paper
from footvalue.ingest.http import FetchError
from footvalue.ingest.parsers.base import ParseError
from footvalue.scan import factory, runner
from footvalue.scan.oddspapi import OddsPapi, QuotaExceeded, _fixtures
from footvalue.schemas.config import AppConfig

from .conftest import FakeClient, FixedClock
from .test_radar import NOW, _client, loaded, market_only  # noqa: F401 - fixtures de pytest

KEY = "clave-secreta-de-prueba"
CHANGED = "2026-12-24T19:55:00.000Z"
TEAMS = {"1": "Fulham", "2": "Brighton & Hove Albion", "4": "Nadie FC"}
MARKETS = [
    {"marketId": 101, "marketName": "Full Time Result", "playerProp": False, "sportId": 10, "handicap": 0,
     "period": "fulltime", "marketType": "1x2",
     "outcomes": [{"outcomeId": i, "outcomeName": n} for i, n in ((101, "1"), (102, "X"), (103, "2"))]},
    {"marketId": 104, "marketName": "Both Teams To Score", "playerProp": False, "sportId": 10, "handicap": 0,
     "period": "fulltime", "marketType": "totals",
     "outcomes": [{"outcomeId": 104, "outcomeName": "Yes"}, {"outcomeId": 105, "outcomeName": "No"}]},
    {"marketId": 9, "marketName": "Over Under", "playerProp": False, "sportId": 10, "handicap": 2.5,
     "period": "fulltime", "marketType": "totals",
     "outcomes": [{"outcomeId": 91, "outcomeName": "Over"}, {"outcomeId": 92, "outcomeName": "Under"}]}]
TOURNAMENTS = [{"tournamentId": 17, "tournamentName": "Premier League", "categorySlug": "england"},
               {"tournamentId": 8, "tournamentName": "LaLiga", "categorySlug": "spain"}]
SHARP = {"101": (2.10, 3.50, 3.70), "9": (1.90, 1.96)}


def _book(prices: dict, **over) -> dict:
    ids = {"101": ("101", "102", "103"), "9": ("91", "92")}
    return {"bookmakerIsActive": True, "suspended": False, "markets": {
        m: {"marketActive": True, "outcomes": {o: {"players": {"0": {
            "active": True, "price": p, "changedAt": CHANGED, "bookmakerChangedAt": None}}}
            for o, p in zip(ids[m], values) if p}} for m, values in prices.items()}} | over


def _fx(slug: str, book: dict, **over) -> dict:
    return {"fixtureId": "f1", "participant1Id": 1, "participant2Id": 2, "sportId": 10, "tournamentId": 17,
            "statusId": 0, "startTime": "2026-12-26T15:00:00.000Z", "bookmakerOdds": {slug: book}} | over


class Provider:
    """Servidor simulado: guarda qué se le ha pedido."""

    def __init__(self, house, sharp=SHARP, fixture=None, **routes) -> None:
        self.bodies = {"markets": MARKETS, "tournaments": TOURNAMENTS, "participants": TEAMS} | routes
        fixture = fixture or {}
        self.odds = {"winamax.es": [_fx("winamax.es", house if "markets" in house else _book(house), **fixture)],
                     "pinnacle": [_fx("pinnacle", _book(sharp), **fixture)] if sharp else []}
        self.asked: list[str] = []

    def get(self, url, *, headers, timeout):
        parts, query = urlsplit(url), parse_qs(urlsplit(url).query)
        assert query["apiKey"] == [KEY]
        endpoint = parts.path.rsplit("/", 1)[1]
        self.asked.append(endpoint)
        body = self.odds[query["bookmaker"][0]] if endpoint == "odds-by-tournaments" else self.bodies[endpoint]
        if isinstance(body, BaseException):
            raise body
        status, doc = body if isinstance(body, tuple) else (200, body)
        return FakeClient({url: (status, json.dumps(doc).encode())}).get(url, headers=headers, timeout=timeout)


@pytest.fixture
def scan(loaded, market_only):  # noqa: F811
    conn, config, models, _ = loaded

    def go(server, now=NOW, cfg=None, **kw):
        cfg = cfg or config
        clock = now if callable(now) else FixedClock(now)
        api = OddsPapi(conn, cfg.sources.oddspapi, KEY, server, cfg.paths.data_dir, timeout=1, clock=clock)
        api.limiter.min_interval = 0
        return runner.run_scan(conn, cfg, provider=api, fixtures_client=_client(cfg),
                               models_for=lambda _lg: models, clock=clock, **kw)

    go.conn, go.config = conn, config
    return go


def _n(conn, table: str) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


VALUE = {"101": (2.35, 3.30, 3.40), "9": (1.85, 1.90)}


def test_scan_values_records_and_alerts_once(scan):
    server = Provider(VALUE)
    rep = scan(server)
    assert (rep.status, rep.priced, rep.evaluations, rep.signals, rep.new_alerts) == ("ok", 1, 5, 1, 1)
    assert rep.requests == 5 and server.asked.count("odds-by-tournaments") == 2
    bet = scan.conn.execute("SELECT * FROM paper_bets").fetchone()
    assert (bet["selection"], bet["odds"], bet["bookmaker"]) == ("home", 2.35, "winamax")
    assert json.loads(bet["reference_json"]) == {"home": 2.1, "draw": 3.5, "away": 3.7}
    why = {r["selection"]: r["discard_reason"] for r in
           scan.conn.execute("SELECT * FROM scan_evaluations WHERE market = 'match_odds_1x2'")}
    assert why["home"] is None and "umbral" in why["draw"]
    alert = scan.conn.execute("SELECT * FROM alerts").fetchone()
    assert "2.35" in alert["body"] and "no está demostrada" in alert["body"]
    assert _n(scan.conn, "decisions") == 0  # nunca apuesta
    # Otra pasada: se vuelve a valorar, pero ni señal ni aviso repetidos, y sin repetir catálogos.
    again = scan(Provider({"101": (2.40, 3.30, 3.40)}), NOW + timedelta(hours=1))
    assert again.requests == 2 and again.new_alerts == 0
    assert _n(scan.conn, "paper_bets") == 1 and _n(scan.conn, "alerts") == 1
    assert scan.conn.execute("SELECT odds FROM paper_bets").fetchone()[0] == 2.35


def test_suspicious_or_undated_price_gives_no_signal(scan):
    rep = scan(Provider({"101": (4.0, 3.3, 3.4)}))
    assert rep.evaluations == 3 and rep.signals == 0
    assert "sospechoso" in scan.conn.execute(
        "SELECT discard_reason FROM scan_evaluations WHERE selection = 'home'").fetchone()[0]
    undated = _book({"101": (2.35, 3.3, 3.4)})
    undated["markets"]["101"]["outcomes"]["101"]["players"]["0"]["changedAt"] = None
    assert scan(Provider(undated)).signals == 0
    assert _n(scan.conn, "paper_bets") == 0


@pytest.mark.parametrize("house, sharp", [
    (_book(VALUE, suspended=True), SHARP), (_book(VALUE, bookmakerIsActive=False), SHARP),
    (_book(VALUE), None), (_book({"101": VALUE["101"]}), {"101": (2.1, None, 3.7)})])
def test_nothing_is_valued_without_live_prices_and_full_reference(scan, house, sharp):
    rep = scan(Provider(house, sharp))
    assert (rep.priced, rep.evaluations, rep.signals) == (0, 0, 0)


@pytest.mark.parametrize("change", [
    {"startTime": "2026-12-26T15:30:00.000Z"}, {"statusId": 1}, {"statusId": 3}, {"tournamentId": 99}])
def test_match_that_does_not_fit_is_ignored(scan, change):
    assert scan(Provider(VALUE, fixture=change)).evaluations == 0


@pytest.mark.parametrize("home, away, accepted", [
    ("Derby County", "Preston North End", True),        # los dos son nuestro nombre con apellido
    ("Derby County", "Preston Athletic", True),
    ("Derby County", "Queens Park Rangers", False),     # un apodo no se adivina
    ("County Derby", "Preston North End", False),       # parecidos, pero no empiezan igual
    ("Sheffield Wednesday", "Bristol City", False)])    # se parecen a otro partido de esa hora
def test_two_long_names_are_enough_only_together(db, config, home, away, accepted):
    from types import SimpleNamespace

    from footvalue.ingest.entities import EntityResolver
    from footvalue.scan import matching

    ids = {n: db.execute("INSERT INTO teams (canonical_name, country, created_at) VALUES (?, 'x', 'x')",
                         (n,)).lastrowid for n in ("Derby", "Preston", "Sheffield United", "Bristol Rvs")}
    expected = [SimpleNamespace(home_id=ids[a], away_id=ids[b]) for a, b in
                (("Sheffield United", "Bristol Rvs"), ("Derby", "Preston"))]
    fx = SimpleNamespace(home_ref="71", away_ref="72", home=home, away=away)
    resolver = EntityResolver(db, config.entity_matching, FixedClock(NOW))
    found = matching.find(fx, expected, resolver, config)
    assert found is (expected[1] if accepted else None)
    status = {r["status"] for r in db.execute("SELECT status FROM entity_map WHERE source = 'oddspapi'")}
    assert status == {"auto" if accepted else "pending_review"}


def test_uncertain_team_goes_to_review(scan):
    rep = scan(Provider(VALUE, fixture={"participant2Id": 4}))
    assert rep.status == "partial" and rep.evaluations == 0 and "nombres dudosos" in rep.message()
    row = scan.conn.execute("SELECT * FROM entity_map WHERE source = 'oddspapi' AND external_id = '4'").fetchone()
    assert row["status"] == "pending_review" and row["internal_id"] is None


def test_match_started_during_the_scan_gives_no_signal(scan):
    late = datetime(2026, 12, 26, 15, 1, tzinfo=UTC)
    rep = scan(Provider(VALUE), now=lambda: late if _n(scan.conn, "scan_evaluations") else NOW)
    assert rep.evaluations == 5 and rep.signals == 0 and _n(scan.conn, "paper_bets") == 0


def test_pages_show_the_scan_and_the_alert(scan, ingest_raw_config, tmp_path, monkeypatch):
    import yaml
    from streamlit.testing.v1 import AppTest

    from .conftest import ROOT

    scan(Provider(VALUE))
    scan.conn.execute("UPDATE alerts SET expires_at = NULL")  # la prueba no depende del día en que se ejecute
    monkeypatch.setattr(factory, "get_secret", lambda *_a, **_k: None)
    file = tmp_path / "config.yaml"
    file.write_text(yaml.safe_dump(ingest_raw_config, allow_unicode=True), encoding="utf-8")
    monkeypatch.setenv("FOOTVALUE_CONFIG", str(file))
    app = AppTest.from_file(str(ROOT / "footvalue" / "ui" / "app.py"), default_timeout=60).run()
    assert "1 aviso" in app.sidebar.warning[0].value
    app.sidebar.radio[0].set_value("Escáner").run()
    assert not app.exception and "SEÑAL" in set(app.dataframe[1].value["Resultado"])
    app.sidebar.radio[0].set_value("Avisos").run()
    assert "Fulham – Brighton" in app.success[0].value
    app.main.button[0].click().run()
    assert not app.exception and "🔵" not in app.success[0].value


def test_no_matches_soon_costs_nothing(scan):
    server = Provider(VALUE)
    rep = scan(server, NOW - timedelta(days=5))
    assert rep.status == "ok" and rep.expected == 0 and server.asked == []


def test_wrong_tournament_is_refused(scan):
    bad = [{"tournamentId": 17, "tournamentName": "Superliga", "categorySlug": "denmark"}]
    server = Provider(VALUE, tournaments=bad)
    rep = scan(server)
    assert rep.status == "partial" and "Superliga" in rep.message()
    assert "odds-by-tournaments" not in server.asked


def test_key_never_appears_in_errors_logs_or_database(scan, caplog):
    leak = requests.exceptions.ChunkedEncodingError(f"https://x/v4/markets?apiKey={KEY}")
    fetch = FetchError(f"error de red: https://x?apiKey={KEY}", permanent=False)
    with caplog.at_level(logging.DEBUG):
        for body in (leak, fetch, (401, {"error": {"code": "INVALID_API_KEY", "message": KEY}}), (500, KEY)):
            rep = scan(Provider(VALUE, markets=body))
            assert rep.status == "error" and KEY not in rep.message()
    assert KEY not in caplog.text
    assert KEY not in "\n".join(scan.conn.iterdump())
    assert _n(scan.conn, "alerts") == 3  # los dos fallos de red son el mismo aviso
    assert not any(KEY in p.read_text("utf-8") for p in scan.config.paths.data_dir.rglob("*.json"))


def test_monthly_limit_is_respected(scan):
    raw = scan.config.model_dump(mode="json")
    raw["sources"]["oddspapi"]["monthly_request_limit"] = 6
    cfg = AppConfig.model_validate(raw)
    assert scan(Provider(VALUE), cfg=cfg).status == "ok"  # gasta 5
    server = Provider(VALUE)
    rep = scan(server, NOW + timedelta(hours=1), cfg=cfg)
    assert rep.status == "error" and "petici" in rep.message() and server.asked == []
    assert scan(Provider(VALUE), NOW + timedelta(days=1), cfg=cfg).status == "error"
    api = OddsPapi(scan.conn, cfg.sources.oddspapi, KEY, server, cfg.paths.data_dir, timeout=1,
                   clock=FixedClock(datetime(2027, 1, 1, tzinfo=UTC)))
    assert api.budget.left() == 6  # mes nuevo
    api._get("tournaments")
    assert api.budget.left() == 5


def test_only_one_scan_at_a_time_and_stale_is_closed(scan):
    runner._start(scan.conn, NOW, None)
    with pytest.raises(runner.ScanBusy):
        scan(Provider(VALUE), NOW + timedelta(minutes=5))
    assert scan(Provider(VALUE), NOW + timedelta(minutes=40)).status == "ok"
    assert [r["status"] for r in runner.last_runs(scan.conn)] == ["ok", "error"]


def test_uncalibrated_market_is_not_scanned(scan, monkeypatch):
    monkeypatch.setattr(runner.svc, "blend_weights", lambda _c: {"match_odds_1x2": 0.0})
    rep = scan(Provider(VALUE))
    assert rep.status == "error" and "make backtest" in rep.message()


def test_provider_shapes_and_ambiguous_markets(scan):
    one = {"fixtureId": "x"}
    assert list(_fixtures([one])) == list(_fixtures(one)) == list(_fixtures({"fixtures": [one]})) == [one]
    for bad in ({"a": 1}, "texto", [{"id": 1}]):
        with pytest.raises(ParseError):
            list(_fixtures(bad))
    twice = MARKETS + [MARKETS[0] | {"marketId": 555}]
    assert scan(Provider(VALUE, markets=twice)).status == "error"
    assert scan(Provider(VALUE, markets={"no": "lista"})).status == "error"


def test_quota_error_from_provider(scan):
    rep = scan(Provider(VALUE, markets=(429, {"error": {"code": "REQUEST_LIMIT_EXCEEDED"}})))
    assert rep.status == "error" and "cuota" in rep.message()
    assert issubclass(QuotaExceeded, RuntimeError)


def test_next_wait_spreads_the_quota(config):
    now = datetime(2026, 12, 1, tzinfo=UTC)
    assert runner.next_wait(config, 100_000, now) == timedelta(minutes=config.scanner.interval_minutes)
    assert timedelta(hours=5) < runner.next_wait(config, 240, now) < timedelta(hours=7)
    assert runner.next_wait(config, 1, now) > timedelta(days=30)


def test_scanner_is_off_until_key_and_switch(config, monkeypatch):
    monkeypatch.setattr(factory, "get_secret", lambda *_a, **_k: None)
    assert "ODDSPAPI_KEY" in factory.missing(config)
    monkeypatch.setattr(factory, "get_secret", lambda *_a, **_k: KEY)
    raw = config.model_dump(mode="json")
    raw["scanner"]["enabled"] = False
    assert "apagado" in factory.missing(AppConfig.model_validate(raw))
    raw["scanner"]["enabled"] = True
    assert factory.missing(AppConfig.model_validate(raw)) is None
    raw["scanner"]["markets"] = {"total_cards": "totals-bookings"}
    with pytest.raises(ValueError, match="solo admite"):
        AppConfig.model_validate(raw)


def test_settles_paper_after_scan(scan, monkeypatch):
    called = []
    monkeypatch.setattr(paper, "settle_paper", lambda *a: called.append(a))
    scan(Provider(VALUE))
    assert len(called) == 1
