"""Fase 2: modelos, anti-fuga, determinismo, de-vig y calibración de w.

Datos: liga SINTÉTICA (tests/synthetic.py, MOCK con fuerzas conocidas) y, para
el dataset y los días de descanso, la base de test.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy.optimize import approx_fprime

from footvalue.calibration import evaluate as ev
from footvalue.calibration.devig import devig, devig_rows
from footvalue.models.backtest import attach_outcomes, predict_block, run_league
from footvalue.models.counts import Group, fit_nb, nb_objective, total_over_probs
from footvalue.models.dataset import Timing, column_registry, dataset_hash, pre_match_view
from footvalue.models.goals import fit_goals
from footvalue.schemas.config import AppConfig

from .synthetic import synthetic_league

GOLDEN = Path(__file__).parent / "fixtures" / "golden" / "synthetic_predictions.csv"


@pytest.fixture
def mcfg(raw_config) -> AppConfig:
    data = copy.deepcopy(raw_config)
    data["backtest"]["min_train_seasons"] = 2
    data["backtest"]["workers"] = 1
    data["evaluation"]["bootstrap_samples"] = 200
    return AppConfig.model_validate(data)


@pytest.fixture(scope="module")
def league():
    return synthetic_league()


# --------------------------------------------------------------- auditoría de columnas
def test_column_registry_classifies_every_column(league):
    df, _ = league
    reg = column_registry()
    assert set(df.columns) == set(reg)
    assert reg["hg"] == Timing.POST_MATCH and reg["hy"] == Timing.POST_MATCH
    assert reg["hxg"] == Timing.POST_MATCH
    assert reg["ps_close_home"] == Timing.CLOSING and reg["bfe_close_over"] == Timing.CLOSING
    assert reg["ps_pre_home"] == Timing.PRE_MATCH and reg["referee_id"] == Timing.PRE_MATCH
    view = pre_match_view(df)
    assert not {c for c in view.columns if reg[c] != Timing.PRE_MATCH}
    assert "hg" not in view and "ps_close_home" not in view


def test_predict_block_refuses_leaky_inputs(league, mcfg):
    df, _ = league
    d = pd.Timestamp("2021-09-01")
    train, block = df[df.match_date < d], df[df.match_date >= d].head(5)
    with pytest.raises(AssertionError, match="no pre-partido"):
        predict_block(block, train, d, mcfg, {})  # bloque con goles y cierre
    with pytest.raises(AssertionError, match="posteriores"):
        predict_block(pre_match_view(block), df, d, mcfg, {})  # train con el futuro


# --------------------------------------------------------------- test de fuga temporal
def test_no_temporal_leakage_by_mutation(league, mcfg):
    """Se alteran todos los datos post-partido y de cierre desde d, y TODO lo posterior
    al bloque. Las predicciones del bloque [d, d+7) no pueden cambiar."""
    df, _ = league
    d = pd.Timestamp("2021-10-01")
    end = d + pd.Timedelta(days=6)
    base = run_league(df, mcfg, start=d, end=end)
    assert len(base) > 0

    rng = np.random.default_rng(99)
    mut = df.copy()
    reg = column_registry()
    from_d = mut["match_date"] >= d
    after = mut["match_date"] > end
    for col, timing in reg.items():
        if timing in (Timing.POST_MATCH, Timing.CLOSING) or col.startswith(("ps_pre", "bfe_pre", "avg_pre")):
            mut[col] = mut[col].astype(float)
        if timing in (Timing.POST_MATCH, Timing.CLOSING):
            mut.loc[from_d, col] = rng.integers(0, 9, from_d.sum()).astype(float) + 1.5
        elif col.startswith(("ps_pre", "bfe_pre", "avg_pre")):
            mut.loc[after, col] = rng.uniform(1.1, 9, after.sum())
    mut.loc[after, "referee_id"] = 999
    again = run_league(mut, mcfg, start=d, end=end)
    pd.testing.assert_frame_equal(base, again)


# --------------------------------------------------------------- determinismo y versionado
def test_backtest_is_deterministic(league, mcfg):
    df, _ = league
    a = run_league(df, mcfg, start=pd.Timestamp("2021-08-01"), end=pd.Timestamp("2021-10-01"))
    b = run_league(df, mcfg, start=pd.Timestamp("2021-08-01"), end=pd.Timestamp("2021-10-01"))
    pd.testing.assert_frame_equal(a, b)


def test_dataset_hash_tracks_content(league):
    df, _ = league
    h = dataset_hash(df)
    assert h == dataset_hash(df.sample(frac=1, random_state=1))  # el orden no importa
    changed = df.copy()
    changed.loc[0, "hg"] = changed.loc[0, "hg"] + 1
    assert dataset_hash(changed) != h


def test_golden_predictions(league, mcfg):
    """Regresión del modelo: cambiar el modelo obliga a regenerar el fichero dorado
    (FOOTVALUE_REGEN_GOLDEN=1) y a justificarlo en el CHANGELOG."""
    df, _ = league
    preds = run_league(df, mcfg, start=pd.Timestamp("2022-09-01"), end=pd.Timestamp("2022-09-20"))
    preds = preds.drop(columns=["refit_date"]).reset_index(drop=True)
    # un fichero dorado vacío no protege nada: exige los cuatro mercados
    assert set(preds["market"]) == {"match_odds_1x2", "total_goals", "total_cards", "total_corners"}
    if os.environ.get("FOOTVALUE_REGEN_GOLDEN") == "1" or not GOLDEN.exists():
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        preds.to_csv(GOLDEN, index=False, float_format="%.8f")
        if os.environ.get("FOOTVALUE_REGEN_GOLDEN") != "1":
            pytest.fail("fichero dorado creado; vuelve a ejecutar los tests")
    golden = pd.read_csv(GOLDEN)
    assert len(golden) == len(preds) > 0
    pd.testing.assert_frame_equal(preds, golden, check_dtype=False, atol=1e-6, rtol=0)


# --------------------------------------------------------------- modelos
def test_goals_model_recovers_known_strengths(league, mcfg):
    """Corrección del estimador: con toda la muestra (semivida larga, prior débil)
    debe recuperar las fuerzas reales. El rendimiento se mide en el backtest."""
    df, truth = league
    as_of = df["match_date"].max() + pd.Timedelta(days=1)
    model_cfg = mcfg.model.model_copy(update={
        "time_decay_half_life_days": 10000.0,
        "goals": mcfg.model.goals.model_copy(update={"prior_sd": 1.0})})
    g = fit_goals(df, as_of, model_cfg)
    est = np.array([g.att[g.team_index[t]] for t in truth["att"]])
    real = np.array(list(truth["att"].values()))
    assert np.corrcoef(est, real)[0, 1] > 0.85
    assert abs(g.home - truth["home"]) < 0.1
    probs = g.market_probs(*g.rates(101, 102), [2.5])
    assert abs(probs["home"] + probs["draw"] + probs["away"] - 1) < 1e-9


def test_unknown_team_gets_league_average(league, mcfg):
    df, _ = league
    g = fit_goals(df, df["match_date"].max() + pd.Timedelta(days=1), mcfg.model)
    lh, la = g.rates(55555, 66666)
    assert lh / la == pytest.approx(np.exp(g.home))


def test_nb_gradient_matches_numeric():
    rng = np.random.default_rng(3)
    n = 400
    X = np.column_stack([np.ones(n), rng.normal(size=n)])
    off = rng.normal(0, 0.1, n)
    groups = [Group(rng.integers(0, 6, n), 6, 0.4)]
    w = rng.uniform(0.2, 1, n)
    y = rng.negative_binomial(3, 0.5, n).astype(float)
    th = rng.normal(0, 0.2, 9)
    _, grad = nb_objective(th, y, X, off, groups, w)
    num = approx_fprime(th, lambda t: nb_objective(t, y, X, off, groups, w)[0], 1e-7)
    assert np.max(np.abs(grad - num) / np.maximum(1, np.abs(grad))) < 1e-4


def test_nb_recovers_dispersion():
    rng = np.random.default_rng(5)
    n, alpha, mu = 20000, 0.3, 4.0
    r = 1 / alpha
    y = rng.negative_binomial(r, r / (r + mu), n).astype(float)
    theta, info = fit_nb(y, np.ones((n, 1)), np.zeros(n), [], np.ones(n))
    assert info["converged"]
    assert np.exp(theta[0]) == pytest.approx(mu, rel=0.03)
    assert np.exp(theta[-1]) == pytest.approx(alpha, rel=0.1)


def test_total_distribution_is_proper():
    probs = total_over_probs(2.0, 1.8, 0.2, [0.5, 3.5, 20.5], 30)
    assert 0 < probs[3.5] < probs[0.5] < 1 and probs[20.5] < 1e-3


# --------------------------------------------------------------- de-vig
def test_devig_methods():
    odds = [1.5, 4.2, 6.5]
    for method in ("multiplicative", "power", "shin"):
        p = devig(odds, method)
        assert p.sum() == pytest.approx(1)
    mult, shin = devig(odds, "multiplicative"), devig(odds, "shin")
    assert mult[0] == pytest.approx((1 / 1.5) / sum(1 / o for o in odds))
    assert shin[0] > mult[0] and shin[2] < mult[2]  # corrige el sesgo favorito-outsider
    assert devig([2.0, 2.0], "shin") == pytest.approx([0.5, 0.5])  # sin margen
    with pytest.raises(ValueError):
        devig([0, 2.0], "power")
    rows = devig_rows(np.array([[2.0, 2.0], [np.nan, 1.5]]), "multiplicative")
    assert np.isnan(rows[1]).all() and rows[0].sum() == pytest.approx(1)


# --------------------------------------------------------------- calibración de w
def _fake_preds(p_true, p_model, p_sharp, seasons, rng):
    y = (rng.uniform(size=len(p_true)) < p_true).astype(float)
    return pd.DataFrame({"match_id": np.arange(len(p_true)), "market": "total_goals",
                         "selection": "over", "line": 2.5, "y": y, "p_model": p_model,
                         "p_sharp_pre": p_sharp, "season": seasons})


def test_w_goes_to_the_better_source(mcfg):
    rng = np.random.default_rng(0)
    n = 6000
    truth = rng.uniform(0.2, 0.8, n)
    noisy = np.clip(truth + rng.normal(0, 0.15, n), 0.02, 0.98)
    seasons = np.repeat(["2020-2021", "2021-2022", "2022-2023"], n // 3)
    good_model = ev.calibrate_w(_fake_preds(truth, truth, noisy, seasons, rng), mcfg)
    good_sharp = ev.calibrate_w(_fake_preds(truth, noisy, truth, seasons, rng), mcfg)
    assert good_model.w_final > 0.8 and good_sharp.w_final < 0.2
    assert set(good_model.w_by_season) == {"2021-2022", "2022-2023"}  # anidado: sin la 1.ª
    assert good_model.nested_diff_ci[2] < 0  # la mezcla bate a la sharp ruidosa


def test_outcomes_attached_after_prediction(league, mcfg):
    df, _ = league
    preds = run_league(df, mcfg, start=pd.Timestamp("2021-09-01"), end=pd.Timestamp("2021-09-07"))
    assert "y" not in preds
    out = attach_outcomes(preds, df, mcfg)
    one = out[out["market"] == "match_odds_1x2"].groupby("match_id")["y"].sum()
    assert (one == 1).all()
    ev_1x2 = ev.events(out[out["market"] == "match_odds_1x2"], "p_model")
    assert len(ev_1x2) == out["match_id"].nunique()


def test_rest_days(db):
    from footvalue.models.dataset import rest_days

    now = "2026-01-01T00:00:00+00:00"
    db.execute("INSERT INTO competitions (code, name, country, tier) VALUES ('E0','PL','ENG',1)")
    for name in ("A", "B", "C"):
        db.execute("INSERT INTO teams (canonical_name, created_at) VALUES (?, ?)", (name, now))
    for mid, (day, h, a) in enumerate([("2025-08-01", 1, 2), ("2025-08-05", 3, 1),
                                       ("2025-08-09", 2, 1)], start=1):
        db.execute("INSERT INTO matches (match_id, competition_id, season, match_date, "
                   "home_team_id, away_team_id, source, fetched_at) VALUES (?,1,'2025-2026',?,?,?,'manual',?)",
                   (mid, day, h, a, now))
    rest = rest_days(db)
    assert np.isnan(rest[(1, 1)])          # primer partido: sin descanso conocido
    assert rest[(2, 1)] == 4 and rest[(3, 1)] == 4 and rest[(3, 2)] == 8
