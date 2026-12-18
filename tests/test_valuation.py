"""Fase 3 (aceptación): EV, encogimiento, Kelly fraccional con topes, exposición,
bloqueos de riesgo, motor de valor y trazabilidad."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from footvalue.valuation import calibration as cal
from footvalue.valuation.engine import Candidate, assess
from footvalue.valuation.ev import Shrinkage, effective_odds, expected_value, fair_odds
from footvalue.valuation.ledger import bet_pnl, ledger_state
from footvalue.valuation.risk import (
    account_state,
    evaluate_blocks,
    kill_active,
    set_account,
    set_kill,
)
from footvalue.valuation.stake import StakeLimits, kelly_fraction, propose_stake, round_down

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


# --------------------------------------------------------------- EV
def test_expected_value_basic():
    assert expected_value(0.5, 2.2) == pytest.approx(0.10)
    assert expected_value(0.5, 2.0) == pytest.approx(0.0)
    assert expected_value(0.4, 2.0) == pytest.approx(-0.2)
    assert fair_odds(0.4) == pytest.approx(2.5)


def test_expected_value_with_exchange_commission():
    # 5 % de comisión sobre la ganancia: cuota efectiva 1 + 1,2·0,95 = 2,14
    assert effective_odds(2.2, 0.05) == pytest.approx(2.14)
    assert expected_value(0.5, 2.2, 0.05) == pytest.approx(0.07)


@pytest.mark.parametrize("p,odds,comm", [(0.0, 2.0, 0), (1.0, 2.0, 0), (0.5, 1.0, 0), (0.5, 2.0, 1.0)])
def test_expected_value_rejects_invalid(p, odds, comm):
    with pytest.raises(ValueError):
        expected_value(p, odds, comm)


def test_shrinkage():
    s = Shrinkage(0.002, 0.56, "test")
    assert s.apply(0.05) == pytest.approx(0.002 + 0.56 * 0.05)
    assert s.apply(-0.03) == -0.03                         # EV negativo: sin cambio
    assert Shrinkage(0.05, 1.0, "x").apply(0.01) == 0.01   # nunca encoge hacia arriba


# --------------------------------------------------------------- Kelly y topes
def _limits(bankroll=5000.0, **remaining):
    return StakeLimits(bankroll=bankroll, kelly_fraction=0.25, max_stake_pct=0.02,
                       min_stake=1.0, rounding=0.5, remaining=remaining)


def test_kelly_fraction():
    assert kelly_fraction(0.5, 2.2) == pytest.approx(0.1 / 1.2)
    assert kelly_fraction(0.45, 2.0) == 0.0                # sin ventaja
    assert kelly_fraction(0.5, 2.2, 0.05) < kelly_fraction(0.5, 2.2)


def test_stake_uncapped_is_fractional_kelly_rounded_down():
    r = propose_stake(0.5, 2.1, _limits())
    expected = 5000 * 0.25 * (0.5 * 2.1 - 1) / 1.1          # 56,82 €
    assert r.kelly_stake == pytest.approx(expected)
    assert r.stake == 56.5 and r.binding is None


def test_stake_capped_by_max_stake_pct():
    r = propose_stake(0.6, 2.2, _limits())                  # Kelly 0,25 = 227 € > 100 € (2 %)
    assert r.stake == 100.0 and r.binding == "max_stake_pct"


@pytest.mark.parametrize("cap", ["exposición_diaria", "partido", "equipo_local", "liga",
                                 "mercado", "límite_cuenta"])
def test_stake_capped_by_each_limit(cap):
    r = propose_stake(0.6, 2.2, _limits(**{cap: 33.3}))
    assert r.stake == 33.0 and r.binding == cap             # redondeo nunca supera el tope


def test_most_restrictive_cap_wins():
    r = propose_stake(0.6, 2.2, _limits(exposición_diaria=80.0, partido=40.0, liga=60.0))
    assert r.stake == 40.0 and r.binding == "partido"


def test_exhausted_cap_means_no_bet():
    r = propose_stake(0.6, 2.2, _limits(exposición_diaria=-5.0))
    assert r.stake == 0.0 and "mínimo" in r.reason


def test_below_min_stake_means_no_bet():
    r = propose_stake(0.501, 2.0, _limits(bankroll=1000.0))   # Kelly ~0,5 € < 1 €
    assert r.stake == 0.0 and r.kelly_stake > 0


def test_stake_scales_with_bankroll_until_capped():
    small = propose_stake(0.5, 2.1, _limits(bankroll=2000.0))
    large = propose_stake(0.5, 2.1, _limits(bankroll=4000.0))
    assert large.kelly_stake == pytest.approx(2 * small.kelly_stake)
    assert propose_stake(0.5, 2.1, _limits(bankroll=0.0)).stake == 0.0


def test_no_edge_no_stake():
    assert propose_stake(0.45, 2.0, _limits()).stake == 0.0


def test_round_down():
    assert round_down(33.29, 0.5) == 33.0 and round_down(33.5, 0.5) == 33.5
    with pytest.raises(ValueError):
        round_down(10, 0)


# --------------------------------------------------------------- libro (base de datos)
@pytest.fixture
def book(db):
    n = "2026-01-01T00:00:00+00:00"
    db.execute("INSERT INTO competitions (code, name, country, tier) VALUES ('E0','PL','Inglaterra',1)")
    db.execute("INSERT INTO competitions (code, name, country, tier) VALUES ('SP1','LL','España',1)")
    for name in ("A", "B", "C", "D"):
        db.execute("INSERT INTO teams (canonical_name, created_at) VALUES (?, ?)", (name, n))
    db.execute("INSERT INTO matches (match_id, competition_id, season, match_date, home_team_id, "
               "away_team_id, source, fetched_at) VALUES (1,1,'2026-2027','2026-12-20',1,2,'manual',?)", (n,))
    db.execute("INSERT INTO matches (match_id, competition_id, season, match_date, home_team_id, "
               "away_team_id, source, fetched_at) VALUES (2,2,'2026-2027','2026-12-20',3,4,'manual',?)", (n,))
    counter = {"i": 0}

    def add_bet(stake, odds=2.0, outcome=None, decided=NOW, settled=None, match_id=1,
                market="match_odds_1x2", action="accepted"):
        counter["i"] += 1
        i = counter["i"]
        sel, line = ("home", None) if market == "match_odds_1x2" else ("over", 2.5)
        db.execute("INSERT INTO model_outputs (output_id, match_id, market, selection, line, p_model, "
                   "p_final, blend_weight, fair_odds, model_version, config_version, created_at) "
                   "VALUES (?,?,?,?,?,0.5,0.5,0,2.0,'0','x',?)", (i, match_id, market, sel, line, n))
        db.execute("INSERT INTO odds_snapshots (snapshot_id, match_id, bookmaker, market, selection, "
                   "line, odds, captured_at, snapshot_kind, source, fetched_at) VALUES "
                   "(?,?,'winamax',?,?,?,?,?,'manual','ui',?)",
                   (i, match_id, market, sel, line, odds, decided.isoformat(), n))
        db.execute("INSERT INTO decisions (decision_id, output_id, snapshot_id, bookmaker, odds_offered, "
                   "ev, ev_shrunk, stake_suggested, stake_real, action, reject_reason, decided_at, "
                   "model_version, config_version) VALUES (?,?,?,'winamax',?,0.05,0.03,?,?,?,?,?,'0','x')",
                   (i, i, i, odds, stake, stake, action, None if action == "accepted" else "motivo",
                    decided.isoformat()))
        if outcome:
            db.execute("INSERT INTO results (decision_id, outcome, settled_at) VALUES (?,?,?)",
                       (i, outcome, (settled or decided + timedelta(hours=3)).isoformat()))
    return db, add_bet


def test_bet_pnl():
    assert bet_pnl(10, 2.5, "win") == 15 and bet_pnl(10, 2.5, "loss") == -10
    assert bet_pnl(10, 2.5, "void") == 0 and bet_pnl(10, 2.5, "half_win") == 7.5
    assert bet_pnl(10, 2.5, "half_loss") == -5 and bet_pnl(10, 2.5, None) == 0
    assert bet_pnl(10, 2.5, float("nan")) == 0  # pendiente (así llega desde pandas)


def test_ledger_bankroll_exposure_and_windows(book, config):
    db, add = book
    add(50, 2.0, "win", decided=NOW - timedelta(days=10))       # +50 hace 10 días
    add(40, 2.0, "loss", decided=NOW - timedelta(hours=6))      # −40 hoy
    add(30, 2.0, None, decided=NOW - timedelta(hours=1))        # abierta, partido 1
    add(20, 2.0, None, decided=NOW - timedelta(hours=1), match_id=2, market="total_goals")
    add(99, 2.0, None, action="rejected")                       # los rechazos no cuentan
    st = ledger_state(db, config, NOW)
    assert st.bankroll == pytest.approx(5000 + 50 - 40)
    assert st.peak_bankroll == pytest.approx(5050)
    assert st.pnl_today == pytest.approx(-40)
    assert st.staked_today == pytest.approx(40 + 30 + 20)
    assert st.open_by["match"] == {1: 30, 2: 20}
    assert st.open_by["league"] == {"E0": 30, "SP1": 20}
    assert st.open_by["team"] == {1: 30, 2: 30, 3: 20, 4: 20}
    assert st.recent_outcomes[0] == "loss"


# --------------------------------------------------------------- riesgo
def _blocks(db, config, now=NOW, **kw):
    st = ledger_state(db, config, now)
    return {b.kind for b in evaluate_blocks(db, config, st, now, account_state(db, "winamax", now), **kw)}


def test_kill_switch(book, config):
    db, _ = book
    assert not kill_active(db)[0]
    set_kill(db, True, "revisión del modelo", NOW)
    assert "kill_switch" in _blocks(db, config)
    set_kill(db, False, "revisado", NOW)
    assert "kill_switch" not in _blocks(db, config)
    with pytest.raises(ValueError):
        set_kill(db, True, "  ", NOW)
    with pytest.raises(Exception, match="solo inserción"):
        db.execute("DELETE FROM risk_events")


def test_daily_and_weekly_stop_loss(book, config):
    db, add = book
    add(260, 2.0, "loss", decided=NOW - timedelta(hours=5))   # −260 > 5 % de 5.000
    kinds = _blocks(db, config)
    assert "stop_daily" in kinds and "stop_weekly" not in kinds
    tomorrow = NOW + timedelta(days=1)
    add(300, 2.0, "loss", decided=tomorrow - timedelta(hours=4), settled=tomorrow - timedelta(hours=1))
    kinds = _blocks(db, config, now=tomorrow)
    assert "stop_weekly" in kinds                                # −560 > 10 % semanal
    events = [r[0] for r in db.execute("SELECT kind FROM risk_events")]
    assert events.count("stop_daily") == 2                       # una vez por día, no por consulta


def test_drawdown_stop(book, config):
    db, add = book
    add(2000, 2.0, "win", decided=NOW - timedelta(days=30))     # pico 7.000
    add(1300, 2.0, "loss", decided=NOW - timedelta(days=20))     # 5.700: −18,6 % < 20 %
    assert "stop_drawdown" not in _blocks(db, config)
    add(100, 2.0, "loss", decided=NOW - timedelta(days=19))     # 5.600 <= 7.000·0,8 = 5.600
    assert "stop_drawdown" in _blocks(db, config)


def test_losing_streak_cooldown_expires(book, config):
    db, add = book
    for i in range(config.risk.losing_streak):
        add(5, 2.0, "loss", decided=NOW - timedelta(days=2, hours=i), settled=NOW - timedelta(hours=2 + i))
    assert "cooldown" in _blocks(db, config)
    later = NOW + timedelta(hours=config.risk.cooldown_hours)
    assert "cooldown" not in _blocks(db, config, now=later)


def test_clv_stop_only_with_full_window(book, config):
    db, _ = book
    n = config.risk.clv_window
    assert "stop_clv" not in _blocks(db, config, recent_clv=[-0.01] * (n - 1))
    assert "stop_clv" in _blocks(db, config, recent_clv=[-0.01] * n)
    assert "stop_clv" not in _blocks(db, config, recent_clv=[0.02] * n)


def test_account_history(book):
    db, _ = book
    assert account_state(db, "winamax", NOW).status == "normal"
    set_account(db, "winamax", "limited", 15.0, NOW - timedelta(days=1), "límite tras ganar", NOW)
    set_account(db, "winamax", "closed", None, NOW + timedelta(days=5), None, NOW)
    assert account_state(db, "winamax", NOW).max_stake == 15.0
    assert account_state(db, "winamax", NOW + timedelta(days=6)).status == "closed"
    with pytest.raises(ValueError):
        set_account(db, "winamax", "limited", None, NOW, None, NOW)   # limitada sin tope


# --------------------------------------------------------------- motor
def _cand(**kw):
    base = dict(market="match_odds_1x2", selection="home", odds=2.30, bookmaker="winamax",
                p_final=0.4644, league="E0", home_team_id=1, away_team_id=2, match_key=1)
    base.update(kw)
    return Candidate(**base)


def test_assess_signal_with_stake(book, config):
    db, _ = book
    a = assess(_cand(), config, db, NOW, calibration=None, record=False)
    assert a.ev == pytest.approx(0.4644 * 2.30 - 1)
    assert a.ev_shrunk == pytest.approx(config.value.default_shrink_slope * a.ev)   # sin calibración
    assert a.signal and a.stake.stake > 0 and not a.blocks and not a.filters


def test_assess_filters(book, config):
    db, _ = book
    corners = assess(_cand(market="total_corners", selection="over", line=9.5, odds=2.3, p_final=0.48),
                     config, db, NOW, calibration=None, record=False)
    assert not corners.signal and any("desactivado" in f for f in corners.filters)
    long_shot = assess(_cand(odds=12.0, p_final=0.1), config, db, NOW, calibration=None, record=False)
    assert any("fuera del rango" in f for f in long_shot.filters)
    thin = assess(_cand(odds=2.20), config, db, NOW, calibration=None, record=False)
    assert not thin.signal and thin.stake.stake == 0.0           # EV encogido < umbral


def test_assess_blocked_by_risk(book, config):
    db, _ = book
    set_kill(db, True, "parada manual", NOW)
    a = assess(_cand(), config, db, NOW, calibration=None, record=False)
    assert not a.signal and a.stake.stake == 0.0 and a.blocks


def test_match_exposure_caps_second_bet_same_match(book, config):
    db, add = book
    add(140, 2.0, None, decided=NOW - timedelta(hours=1))        # 140 de 150 € (3 %) en el partido 1
    a = assess(_cand(odds=2.6, p_final=0.5), config, db, NOW, calibration=None, record=False)
    assert a.stake.binding == "partido" and a.stake.stake == 10.0


def test_limited_account_caps_stake(book, config):
    db, _ = book
    set_account(db, "winamax", "limited", 12.0, NOW - timedelta(days=1), None, NOW)
    a = assess(_cand(), config, db, NOW, calibration=None, record=False)
    assert a.stake.stake == 12.0 and a.stake.binding == "límite_cuenta"


def test_dry_run_writes_nothing(book, config):
    db, add = book
    add(400, 2.0, "loss", decided=NOW - timedelta(hours=3))      # activa el stop diario
    before = db.total_changes
    assess(_cand(), config, db, NOW, calibration=None, record=False)
    assert db.total_changes == before


# --------------------------------------------------------------- calibración
def test_fit_shrinkage_recovers_slope():
    rng = np.random.default_rng(1)
    ev_pre = rng.uniform(0.001, 0.15, 5000)
    ev_close = 0.002 + 0.55 * ev_pre + rng.normal(0, 0.01, 5000)
    a, b, se, n = cal.fit_shrinkage(ev_pre, ev_close, 0.2)
    assert b == pytest.approx(0.55, abs=0.02) and a == pytest.approx(0.002, abs=0.002) and n == 5000


def test_threshold_and_shrinkage_selection(config):
    calib = {"markets": {"match_odds_1x2": {
        "intercept": 0.0, "slope": 0.6, "calibrated_threshold": 0.05,
        "buckets": [{"lo": 2.0, "hi": 3.0, "n": 900, "intercept": 0.001, "slope": 0.8, "slope_se": 0.1}]}}}
    assert cal.shrinkage_for(calib, "match_odds_1x2", 2.5, config).slope == 0.8
    assert cal.shrinkage_for(calib, "match_odds_1x2", 4.0, config).slope == 0.6
    assert cal.shrinkage_for(calib, "total_cards", 2.0, config).slope == config.value.default_shrink_slope
    thr, src = cal.threshold_for(calib, "match_odds_1x2", config)
    assert thr == 0.05 and "calibrado" in src                    # calibrado > suelo 3 %
    thr, src = cal.threshold_for(None, "match_odds_1x2", config)
    assert thr == config.market("match_odds_1x2").ev_threshold


# --------------------------------------------------------------- trazabilidad
def test_json_log_has_run_and_versions(tmp_config, tmp_path):
    from footvalue.logging_setup import setup_logging
    from footvalue.settings import config_version

    cfg = tmp_config.model_copy(update={"logging": tmp_config.logging.model_copy(update={
        "file": tmp_path / "t.log", "json_file": tmp_path / "t.jsonl"})})
    run_id = setup_logging(cfg)
    logging.getLogger("prueba").info("hola")
    for h in logging.getLogger().handlers:
        h.flush()
    line = json.loads((tmp_path / "t.jsonl").read_text().strip().splitlines()[-1])
    assert line["msg"] == "hola" and line["run_id"] == run_id
    assert line["config_version"] == config_version(cfg) and line["model_version"] == cfg.model.version


def test_register_run_snapshots_config_once(db, config):
    from footvalue.ops.runs import register_run

    v1 = register_run(db, config, "run-a", "quote")
    v2 = register_run(db, config, "run-b", "quote")
    assert v1 == v2
    assert db.execute("SELECT COUNT(*) FROM config_snapshots").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 2


# --------------------------------------------------------------- invariantes (revisión de cierre)
def test_stake_invariants_random():
    """10.000 casos aleatorios: el stake nunca viola un tope ni las reglas básicas."""
    rng = np.random.default_rng(20261218)
    names = ["exposición_diaria", "partido", "equipo_local", "liga", "mercado", "límite_cuenta"]
    for _ in range(10_000):
        bankroll = float(rng.uniform(0, 20_000))
        p = float(rng.uniform(0.02, 0.98))
        odds = float(rng.uniform(1.01, 15))
        commission = float(rng.choice([0.0, 0.02, 0.05]))
        remaining = {n: float(rng.uniform(-50, 400)) for n in names if rng.random() < 0.5}
        lim = StakeLimits(bankroll, 0.25, 0.02, 1.0, 0.5, remaining)
        r = propose_stake(p, odds, lim, commission)
        assert r.stake >= 0
        assert r.stake <= bankroll * 0.02 + 1e-9
        assert all(r.stake <= max(0.0, cap) + 1e-9 for cap in remaining.values())
        assert r.stake <= r.kelly_stake + 1e-9
        assert abs(r.stake / 0.5 - round(r.stake / 0.5)) < 1e-9
        assert r.stake == 0 or r.stake >= 1.0
        if expected_value(p, odds, commission) <= 0:
            assert r.stake == 0


def test_stop_events_recorded_once_per_local_day(book, config):
    """00:30 en Madrid (23:30 UTC del día anterior) y 22:00 en Madrid = mismo día local."""
    db, add = book
    early = datetime(2026, 12, 17, 23, 30, tzinfo=UTC)          # 18/12 00:30 Madrid
    add(300, 2.0, "loss", decided=early - timedelta(minutes=20), settled=early - timedelta(minutes=5))
    _blocks(db, config, now=early)
    _blocks(db, config, now=datetime(2026, 12, 18, 21, 0, tzinfo=UTC))   # 22:00 Madrid
    kinds = [r[0] for r in db.execute("SELECT kind FROM risk_events")]
    assert kinds.count("stop_daily") == 1
