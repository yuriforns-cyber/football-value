"""Fase 5: liquidación automática, CLV, métricas con IC, vetos, drift, tarea diaria e
informe. Decisiones de PRUEBA sobre partidos REALES (fixture E0 2023-24 de
football-data: resultados y cuotas de cierre reales)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import numpy as np
import pandas as pd
import pytest

from footvalue.calibration.devig import devig
from footvalue.evaluation import metrics as mt
from footvalue.evaluation.clv import clv_table, record_book_closing, recent_clv
from footvalue.evaluation.drift import drift_table
from footvalue.evaluation.report import build_report
from footvalue.evaluation.settle import settle_pending
from footvalue.models.dataset import load_dataset
from footvalue.models.production import fit_league
from footvalue.ops.daily import run_steps
from footvalue.ui import service as svc

from .conftest import _client_for_tests
from .synthetic import synthetic_league

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


@pytest.fixture
def env(ingest_config, make_pipeline):
    pipe = make_pipeline(ingest_config, _client_for_tests())
    pipe.run(sources_=["football_data"], leagues=["E0"], seasons=["2023-2024"])
    conn = pipe.conn
    ids = dict(conn.execute("SELECT canonical_name, team_id FROM teams").fetchall())
    models = fit_league(load_dataset(conn, ["E0"]), "E0", pd.Timestamp("2024-06-01"), ingest_config)
    # Burnley 0-3 Man City (11/08/2023), partido real con roja local (HR=1)
    match = svc.MatchInput("E0", ids["Burnley"], ids["Man City"], date(2023, 8, 11))
    return conn, ingest_config, models, match


def _decide(env, market, sel, line, house, ref, action="accepted", template=None, stake=None):
    conn, config, models, match = env
    odds = [svc.OddsInput(market, line, {sel: house}, ref)]
    cv = next(c for c in svc.build_candidates(models, match, odds, config, conn, NOW, "winamax")
              if c.selection == sel)
    res = svc.record_decision(conn, config, models, match, cv, action=action, now=NOW,
                              bookmaker="winamax", reject_template=template, stake_real=stake)
    return res.decision_id, cv


REF_1X2 = {"home": 8.0, "draw": 4.8, "away": 1.40}
REF_OU = {"over": 1.60, "under": 2.40}


def test_auto_settlement_on_real_results(env):
    conn, config, *_ = env
    away, _ = _decide(env, "match_odds_1x2", "away", None, 1.55, REF_1X2, stake=20)
    home, _ = _decide(env, "match_odds_1x2", "home", None, 9.0, REF_1X2, stake=10)
    over, _ = _decide(env, "total_goals", "over", 2.5, 1.75, REF_OU, stake=15)
    rep = settle_pending(conn, config, NOW)
    assert rep.settled == 3
    out = dict(conn.execute("SELECT decision_id, outcome FROM results").fetchall())
    assert out[away] == "win" and out[home] == "loss" and out[over] == "win"  # 0-3, 3 goles
    assert {r[0] for r in conn.execute("SELECT settlement_source FROM results")} == {"auto"}
    assert settle_pending(conn, config, NOW).settled == 0       # idempotente


def test_uk_cards_near_line_left_for_manual(env):
    """Liga británica con roja y línea a <= 1 del total: no se liquida sola (ADR 0008)."""
    from footvalue.evaluation.settle import outcome_for

    conn, config, *_ = env
    row = conn.execute("SELECT s.home_goals_ft AS hg, s.away_goals_ft AS ag, s.home_yellow AS hy, "
                       "s.away_yellow AS ay, s.home_red AS hr, s.away_red AS ar FROM match_stats s "
                       "JOIN matches m USING (match_id) WHERE m.match_date = '2023-08-11'").fetchone()
    base = dict(row) | {"market": "total_cards", "selection": "over", "league": "E0",
                        "hc": None, "ac": None}
    total = row["hy"] + row["ay"] + 2 * (row["hr"] + row["ar"])     # regla Winamax
    assert row["hr"] + row["ar"] >= 1
    near, why = outcome_for(pd.Series(base | {"line": total - 0.5}), config)
    assert near is None and "a mano" in why
    far, _ = outcome_for(pd.Series(base | {"line": total + 2.5}), config)
    assert far == "loss"
    es, _ = outcome_for(pd.Series(base | {"line": total - 0.5, "league": "SP1"}), config)
    assert es == "win"                                               # fuera de UK sí se liquida


def test_clv_against_real_pinnacle_close(env):
    conn, config, *_ = env
    did, _ = _decide(env, "match_odds_1x2", "away", None, 1.55, REF_1X2, stake=20)
    close = dict(conn.execute(
        "SELECT selection, odds FROM odds_snapshots o JOIN matches m USING (match_id) "
        "WHERE m.match_date='2023-08-11' AND bookmaker='pinnacle' AND snapshot_kind='closing' "
        "AND market='match_odds_1x2'").fetchall())
    p_close = devig([close["home"], close["draw"], close["away"]], "shin")[2]
    t = clv_table(conn, config).set_index("decision_id")
    assert t.loc[did, "sharp_source"] == "pinnacle"              # BFE no existía en 2023-24
    assert t.loc[did, "clv_sharp"] == pytest.approx(1.55 * p_close - 1)
    avg = conn.execute("SELECT odds FROM odds_snapshots o JOIN matches m USING (match_id) WHERE "
                       "m.match_date='2023-08-11' AND bookmaker='market_avg' AND snapshot_kind='closing' "
                       "AND market='match_odds_1x2' AND selection='away'").fetchone()[0]
    assert t.loc[did, "clv_close"] == pytest.approx(1.55 / avg - 1)
    assert np.isnan(t.loc[did, "clv_book"])
    record_book_closing(conn, did, 1.50, NOW)
    assert clv_table(conn, config).set_index("decision_id").loc[did, "clv_book"] == pytest.approx(1.55 / 1.50 - 1)
    assert recent_clv(conn, config) == [pytest.approx(1.55 * p_close - 1)]


def test_vetoes_report_and_metrics(env):
    conn, config, *_ = env
    _decide(env, "match_odds_1x2", "away", None, 1.55, REF_1X2, stake=20)
    _decide(env, "total_goals", "over", 2.5, 2.10, REF_OU, action="rejected",
            template="La cuota ya se ha movido")                       # con señal (EV alto)
    settle_pending(conn, config, NOW)
    perf = mt.performance(conn, config)
    vet = perf["vetos"].set_index("grupo")
    assert vet.loc["solo las VETADAS (hipotético)", "liquidadas"] == 1      # el rechazo con señal se liquida
    assert vet.loc["SIN vetos (todas las señales del sistema)", "apuestas"] == 2
    assert perf["global"].iloc[0]["concluyente (≥ mín.)"] == "NO"           # < 500 apuestas
    assert perf["vetos_por_motivo"].iloc[0]["grupo"] == "La cuota ya se ha movido"
    st = conn.execute("SELECT COUNT(*) FROM results r JOIN decisions d USING (decision_id) "
                      "WHERE d.action='rejected'").fetchone()[0]
    assert st == 1
    # el bankroll solo cuenta las aceptadas
    from footvalue.valuation.ledger import ledger_state

    assert ledger_state(conn, config, NOW).bankroll == pytest.approx(config.bankroll.initial + 20 * 0.55)


def test_summary_math(config):
    df = pd.DataFrame({"outcome": ["win", "loss", "win", "void"], "odds_offered": [2.0, 2.0, 3.0, 2.0],
                       "stake_actual": [10.0, 10.0, 10.0, 10.0], "commission": 0.0,
                       "clv_sharp": [0.05, -0.02, np.nan, 0.01], "clv_close": np.nan,
                       "settled_at": ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"]})
    s = mt.summarize(df, "x", "stake_actual", config)
    assert s.pnl == pytest.approx(10 - 10 + 20) and s.staked == pytest.approx(30)  # nula fuera
    assert s.yield_ == pytest.approx(20 / 30) and s.hit_rate == pytest.approx(2 / 3)
    lo, hi = s.hit_ci
    assert lo < 2 / 3 < hi and s.yield_ci[0] <= s.yield_ <= s.yield_ci[1]
    assert s.clv_sharp == pytest.approx((0.05 - 0.02 + 0.01) / 3) and not s.conclusive
    assert mt.max_drawdown(np.array([10.0, -30.0, 5.0, -10.0]), 100) == (pytest.approx(35.0),
                                                                        pytest.approx(35 / 110))
    lo, hi = mt.wilson(50, 100, 1.96)
    assert lo == pytest.approx(0.4038, abs=1e-3) and hi == pytest.approx(0.5962, abs=1e-3)


def test_clv_stop_fed_by_real_clv(env):
    conn, config, models, match = env
    _decide(env, "match_odds_1x2", "home", None, 9.0, REF_1X2, stake=10)   # CLV negativo vs cierre
    r = config.risk.model_copy(update={"clv_window": 1, "clv_stop_threshold": 0.0})
    cfg = config.model_copy(update={"risk": r})
    clv = recent_clv(conn, cfg)
    cands = svc.build_candidates(models, match, [svc.OddsInput("match_odds_1x2", None,
                                                               {"away": 1.55}, REF_1X2)], cfg, conn, NOW,
                                 "winamax")
    blocked = any(b.kind == "stop_clv" for b in cands[0].assessment.blocks)
    assert blocked == (clv[0] <= 0)


def test_drift_flags_injected_shift(config):
    df, _ = synthetic_league(n_seasons=4)
    shifted = df.copy()
    cur = shifted["season"] == "2022-2023"
    shifted.loc[cur, "hc"] = shifted.loc[cur, "hc"] + 4                     # +4 córners por partido
    t = drift_table(shifted, config, "2022-2023").set_index("métrica")
    assert t.loc["córners", "drift"] == "SÍ" and t.loc["córners", "z"] > 0


def test_daily_retries_and_continues():
    calls = {"a": 0}

    def flaky():
        calls["a"] += 1
        return 0 if calls["a"] >= 2 else 1

    res = run_steps([("a", flaky), ("b", lambda: 1), ("c", lambda: 0)], retries=2, wait=0,
                    sleep=lambda _s: None)
    assert res == {"a": "ok", "b": "FALLO", "c": "ok"} and calls["a"] == 2


def test_report_with_and_without_data(env, tmp_path):
    conn, config, *_ = env
    empty = build_report(conn, config, tmp_path, "r1", NOW).read_text()
    assert "Sin datos" in empty
    _decide(env, "match_odds_1x2", "away", None, 1.55, REF_1X2, stake=20)
    text = build_report(conn, config, tmp_path, "r2", NOW).read_text()
    assert "Con y sin tus vetos" in text and "NO CONCLUYENTE" in text
    assert (tmp_path / "r2" / "vetos.csv").exists()


def test_daily_health_is_not_retried():
    calls = {"health": 0}

    def health():
        calls["health"] += 1
        return 1

    waits = []
    res = run_steps([("health", health)], retries=2, wait=300, sleep=waits.append,
                    no_retry=frozenset({"health"}))
    assert res == {"health": "FALLO"} and calls["health"] == 1 and waits == []
