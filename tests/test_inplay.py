"""Cálculo en directo: coherencia, recuperación de parámetros conocidos y ausencia de fuga."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from scipy.stats import poisson

from footvalue.models import inplay as ip

PARAMS = ip.InplayParams(0.44, 0.54, 0.0, 0.12, 0.06, 1000, "2026-12-01")


def _simulated(n: int = 24000, seasons: int = 4) -> pd.DataFrame:
    """Partidos SIMULADOS con tasas, reparto por partes y efecto del marcador conocidos."""
    rng = np.random.default_rng(3)
    lh, la = rng.uniform(0.7, 2.4, n), rng.uniform(0.5, 1.9, n)
    hh, ha = rng.poisson(lh * 0.44), rng.poisson(la * 0.44)
    push = lambda mine, other: np.exp(0.2 * (mine < other))  # noqa: E731
    hg = hh + rng.poisson(lh * 0.54 * push(hh, ha))
    ag = ha + rng.poisson(la * 0.54 * push(ha, hh))
    year = np.arange(n) * seasons // n
    return pd.DataFrame({"match_id": range(n), "season": [f"{2019 + y}-{2020 + y}" for y in year],
                         "match_date": pd.to_datetime([f"{2019 + y}-10-01" for y in year]),
                         "lh": lh, "la": la, "hh": hh, "ha": ha, "hg": hg, "ag": ag})


def test_implied_rates_reproduce_the_odds():
    lh, la = np.array([1.8, 0.9, 1.2]), np.array([0.8, 1.9, 1.2])
    g = np.arange(30)
    home = [np.tril(np.outer(poisson.pmf(g, a), poisson.pmf(g, b)), -1).sum() for a, b in zip(lh, la)]
    away = [np.triu(np.outer(poisson.pmf(g, a), poisson.pmf(g, b)), 1).sum() for a, b in zip(lh, la)]
    got = ip.implied_rates(home, away, poisson.sf(2, lh + la))
    assert np.allclose(got[0], lh, atol=1e-3) and np.allclose(got[1], la, atol=1e-3)


def test_price_is_coherent():
    out = ip.price(1.5, 1.2, 45, 1, 1, PARAMS, [1.5, 2.5, 3.5])
    assert sum(out.p.values()) == pytest.approx(1)
    assert out.over[1.5] == 1.0 and 1 > out.over[2.5] > out.over[3.5] > 0
    lead = [ip.price(1.5, 1.2, m, 1, 0, PARAMS, [2.5]).p["home"] for m in (10, 45, 70, 89)]
    assert lead == sorted(lead) and lead[-1] > 0.95
    mirror = ip.price(1.2, 1.5, 60, 0, 1, PARAMS, [2.5])
    direct = ip.price(1.5, 1.2, 60, 1, 0, PARAMS, [2.5])
    assert mirror.p["away"] == pytest.approx(direct.p["home"])
    for bad in ((90, 0, 0), (-1, 0, 0), (10, -1, 0)):
        with pytest.raises(ValueError):
            ip.price(1.5, 1.2, *bad, PARAMS, [2.5])


def test_price_at_half_time_is_the_measured_one():
    """La página usa `price`; lo medido es `halftime_probs`. Tienen que ser lo mismo."""
    df = _simulated(300)
    p, over = ip.halftime_probs(df, PARAMS)
    for i in range(0, 300, 29):
        r = df.iloc[i]
        one = ip.price(r.lh, r.la, 45, int(r.hh), int(r.ha), PARAMS, [2.5])
        assert list(one.p.values()) == pytest.approx(list(p[i])) and one.over[2.5] == pytest.approx(over[i])


def test_fit_recovers_known_values():
    got = ip.fit(_simulated())
    assert got.first_half == pytest.approx(0.44, abs=0.01)
    assert got.second_half == pytest.approx(0.54, abs=0.02)
    assert got.trailing == pytest.approx(0.2, abs=0.05) and got.leading == pytest.approx(0, abs=0.05)
    assert got.draw_logit == pytest.approx(0, abs=0.06)  # simulados sin exceso de empates


def test_walk_forward_uses_only_the_past_and_beats_frequency():
    df = _simulated()
    res = ip.walk_forward(df, 2)
    assert res["season"].nunique() == 2
    m = ip.summary(res)
    assert m["1x2"]["ic"][1] < 0 and m["ou"]["ic"][1] < 0
    # Cambiar los resultados de la última temporada no puede mover la predicción de ninguna.
    changed, last = df.copy(), df["season"] == df["season"].max()
    changed.loc[last, ["hg", "ag"]] = changed.loc[last, ["hh", "ha"]].to_numpy() + 3
    other = ip.walk_forward(changed, 2)
    assert np.allclose(res["p_home"], other["p_home"]) and np.allclose(res["p_draw"], other["p_draw"])


def test_params_file_round_trip(tmp_config, tmp_path):
    raw = tmp_config.model_dump(mode="json")
    raw["paths"]["models_dir"] = str(tmp_path)
    cfg = type(tmp_config).model_validate(raw)
    assert ip.load_params(cfg) is None
    import json
    from dataclasses import asdict

    (tmp_path / ip.FILE_NAME).write_text(json.dumps({"params": asdict(PARAMS), "metrics": {"a": 1}}), "utf-8")
    assert ip.load_params(cfg) == (PARAMS, {"a": 1})


def test_live_page(ingest_raw_config, tmp_path, monkeypatch):
    import json
    from dataclasses import asdict

    import yaml
    from streamlit.testing.v1 import AppTest

    from footvalue.ingest.http import FetchError
    from footvalue.ui import radar

    from .conftest import ROOT

    def offline(*_a):
        raise FetchError("sin red", permanent=False)

    monkeypatch.setattr(radar, "fetch_fixtures", offline)
    metrics = {"partidos": 41158, "1x2": {"modelo": 0.82, "frecuencia": 0.86}}
    models = tmp_path / "models"
    models.mkdir()
    (models / ip.FILE_NAME).write_text(json.dumps({"params": asdict(PARAMS), "metrics": metrics}), "utf-8")
    ingest_raw_config["paths"]["models_dir"] = str(models)
    file = tmp_path / "config.yaml"
    file.write_text(yaml.safe_dump(ingest_raw_config, allow_unicode=True), encoding="utf-8")
    monkeypatch.setenv("FOOTVALUE_CONFIG", str(file))
    app = AppTest.from_file(str(ROOT / "footvalue" / "ui" / "app.py"), default_timeout=60).run()
    app.sidebar.radio[0].set_value("En directo").run()
    assert not app.exception and not app.dataframe
    for sel, odd in (("home", 2.1), ("draw", 3.5), ("away", 3.7), ("over", 1.9), ("under", 1.96)):
        app.number_input(key=f"live-A mano-{sel}").set_value(odd)
    app.run()
    table = app.dataframe[0].value
    assert len(table) == 9 and "41.158" in app.info[0].value
    app.checkbox[0].check().run()
    assert not app.dataframe and "expulsiones" in app.warning[0].value
