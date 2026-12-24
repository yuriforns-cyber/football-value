"""Recalibración de tarjetas y córners (ADR 0009): sin fuga, coherente y reversible.

Datos SINTÉTICOS (MOCK): un modelo que exagera a propósito, para comprobar que se corrige.
"""

from __future__ import annotations

import copy
import json

import numpy as np
import pandas as pd
import pytest
from pydantic import ValidationError
from scipy.special import expit, logit

from footvalue.calibration import recalibrate as rc
from footvalue.calibration.evaluate import binary_ll
from footvalue.models.backtest import predict_block
from footvalue.models.dataset import pre_match_view
from footvalue.models.production import fit_league, price_match
from footvalue.schemas.config import AppConfig

from .synthetic import synthetic_league

SEASONS = [f"{y}-{y + 1}" for y in range(2019, 2024)]


@pytest.fixture
def frame() -> pd.DataFrame:
    """Dos ligas cuyas temporadas se solapan (una acaba después de que empiece la otra)."""
    rng = np.random.default_rng(3)
    parts = []
    for i, season in enumerate(SEASONS):
        for league, start, days in (("A", f"{2019 + i}-08-01", 300), ("B", f"{2019 + i}-10-01", 330)):
            n = 700
            base, signal = 0.5, rng.normal(0, 0.8, n)
            true = expit(logit(base) + 0.5 * signal)
            parts.append(pd.DataFrame({
                "league": league, "season": season,
                "match_date": pd.Timestamp(start) + pd.to_timedelta(rng.integers(0, days, n), unit="D"),
                "p_model": expit(logit(base) + signal),  # exagera: el doble de lo debido
                "p_naive": base + rng.normal(0, 0.01, n), "y": (rng.random(n) < true).astype(float)}))
    out = pd.concat(parts, ignore_index=True)
    out["match_id"] = out.index
    return out


def test_shrinks_an_overconfident_model_out_of_sample(frame):
    p, used = rc.walk_forward(frame, 2)
    assert used[SEASONS[-1]].w_model == pytest.approx(0.5, abs=0.12)
    ok = p.notna()
    assert binary_ll(p[ok], frame.y[ok]) < binary_ll(frame.p_model[ok], frame.y[ok])


def test_first_seasons_only_train(frame):
    p, used = rc.walk_forward(frame, 2)
    assert p[frame.season.isin(SEASONS[:2])].isna().all()
    assert p[frame.season.isin(SEASONS[2:])].notna().all() and list(used) == SEASONS[2:]


def test_no_leakage_when_leagues_overlap(frame):
    """Cambiar todo lo jugado desde que empieza la temporada en CUALQUIER liga no altera sus
    parámetros, aunque sean partidos de la temporada anterior de otra liga."""
    season = SEASONS[3]
    start = frame.loc[frame.season == season, "match_date"].min()
    late_previous = (frame.season < season) & (frame.match_date >= start)
    assert late_previous.any()  # el caso peligroso existe en los datos
    base, used = rc.walk_forward(frame, 2)
    mut = frame.copy()
    after = mut.match_date >= start
    mut.loc[after, "y"] = 1 - mut.loc[after, "y"]
    mut.loc[late_previous, "p_model"] = 0.9
    again, used_mut = rc.walk_forward(mut, 2)
    assert used_mut[season] == used[season]
    assert pd.Timestamp(used[season].trained_until) < start
    rows = frame.season == season
    pd.testing.assert_series_equal(base[rows], again[rows])


def test_higher_lines_never_more_likely():
    r = rc.Recalibration(0.1, 0.6, 0.4, 1, 2, "2024-01-01")
    p = r.apply([0.7, 0.5, 0.3], [0.65, 0.45, 0.25])
    assert p[0] > p[1] > p[2] and np.isnan(r.apply(np.nan, 0.5)) and np.isnan(r.apply(0.5, np.nan))
    assert 0 < r.apply(0.0, 1.0) < 1


def test_weights_cannot_be_negative(frame):
    frame["p_model"] = 1 - frame["p_model"]  # modelo que acierta al revés
    assert rc.fit(frame, 2).w_model == 0


# --------------------------------------------------------------- uso en la app
@pytest.fixture
def live(raw_config, tmp_path):
    data = copy.deepcopy(raw_config)
    data["paths"]["models_dir"] = str(tmp_path)
    data["backtest"]["min_train_seasons"] = 2
    return data


def _write(tmp_path, version: str) -> None:
    fits = {m: rc.Recalibration(0.05, 0.6, 0.35, 1000, 5, "2022-08-01")
            for m in ("total_cards", "total_corners")}
    (tmp_path / rc.FILE_NAME).write_text(json.dumps(rc.to_document(fits, {"model_version": version})),
                                         encoding="utf-8")


def test_loading_respects_config_and_model_version(live, tmp_path):
    config = AppConfig.model_validate(live)
    assert rc.load_recalibration(config) == {}  # sin fichero: modelo sin corregir
    _write(tmp_path, config.model.version)
    assert set(rc.load_recalibration(config)) == {"total_cards", "total_corners"}
    _write(tmp_path, "0.0.1")
    assert rc.load_recalibration(config) == {}  # ajustada con otro modelo
    _write(tmp_path, config.model.version)
    live["model"]["recalibration"]["markets"] = ["total_cards"]
    assert set(rc.load_recalibration(AppConfig.model_validate(live))) == {"total_cards"}


def test_config_rejects_markets_with_reference(live):
    live["model"]["recalibration"]["markets"] = ["match_odds_1x2"]
    with pytest.raises(ValidationError, match="total_cards"):
        AppConfig.model_validate(live)


def test_live_price_equals_backtest_price(live, tmp_path):
    """La ficha y el backtest deben recalibrar con las mismas entradas y dar lo mismo."""
    config = AppConfig.model_validate(live)
    _write(tmp_path, config.model.version)
    recal = rc.load_recalibration(config)
    df, _ = synthetic_league()
    d = pd.Timestamp("2022-09-15")
    block = df[df.match_date >= d].head(1)
    rows = pd.DataFrame(predict_block(pre_match_view(block), df[df.match_date < d], d, config, {}),
                        columns=["match_id", "market", "selection", "line", "p_model", "p_naive"])
    m = block.iloc[0]
    args = (fit_league(df, "E0", d, config), int(m.home_id), int(m.away_id), config, int(m.referee_id))
    prices = {(p.market, p.selection, p.line): p for p in price_match(*args, recalibration=recal)}
    plain = {(p.market, p.selection, p.line): p for p in price_match(*args)}
    checked = 0
    for r in rows[rows.market.isin(recal)].itertuples():
        over, under = prices[r.market, "over", r.line], prices[r.market, "under", r.line]
        assert over.p_raw == pytest.approx(r.p_model, abs=1e-4)
        assert over.p_model == pytest.approx(float(recal[r.market].apply(r.p_model, r.p_naive)), abs=1e-4)
        assert over.p_model + under.p_model == pytest.approx(1)
        assert over.p_raw == plain[r.market, "over", r.line].p_model
        checked += 1
    assert checked == 6
    for key, p in plain.items():
        assert p.p_raw is None
        if key[0] not in recal:
            assert prices[key].p_model == p.p_model  # 1X2 y goles no cambian
