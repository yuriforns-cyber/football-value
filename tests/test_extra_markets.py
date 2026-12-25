"""Mercados derivados del marcador (ADR 0014): qué es cada apuesta, cuánto vale y cuándo avisa."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError

from footvalue import analysis
from footvalue.evaluation import paper
from footvalue.models import derived
from footvalue.scan import extra, factory, runner
from footvalue.scan.oddspapi import OddsPapi, Price, ProviderFixture
from footvalue.schemas.config import EXTRA_MARKETS, AppConfig
from footvalue.ui import service as svc
from footvalue.validation import derived as measured

from .conftest import ROOT, FixedClock
from .test_models import league  # noqa: F401 - fixture de pytest
from .test_paper import env  # noqa: F401 - fixture de pytest
from .test_radar import NOW, _client, loaded, market_only  # noqa: F401 - fixtures de pytest
from .test_scan import CHANGED, KEY, MARKETS, SHARP, Provider

GOOD = {"apta": True, "motivo": None, "a": 0.0, "b": 1.0, "n": 7000}
P_1X2 = {"home": 0.45, "draw": 0.28, "away": 0.27}


@pytest.fixture
def raw_config(raw_config, tmp_path):
    """Carpeta de modelos propia: algunas pruebas escriben en ella."""
    models = tmp_path / "models"
    shutil.copytree(raw_config["paths"]["models_dir"], models)
    raw_config["paths"]["models_dir"] = str(models)
    return raw_config


def _doc(**changes) -> dict:
    none = {"apuestas": 0, "evidencia": "sin_datos", "yield": None}
    return {"partidos": 24531, "temporadas": ["2021-2022", "2025-2026"], "examen_desde": "2024-2025",
            "handicap": {"bet365": none, "mejor_cuota": none}, "casos": {measured.case_key(*c): GOOD | changes for c in measured.CASES}}


# ------------------------------------------------------------------ qué es cada apuesta
@pytest.mark.parametrize("bet, score, expected", [
    (("goals_lines", "over", 3.5), (2, 2), 1), (("goals_lines", "under", 3.5), (2, 2), -1),
    (("goals_lines", "over", 3.0), (2, 1), 0), (("home_goals", "over", 1.5), (1, 5), -1),
    (("away_goals", "over", 1.5), (1, 5), 1), (("away_goals", "under", 2.0), (4, 2), 0),
    (("asian_handicap", "home", -1.5), (2, 1), -1), (("asian_handicap", "home", -1.0), (2, 1), 0),
    (("asian_handicap", "away", -1.5), (2, 1), 1), (("asian_handicap", "home", 1.5), (0, 1), 1),
    (("asian_handicap", "away", 1.5), (0, 1), -1), (("asian_handicap", "away", 1.5), (0, 2), 1),
    (("both_teams_score", "yes", None), (1, 1), 1), (("both_teams_score", "no", None), (3, 0), 1),
    (("double_chance", "home_draw", None), (1, 1), 1), (("double_chance", "home_away", None), (1, 1), -1),
    (("double_chance", "draw_away", None), (1, 0), -1), (("draw_no_bet", "away", None), (0, 0), 0),
    (("draw_no_bet", "home", None), (1, 0), 1)])
def test_who_wins_each_bet(bet, score, expected):
    assert np.sign(derived.margin(*bet, *score)) == expected


@pytest.mark.parametrize("bet", [("goals_lines", "over", 2.25), ("goals_lines", "over", None),
                                 ("both_teams_score", "yes", 1.0), ("both_teams_score", "over", None)])
def test_badly_defined_bets_are_refused(bet):
    with pytest.raises(ValueError):
        derived.margin(*bet, 1, 1)


def test_handicap_is_described_from_the_side_you_bet():
    assert derived.describe("asian_handicap", "home", -1.5) == "hándicap local −1,5"
    assert derived.describe("asian_handicap", "away", -1.5) == "hándicap visitante +1,5"
    assert derived.describe("asian_handicap", "away", 0.0) == "hándicap visitante 0"


def test_config_names_match_the_definitions(config):
    assert set(derived.MARKETS) == EXTRA_MARKETS
    assert {m for m, *_ in measured.CASES} == EXTRA_MARKETS


# ------------------------------------------------------------------ cuánto vale
def test_cross_matrix_reproduces_the_market_exactly():
    rng = np.random.default_rng(3)
    lh, la = rng.uniform(0.6, 2.4, 50), rng.uniform(0.6, 2.0, 50)
    m = derived.low_score_correction(derived.poisson_matrix(lh, la), lh, la, rng.uniform(-0.12, 0.05, 50))
    hg, ag = np.indices(m.shape[1:])
    want = [(m * c).sum(axis=(1, 2)) for c in (hg > ag, hg == ag, hg < ag, hg + ag > 2.5)]
    got = derived.market_matrix(*want)
    for case, p in zip((hg > ag, hg == ag, hg < ag, hg + ag > 2.5), want):
        assert np.allclose((got * case).sum(axis=(1, 2)), p, atol=1e-5)
    assert np.allclose(got.sum(axis=(1, 2)), 1) and (got >= 0).all()


def test_equivalent_bets_cost_the_same():
    m = derived.market_matrix(0.45, 0.28, 0.27, 0.5)[0]
    p = lambda *b: float(derived.probability(m, *b))  # noqa: E731
    assert p("asian_handicap", "home", -0.5) == pytest.approx(0.45, abs=1e-5)
    assert p("asian_handicap", "home", 0.5) == pytest.approx(p("double_chance", "home_draw", None))
    assert p("asian_handicap", "away", 0.0) == pytest.approx(p("draw_no_bet", "away", None))
    for market, spec in derived.MARKETS.items():
        if len(spec.selections) == 2:
            line = 1.0 if spec.lined else None
            assert sum(p(market, s, line) for s in spec.selections) == pytest.approx(1)
    for s in derived.MARKETS["double_chance"].selections:
        assert derived.reference("double_chance", s, {}, P_1X2) == pytest.approx(
            {"home_draw": 0.73, "home_away": 0.72, "draw_away": 0.55}[s])
    assert derived.reference("draw_no_bet", "home", {}, P_1X2) == pytest.approx(0.45 / 0.72)
    assert derived.reference("both_teams_score", "no", {"yes": 1.9, "no": 1.9}, P_1X2) == 0.5


# ------------------------------------------------------------------ cuándo avisa
def _fixture(prices: dict) -> ProviderFixture:
    prices = {k: {s: Price(o, CHANGED) if isinstance(o, float) else o for s, o in v.items()}
              for k, v in prices.items()}
    return ProviderFixture("f", 17, "1", "2", "A", "B", datetime(2026, 12, 26, 15, tzinfo=UTC), 0, prices)


MAIN = {("match_odds_1x2", None): {"home": 2.10, "draw": 3.50, "away": 3.70},
        ("total_goals", 2.5): {"over": 1.90, "under": 1.96}}
BET = ("home_goals", 1.5)


def _quote_for(loaded, odds, sharp=None, doc=None, main=MAIN, bet=BET):  # noqa: F811
    """La cuota «más de 1,5 goles del local», con Pinnacle de acuerdo con el cálculo cruzado."""
    _, config, models, matches = loaded
    m = matches[1]
    mi = svc.MatchInput("E0", m.home_id, m.away_id, date(2026, 12, 26))
    if sharp is None:
        p = _cross(config, bet)
        sharp = {"over": 1 / p / 1.04, "under": 1 / (1 - p) / 1.04}
    found = extra.quotes(_fixture({bet: {"over": odds}}), _fixture(main | {bet: sharp}), models, mi,
                         _doc() if doc is None else doc or None, config)
    return found[0] if found else None


def _cross(config, bet=BET) -> float:
    ref = _fixture(MAIN)
    p = extra._fair(ref, "match_odds_1x2", None, ("home", "draw", "away"), config)
    g = extra._fair(ref, "total_goals", 2.5, ("over", "under"), config)
    m = derived.market_matrix(p["home"], p["draw"], p["away"], g["over"])[0]
    return float(derived.probability(m, bet[0], "over", bet[1]))


def test_value_needs_every_filter(loaded):  # noqa: F811
    config = loaded[1]
    p = _cross(config)
    good = _quote_for(loaded, 1.10 / p)
    assert good.discard is None and good.ev == pytest.approx(0.10, abs=0.001)
    assert good.p_sharp == pytest.approx(p, abs=1e-4) and good.p_cross == pytest.approx(p, abs=1e-6)
    assert good.ev_shrunk == pytest.approx(good.ev * config.value.default_shrink_slope)
    for odds, why in ((1.05 / p, "umbral"), (1.30 / p, "sospechoso"), (Price(1.10 / p, None), "sin hora")):
        assert why in _quote_for(loaded, odds).discard
    # Pinnacle dice que hay valor, pero su propio 1X2 y más/menos lo desmienten.
    odd = _quote_for(loaded, 0.99 / p, sharp={"over": 1 / (p * 1.10) / 1.04, "under": 1 / (1 - p * 1.10) / 1.04})
    assert odd.ev > 0.06 and "cruzado no confirma" in odd.discard
    assert "Pinnacle no publica" in _quote_for(loaded, 1.10 / p, sharp={}).discard
    assert "Pinnacle no publica" in _quote_for(loaded, 1.10 / p, sharp={"over": 2.0}).discard
    assert "falta medir" in _quote_for(loaded, 1.10 / p, doc={}).discard
    bad = _quote_for(loaded, 1.10 / p, doc=_doc(apta=False, motivo="falla mucho"))
    assert "falla mucho" in bad.discard
    without = {"casos": {k: v for k, v in _doc()["casos"].items() if not k.startswith("home_goals|over|1.5")}}
    assert "sin comprobar" in _quote_for(loaded, 1.10 / p, doc=without).discard


def test_nothing_without_the_main_reference(loaded):  # noqa: F811
    assert _quote_for(loaded, 2.5, main={}) is None
    no_goals = {("match_odds_1x2", None): MAIN["match_odds_1x2", None]}
    q = _quote_for(loaded, 1.10 / _cross(loaded[1]), main=no_goals)
    assert q.p_cross is None and "cruzado no confirma" in q.discard


def test_correction_applies_to_both_sides():
    doc = _doc(a=0.2, b=1.1)
    case, opposite = measured.find_case(doc, "home_goals", "under", 1.5)
    assert opposite and case is doc["casos"]["home_goals|over|1.5"]
    assert measured.find_case(doc, "double_chance", "draw_away", None)[1] is False
    assert measured.find_case(doc, "goals_lines", "over", 6.5) == (None, True)


def test_corrected_sides_add_up(loaded):  # noqa: F811
    _, config, models, matches = loaded
    mi = svc.MatchInput("E0", matches[1].home_id, matches[1].away_id, date(2026, 12, 26))
    both = {BET: {"over": 1.9, "under": 1.9}}
    found = {q.selection: q for q in extra.quotes(_fixture(both), _fixture(MAIN | both), models, mi,
                                                  _doc(a=0.2, b=1.1), config)}
    assert found["over"].p_cross == pytest.approx(float(measured.corrected(_cross(config), 0.2, 1.1)))
    assert found["over"].p_cross + found["under"].p_cross == pytest.approx(1)


def test_corners_and_cards_never_signal(loaded):  # noqa: F811
    _, config, models, matches = loaded
    mi = svc.MatchInput("E0", matches[1].home_id, matches[1].away_id, date(2026, 12, 26))
    lines = {("total_corners", 9.5): {"over": 2.5, "under": 2.5}, ("total_cards", 3.5): {"over": 2.5, "under": 2.5}}
    sharp = {k: {"over": 1.9, "under": 1.9} for k in lines}
    found = extra.quotes(_fixture(lines), _fixture(MAIN | sharp), models, mi, _doc(), config)
    assert len(found) == 4 and all(q.ev > 0.2 and "orientativo" in q.discard for q in found)


def _quote(market, ev, line=None, discard=None):
    return extra.ExtraQuote(market, "yes" if line is None else "over", line, 2.0, CHANGED, {}, .5, .5, .5, .5, ev,
                            ev / 2, discard)


def test_one_signal_per_match():
    a, b = _quote("both_teams_score", 0.08), _quote("goals_lines", 0.10, 3.5)
    assert extra.keep_one([a, b], set(), False) is b and a.discard == extra.DUPLICATE and b.discard is None
    # La ya guardada se mantiene aunque otra sea ahora mejor: es la que está en papel.
    a, b = _quote("both_teams_score", 0.08), _quote("goals_lines", 0.10, 3.5)
    assert extra.keep_one([a, b], {("both_teams_score", "yes", None)}, False) is a and b.discard
    for live, main in (({("match_odds_1x2", "home", None)}, False), (set(), True)):
        c = _quote("both_teams_score", 0.08)
        assert extra.keep_one([c], live, main) is None and c.discard == extra.DUPLICATE


# ------------------------------------------------------------------ el escáner entero
def _row(number, kind, names, handicap=0, **over) -> dict:
    return {"marketId": number, "marketName": kind, "playerProp": False, "sportId": 10, "handicap": handicap,
            "period": "fulltime", "marketType": kind,
            "outcomes": [{"outcomeId": number * 10 + i, "outcomeName": n} for i, n in enumerate(names)]} | over


CATALOG = MARKETS + [
    _row(300, "teamtotals-team1", ("Over", "Under"), 1.5), _row(301, "bothteamsscore", ("Yes", "No")),
    _row(302, "spreads", ("1", "2"), -0.25), _row(303, "spreads", ("1", "2"), -1.5),
    _row(304, "doublechance", ("1X", "12", "2X")), _row(305, "totals", ("Over", "Under"), 3.5),
    _row(306, "totals", ("Over", "Under"), 3.5), _row(307, "drawnobet", ("1", "2"), playerProp=True),
    _row(308, "drawnobet", ("1", "2"), period="p1")]


def _with_extra(prices: dict, extras: dict[str, tuple]) -> dict:
    from .test_scan import _book

    book = _book(prices)
    for number, odds in extras.items():
        book["markets"][number] = {"marketActive": True, "outcomes": {
            str(int(number) * 10 + i): {"players": {"0": {"active": True, "price": o, "changedAt": CHANGED}}}
            for i, o in enumerate(odds)}}
    return book


@pytest.fixture
def scan(loaded, market_only, monkeypatch):  # noqa: F811
    conn, config, models, _ = loaded
    monkeypatch.setattr(measured, "load", lambda _c: _doc())
    p = _cross(config)

    def go(house_main, factor=1.10, now=NOW):
        server = Provider(_with_extra(house_main, {"300": (factor / p, 1.5)}), markets=CATALOG)
        server.odds["pinnacle"][0]["bookmakerOdds"]["pinnacle"] = _with_extra(
            SHARP, {"300": (1 / p / 1.04, 1 / (1 - p) / 1.04)})
        clock = FixedClock(now)
        api = OddsPapi(conn, config.sources.oddspapi, KEY, server, config.paths.data_dir, timeout=1, clock=clock)
        api.limiter.min_interval = 0
        return runner.run_scan(conn, config, provider=api, fixtures_client=_client(config),
                               models_for=lambda _lg: models, clock=clock)

    go.conn, go.config = conn, config
    return go


FLAT = {"101": (2.0, 3.30, 3.40), "9": (1.80, 1.85)}


def test_catalog_takes_only_clear_markets(loaded):  # noqa: F811
    conn, config = loaded[:2]
    api = OddsPapi(conn, config.sources.oddspapi, KEY, Provider({}, markets=CATALOG), config.paths.data_dir,
                   timeout=1, clock=FixedClock(NOW))
    x = config.scanner.extra_markets
    got = api.extra_markets(x.types, {m.value: k for m, k in x.informative.items()})
    # Fuera: el cuarto de gol, la línea 3,5 repetida, la 2,5 del escáner principal, jugadores y 1.ª parte.
    assert {(m, line) for m, line, _ in got.values()} == {
        ("home_goals", 1.5), ("both_teams_score", None), ("asian_handicap", -1.5), ("double_chance", None)}
    assert got["304"][2] == {"3040": "home_draw", "3041": "home_away", "3042": "draw_away"}


def test_scan_records_one_paper_signal_without_money(scan):
    rep = scan(FLAT)
    assert (rep.status, rep.signals, rep.new_alerts, rep.evaluations) == ("ok", 1, 1, 7)
    bet = scan.conn.execute("SELECT * FROM paper_bets").fetchone()
    assert (bet["market"], bet["selection"], bet["line"], bet["stake_suggested"]) == ("home_goals", "over", 1.5, 0)
    assert bet["held_back"] == paper.TRIAL and bet["fair_odds"] == pytest.approx(1 / bet["p_final"])
    body = scan.conn.execute("SELECT body FROM alerts").fetchone()[0]
    assert "más de 1,5 goles del local" in body and "sin importe" in body and "no está demostrada" in body
    row = scan.conn.execute("SELECT * FROM scan_evaluations WHERE market = 'home_goals' AND selection = 'over'"
                            ).fetchone()
    assert row["discard_reason"] is None and row["p_cross"] == pytest.approx(row["p_sharp"], abs=1e-3)
    again = scan(FLAT, 1.12, NOW + timedelta(hours=1))
    assert (again.signals, again.new_alerts) == (1, 0)
    assert scan.conn.execute("SELECT COUNT(*) FROM paper_bets").fetchone()[0] == 1
    assert scan.conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] == 0
    found = runner.upcoming_evaluations(scan.conn, NOW)
    assert len(found) == 7 and len({r["scan_id"] for r in found}) == 1  # solo la última pasada
    assert runner.upcoming_evaluations(scan.conn, NOW + timedelta(days=3)) == []


def test_main_signal_goes_first(scan):
    rep = scan({"101": (2.35, 3.30, 3.40), "9": (1.80, 1.85)})
    assert rep.signals == 1
    assert scan.conn.execute("SELECT market FROM paper_bets").fetchall()[0][0] == "match_odds_1x2"


def test_quiet_scan_says_there_is_nothing(scan):
    rep = scan(FLAT, 0.95)
    assert rep.signals == 0 and "No hay oportunidades interesantes" in rep.message()


def test_leagues_that_fit_in_the_quota(config):
    rep = runner.ScanReport(1)
    make = lambda lg: type("M", (), {"league": lg})()  # noqa: E731
    order = config.scanner.leagues
    size = config.scanner.max_groups_per_scan * config.sources.oddspapi.tournaments_per_request
    kept = runner._affordable([make(lg) for lg in reversed(order)], config, rep)
    assert {m.league for m in kept} == set(order[:size]) and order[size] in rep.notes[0]
    rep = runner.ScanReport(1)
    assert len(runner._affordable([make(order[-1])] * 3, config, rep)) == 3 and not rep.notes


# ------------------------------------------------------------------ liquidación
@pytest.mark.parametrize("market, selection, line, outcome", [   # Burnley 0-3 Man City
    ("asian_handicap", "home", 2.5, "loss"), ("asian_handicap", "away", 2.5, "win"),
    ("asian_handicap", "home", 3.0, "void"), ("both_teams_score", "no", None, "win"),
    ("away_goals", "over", 3.0, "void"), ("goals_lines", "under", 3.5, "win"),
    ("double_chance", "home_draw", None, "loss"), ("draw_no_bet", "away", None, "win")])
def test_paper_settles_with_the_result(env, market, selection, line, outcome):  # noqa: F811
    from .test_validation import _paper

    conn, config, _, match, _ = env
    _paper(conn, match.home_id, match.away_id, match_date="2023-08-11", market=market, selection=selection,
           line=line)
    paper.settle_paper(conn, config, datetime(2023, 8, 14, tzinfo=UTC))
    row = conn.execute("SELECT * FROM paper_bets").fetchone()
    assert row["outcome"] == outcome and (row["note"] is not None) == (outcome == "void")
    frame = paper.paper_frame(conn, config)       # sin cierre guardado, el CLV queda vacío
    assert frame["clv_sharp"].isna().all()
    paper.paper_performance(frame, config)


# ------------------------------------------------------------------ validación histórica
def _season_rows(n, seed=0):
    rng = np.random.default_rng(seed)
    seasons = np.repeat(["2022-2023", "2023-2024", "2024-2025"], n)
    lh, la = rng.uniform(0.7, 2.3, 3 * n), rng.uniform(0.6, 1.9, 3 * n)
    return pd.DataFrame({"league": "E0", "season": seasons, "hg": rng.poisson(lh).astype(float),
                         "ag": rng.poisson(la).astype(float)}, index=np.arange(3 * n)), lh, la


def test_exam_passes_good_maths_and_fails_noise(config):
    rows, lh, la = _season_rows(3000)
    truth = derived.poisson_matrix(lh, la)
    past = rows.assign(season="2021-2022")
    played = pd.concat([past, rows])
    good = measured.measure(rows, truth, truth, played, config)
    assert good["asian_handicap|home|-0.5"]["apta"] and good["home_goals|over|1.5"]["apta"]
    assert good["home_goals|over|1.5"]["n"] == 3000            # solo la temporada de examen
    noise = truth[np.random.default_rng(1).permutation(len(truth))]
    bad = measured.measure(rows, noise, truth, played, config)
    assert not any(c["apta"] for c in bad.values())
    few = measured.measure(rows.iloc[:200], truth[:200], truth[:200], played, config)
    assert all(not c["apta"] and "pocos" in c["motivo"] for c in few.values())


def test_exam_is_not_used_to_fit(config):
    """Si en las temporadas de examen el cálculo deja de acertar, tiene que suspender."""
    rows, lh, la = _season_rows(3000)
    truth = derived.poisson_matrix(lh, la)
    changed = rows.copy()
    exam = changed["season"] == "2024-2025"
    changed.loc[exam, ["hg", "ag"]] = changed.loc[exam, ["ag", "hg"]].to_numpy()
    played = pd.concat([rows.assign(season="2021-2022"), changed])
    assert not measured.measure(changed, truth, truth, played, config)["asian_handicap|home|-0.5"]["apta"]


def test_frequency_uses_only_earlier_seasons():
    rows, *_ = _season_rows(50)
    case = ("both_teams_score", "yes", None)
    base = measured._past_frequency(case, rows, rows)
    changed = rows.copy()
    changed.loc[changed["season"] == "2024-2025", ["hg", "ag"]] = 1.0
    assert np.isnan(base[:50]).all() and np.isfinite(base[50:]).all()
    assert np.allclose(base[50:], measured._past_frequency(case, changed, changed)[50:])


def test_own_rates_ignore_later_results(league, config):  # noqa: F811
    df = league[0] if isinstance(league, tuple) else league
    cfg = config.model_copy(update={"backtest": config.backtest.model_copy(update={"workers": 1})})
    dates = df["match_date"].sort_values().unique()
    start, cut = dates[int(len(dates) * 0.80)], dates[int(len(dates) * 0.9)]
    base = measured.own_rates(df, cfg, pd.Timestamp(start))
    changed = df.copy()
    changed.loc[changed["match_date"] >= cut, ["hg", "ag"]] = 9.0
    after = measured.own_rates(changed, cfg, pd.Timestamp(start))
    early = df.loc[df["match_date"] <= cut, "match_id"]
    early = [i for i in early if i in base.index]
    assert len(early) > 5
    pd.testing.assert_frame_equal(base.loc[early], after.loc[early])


def test_handicap_simulation_decides_without_close_or_result(config):
    t = pd.DataFrame([{"Date": "12/08/2023", "FTHG": 2, "FTAG": 1, "AHh": line, "AHCh": line, "PAHH": 1.95,
                       "PAHA": 1.95, "PCAHH": 1.80, "PCAHA": 2.10, "B365AHH": 2.16, "B365AHA": 1.80,
                       "MaxAHH": 2.16, "MaxAHA": 1.85} for line in (-0.5, -1.0, -0.75, -1.5)])
    bets = measured.handicap_bets(t, "bet365", config)
    assert list(bets["match_id"]) == [0, 3]       # la −1 se devuelve y la de cuarto no se admite
    assert list(bets["y"]) == [1, 0] and (bets["odds"] == 2.16).all()
    assert bets["p"].iloc[0] == 0.5 and bets["ev"].iloc[0] == pytest.approx(0.04)
    assert bets["clv"].iloc[0] == pytest.approx(2.16 * (1 / 1.8) / (1 / 1.8 + 1 / 2.1) - 1)
    other = measured.handicap_bets(t.assign(FTHG=0, PCAHH=3.0, PCAHA=1.4), "bet365", config)
    assert list(other["odds"]) == [2.16] * len(other) and set(other["match_id"]) >= {0, 3}


def test_config_rejects_unknown_markets_and_unexamined_seasons(raw_config):
    raw_config["scanner"]["extra_markets"]["types"]["aces"] = "aces"
    with pytest.raises(ValidationError, match="extra_markets.types"):
        AppConfig.model_validate(raw_config)
    del raw_config["scanner"]["extra_markets"]["types"]["aces"]
    raw_config["scanner"]["extra_markets"]["exam_from"] = raw_config["validation"]["test_from"]
    with pytest.raises(ValidationError, match="exam_from"):
        AppConfig.model_validate(raw_config)


# ------------------------------------------------------------------ análisis del partido y página
def test_match_report_only_looks_back(env):  # noqa: F811
    conn, config, _, match, ids = env
    before = analysis.match_report(conn, config, match.home_id, match.away_id, date(2023, 8, 11))
    assert before.form["partidos"].tolist() == [0, 0, 0, 0] and before.head_to_head.empty
    after = analysis.match_report(conn, config, match.home_id, match.away_id, date(2023, 8, 12))
    assert after.head_to_head[["hg", "ag"]].values.tolist() == [[0, 3]]
    burnley, city = after.form.iloc[0], after.form.iloc[2]
    assert (burnley["perdidos"], burnley["goles_contra"], city["ganados"], city["goles_favor"]) == (1, 3, 1, 3)
    assert after.rest == {"Burnley": 1, "Man City": 1} and "lesiones y sanciones" in after.missing
    assert after.referee is None


@pytest.mark.parametrize("factor, expected", [(1.10, "1"), (0.95, "0")])
def test_opportunities_page(scan, ingest_raw_config, tmp_path, monkeypatch, factor, expected):
    import yaml
    from streamlit.testing.v1 import AppTest

    scan(FLAT, factor)
    # La página usa la hora real: se fija para que la prueba no caduque.
    monkeypatch.setattr("footvalue.ingest.clock.utc_now", lambda: NOW)
    monkeypatch.setattr("footvalue.ui.opportunities.utc_now", lambda: NOW, raising=False)
    monkeypatch.setattr("footvalue.ingest.http.RequestsClient", lambda _ua: _client(scan.config))
    monkeypatch.setattr(factory, "get_secret", lambda *_a, **_k: None)
    file = tmp_path / "config.yaml"
    file.write_text(yaml.safe_dump(ingest_raw_config, allow_unicode=True), encoding="utf-8")
    monkeypatch.setenv("FOOTVALUE_CONFIG", str(file))
    app = AppTest.from_file(str(ROOT / "footvalue" / "ui" / "app.py"), default_timeout=60).run()
    app.sidebar.radio[0].set_value("Oportunidades").run()
    assert not app.exception
    assert [m.value for m in app.metric][:2] == [expected, "1"]
    if expected == "1":
        first = app.dataframe[0].value.iloc[0]
        assert first["Apuesta"] == "más de 1,5 goles del local" and "sin demostrar" in first["Fiabilidad"]
    else:
        assert "No hay oportunidades" in app.info[0].value
    assert any("lesiones" in w.value for w in app.warning)
    for name in ("Escáner", "Señales en papel"):
        app.sidebar.radio[0].set_value(name).run()
        assert not app.exception


def test_measurement_file_is_written_whole(env, monkeypatch):  # noqa: F811
    conn, config = env[:2]
    assert measured.load(config) is None
    monkeypatch.setattr(measured, "build", lambda *_a: {"partidos": 3, "casos": {}})
    measured.run(conn, config, NOW)
    assert json.loads(measured.path(config).read_text(encoding="utf-8"))["partidos"] == 3
    assert measured.load(config)["model_version"] == config.model.version
