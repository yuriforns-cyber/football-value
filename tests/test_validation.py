"""Validación estadística: cuotas por casa, señales, evidencia y ausencia de fuga temporal."""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import UTC, date, datetime

import numpy as np
import pandas as pd
import pytest

from footvalue.evaluation import paper
from footvalue.validation import history, houses, live, report, stats
from footvalue.valuation import calibration as cal

from .conftest import ROOT
from .test_paper import env  # noqa: F401 - liga real E0 2023-24 cargada

NOW = datetime(2023, 9, 1, 12, 0, tzinfo=UTC)


@pytest.fixture
def raw_config(raw_config, tmp_path):
    """Carpeta de modelos propia: estas pruebas escriben en ella."""
    models = tmp_path / "models"
    shutil.copytree(raw_config["paths"]["models_dir"], models)
    raw_config["paths"]["models_dir"] = str(models)
    return raw_config


def _bets(n: int, odds: float, wins: int, clv: float | None = 0.0, per_match: int = 1) -> pd.DataFrame:
    y = np.zeros(n)
    y[np.linspace(0, n - 1, wins).astype(int)] = 1
    return pd.DataFrame({"match_id": np.arange(n) // per_match, "match_date": "2024-01-01", "odds": odds,
                         "y": y, "p": 1 / odds, "ev": 0.04,
                         "clv": np.nan if clv is None else clv + np.tile([-0.01, 0.01], n)[:n]})


def _paper(conn, home, away, **extra) -> int:
    row = {"competition_id": 1, "match_date": "2023-08-12", "home_team_id": home, "away_team_id": away,
           "bookmaker": "winamax", "market": "match_odds_1x2", "selection": "home", "odds": 2.5,
           "reference_json": "{}", "p_model": 0.44, "p_sharp": 0.45, "p_final": 0.45, "ev": 0.125,
           "ev_shrunk": 0.05, "threshold": 0.03, "semaphore": "verde", "stake_suggested": 10.0,
           "detected_at": "2023-08-10T10:00:00+00:00", "model_version": "0.2.0", "config_version": "x",
           "fair_odds": 1 / 0.45, "sample_size": 30, "features_json": "{}"} | extra
    return conn.execute(f"INSERT INTO paper_bets ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                        list(row.values())).lastrowid


# ------------------------------------------------------------------ evidencia
@pytest.mark.parametrize(("bets", "expected"), [
    (_bets(0, 2.0, 0), "sin_datos"),
    (_bets(99, 2.0, 80, 0.10), "insuficiente"),        # 60 % de rentabilidad, pero pocas
    (_bets(499, 2.0, 400, None), "sin_demostrar"),     # muy rentable y 499 < 500
    (_bets(499, 2.0, 400, 0.05), "prometedor"),
    (_bets(500, 2.0, 400, None), "rentable"),
    (_bets(600, 2.0, 310, None), "sin_demostrar"),     # +3 %: puede ser suerte
    (_bets(600, 2.0, 200, 0.05), "pierde"),            # el CLV no tapa una pérdida clara
])
def test_evidence_levels(config, bets, expected):
    assert stats.summarize(bets, config)["evidencia"] == expected


def test_interval_counts_matches_not_bets(config):
    """Repetir cada apuesta cuatro veces en el mismo partido no añade información."""
    one = _bets(400, 2.0, 210)
    four = pd.concat([one] * 4)
    a, b = stats.summarize(one, config), stats.summarize(four, config)
    assert b["apuestas"] == 1600 and b["partidos"] == 400
    assert b["yield_hi"] - b["yield_lo"] == pytest.approx(a["yield_hi"] - a["yield_lo"], rel=0.02)


def test_many_groups_need_stronger_evidence(config):
    b = _bets(600, 2.0, 327, None)  # +9 %: pasa solo, no entre 30 grupos
    assert stats.summarize(b, config)["evidencia"] == "rentable"
    assert stats.summarize(b, config, comparisons=30)["evidencia"] == "sin_demostrar"


def test_bets_needed_matches_formula():
    assert stats.bets_needed(1.0, 0.03) == pytest.approx(8721, abs=2)


def test_calibration_detects_overconfidence_and_accepts_good(config):
    rng = np.random.default_rng(3)
    true = rng.uniform(0.2, 0.8, 20000)
    y = (rng.random(20000) < true).astype(float)
    good = stats.calibration(true, y, np.arange(20000), 10, 0.95)
    logit = np.log(true / (1 - true)) * 2
    bad = stats.calibration(1 / (1 + np.exp(-logit)), y, np.arange(20000), 10, 0.95)
    assert stats.calibration_problem(good, config) is None
    assert bad["pendiente"] == pytest.approx(0.5, abs=0.04)
    assert "exagera" in stats.calibration_problem(bad, config)


def test_bankroll_uses_opening_balance_and_caps(config):
    b = pd.DataFrame({"match_id": [1, 2], "match_date": ["2024-01-01", "2024-01-02"], "odds": [2.0, 2.0],
                      "p": [0.99, 0.99], "y": [1.0, 0.0]})
    cap, start = config.staking.max_stake_pct, config.bankroll.initial
    out = stats.bankroll_curve(b, config)
    assert [v for _, v in out["curva"]] == pytest.approx([start * (1 + cap), start * (1 + cap) * (1 - cap)])


# ------------------------------------------------------------------ cuotas por casa
def test_house_odds_are_copied_exactly_once_and_protected(env, config):  # noqa: F811
    conn, cfg = env[0], env[1]
    before = conn.execute("SELECT COUNT(*), SUM(odds) FROM odds_snapshots").fetchone()
    rep = houses.load_houses(conn, cfg, NOW)
    assert rep.rows > 0 and rep.unmatched == 0
    row = conn.execute(
        "SELECT h.* FROM house_odds h JOIN matches m USING (match_id) JOIN teams t ON t.team_id = "
        "m.home_team_id WHERE t.canonical_name = 'Burnley' AND m.match_date = '2023-08-11' AND bookmaker "
        "= 'bet365' AND snapshot_kind = 'pre_closing' AND market = 'match_odds_1x2'").fetchone()
    assert (row["odds_home"], row["odds_draw"], row["odds_away"]) == (8.0, 5.5, 1.33)
    assert houses.load_houses(conn, cfg, NOW).files == 0
    assert tuple(conn.execute("SELECT COUNT(*), SUM(odds) FROM odds_snapshots").fetchone()) == tuple(before)
    for sql in ("UPDATE house_odds SET odds_home = 3", "DELETE FROM house_odds"):
        with pytest.raises(sqlite3.IntegrityError, match="originales"):
            conn.execute(sql)


# ------------------------------------------------------------------ señales reales
def _pair(conn):
    return conn.execute("SELECT home_team_id, away_team_id FROM matches WHERE match_date = '2023-08-12' "
                        "ORDER BY match_id LIMIT 1").fetchone()


@pytest.mark.parametrize("column", [
    "p_model", "p_sharp", "p_final", "reference_json", "stake_suggested", "threshold", "model_version",
    "semaphore", "kickoff_utc", "fair_odds", "sample_size", "features_json", "sport", "odds", "detected_at"])
def test_detected_signal_cannot_be_rewritten(env, column):  # noqa: F811
    conn = env[0]
    pid = _paper(conn, *_pair(conn))
    with pytest.raises(sqlite3.IntegrityError, match="solo se puede liquidar"):
        conn.execute(f"UPDATE paper_bets SET {column} = 7 WHERE paper_id = ?", (pid,))


def test_postponed_match_is_voided_and_cancelled_is_manual(env):  # noqa: F811
    conn, cfg = env[0], env[1]
    home, away = _pair(conn)
    moved = _paper(conn, home, away, match_date="2023-08-05")  # se jugó el 12: aplazado una semana
    rep = paper.settle_paper(conn, cfg, NOW)
    row = conn.execute("SELECT * FROM paper_bets WHERE paper_id = ?", (moved,)).fetchone()
    assert rep.postponed == 1 and (row["outcome"], row["void_kind"]) == ("void", "postponed")
    assert "2023-08-12" in row["note"] and paper.status(row, NOW.date(), cfg) == "aplazada"
    a, b = conn.execute("SELECT a.team_id, b.team_id FROM teams a JOIN teams b ON a.team_id <> b.team_id "
                        "WHERE NOT EXISTS (SELECT 1 FROM matches m WHERE m.home_team_id = a.team_id AND "
                        "m.away_team_id = b.team_id) LIMIT 1").fetchone()
    other = _paper(conn, a, b, match_date="2023-08-05")  # no aparece jugado: no se inventa el motivo
    rep = paper.settle_paper(conn, cfg, NOW)
    row = conn.execute("SELECT * FROM paper_bets WHERE paper_id = ?", (other,)).fetchone()
    assert rep.overdue == 1 and row["outcome"] is None
    assert paper.status(row, NOW.date(), cfg) == "sin resultado"
    paper.settle_manual(conn, other, "cancelled", NOW)
    row = conn.execute("SELECT * FROM paper_bets WHERE paper_id = ?", (other,)).fetchone()
    assert paper.status(row, NOW.date(), cfg) == "cancelada"


def test_signal_stores_everything_known_at_detection(env):  # noqa: F811
    from .test_paper import _hide_result, _sheet

    conn = env[0]
    _hide_result(conn)
    cands, _ = _sheet(env, {"home": 7.0, "draw": 4.5, "away": 1.60})
    row = conn.execute("SELECT * FROM paper_bets").fetchone()
    cv = next(c for c in cands if c.selection == "away")
    assert row["sport"] == "football" and row["fair_odds"] == pytest.approx(1 / cv.p_final)
    assert row["sample_size"] == cv.sample_size and row["p_sharp"] == pytest.approx(cv.p_sharp)
    seen = json.loads(row["features_json"])
    assert seen["estadisticas"] == [list(c) for c in cv.contributions] and seen["peso_modelo"] == cv.w


def test_results_are_downloaded_only_when_a_signal_needs_them(env, monkeypatch):  # noqa: F811
    from footvalue import cli

    conn, cfg = env[0], env[1]
    calls = []

    class Pipe:
        def run(self, *args):
            calls.append(args)

    monkeypatch.setattr(cli, "_pipeline", lambda *_: Pipe())
    cli._refresh_results(cfg, conn)
    assert calls == []
    pid = _paper(conn, *_pair(conn))
    cli._refresh_results(cfg, conn)
    assert len(calls) == 1 and calls[0][:2] == (["football_data"], ["E0"])
    row = conn.execute("SELECT outcome FROM paper_bets WHERE paper_id = ?", (pid,)).fetchone()
    assert row["outcome"] in ("win", "loss")
    cli._refresh_results(cfg, conn)
    assert len(calls) == 1


def test_enough_bets_is_not_conclusive_if_zero_is_inside_the_margin(config):
    from footvalue.evaluation.metrics import summarize

    def frame(wins):
        b = _bets(600, 2.0, wins)
        return pd.DataFrame({"odds_offered": b["odds"], "unit": 1.0, "commission": 0.0, "clv_sharp": b["clv"],
                             "clv_close": b["clv"], "settled_at": "2024-01-01",
                             "outcome": np.where(b["y"] == 1, "win", "loss")})
    assert not summarize(frame(310), "x", "unit", config).conclusive
    assert summarize(frame(400), "x", "unit", config).conclusive


def test_live_uses_recorded_odds_and_ignores_voids(env):  # noqa: F811
    conn, cfg = env[0], env[1]
    a = _paper(conn, *_pair(conn), odds=2.5)
    b = _paper(conn, *_pair(conn), selection="away", odds=4.0)
    c = _paper(conn, *_pair(conn), selection="draw", odds=9.0)
    paper.settle_manual(conn, a, "win", NOW)
    paper.settle_manual(conn, b, "loss", NOW)
    paper.settle_manual(conn, c, "cancelled", NOW)
    doc = live.build(conn, cfg, date(2023, 9, 1))
    assert doc["senales"] == 3 and doc["total"]["apuestas"] == 2
    assert doc["total"]["beneficio_u"] == pytest.approx(1.5 - 1)
    assert doc["total"]["evidencia"] == "insuficiente"
    assert doc["por_deporte"][0]["sport"] == "football"


# ------------------------------------------------------------------ histórico sin fuga
def _history_case(config, seasons=("2020-2021", "2021-2022", "2022-2023"), n=400, seed=1):
    rng = np.random.default_rng(seed)
    rows, mid = [], 0
    for s in seasons:
        for _ in range(n):
            mid += 1
            p = rng.uniform(0.3, 0.7)
            for sel, q in (("over", p), ("under", 1 - p)):
                rows.append({"match_id": mid, "season": s, "market": "total_goals", "selection": sel,
                             "p_pinnacle": q, "p_pinnacle_cierre": np.clip(q + rng.normal(0, .02), .05, .95),
                             "odds": 1 / q * rng.uniform(0.97, 1.08)})
    d = pd.DataFrame(rows)
    probs = d[["match_id", "market", "selection", "p_pinnacle", "p_pinnacle_cierre"]]
    prices = d[["match_id", "market", "selection", "odds"]].assign(house=history.BEST)
    return probs, prices, d.drop_duplicates("match_id").set_index("match_id")["season"]


def test_shrinkage_for_a_season_ignores_that_season_and_later(config):
    probs, prices, seasons = _history_case(config)
    base = history.shrinkage_by_season(probs, prices, seasons, ["2021-2022"], config)
    future = probs["match_id"].map(seasons) >= "2021-2022"
    altered = probs.assign(p_pinnacle_cierre=probs["p_pinnacle_cierre"].where(~future, 0.01))
    again = history.shrinkage_by_season(altered, prices, seasons, ["2021-2022"], config)
    assert base == again and base["2021-2022"]["ajustado_hasta"] == "2020-2021"
    past = probs.assign(p_pinnacle_cierre=probs["p_pinnacle_cierre"].where(future, 0.01))
    assert history.shrinkage_by_season(past, prices, seasons, ["2021-2022"], config) != base


def test_season_weight_never_looks_ahead():
    w = {"2020-2021": 0.11, "2021-2022": 0.0}
    assert history.season_weight(w, "2020-2021") == 0.11
    assert history.season_weight(w, "2026-2027") == 0.0  # sin Pinnacle: el último elegido antes
    with pytest.raises(history.NoBacktest):
        history.season_weight(w, "2019-2020")


def test_simulation_decides_without_close_or_result(config):
    """Cambiar el cierre y el resultado cambia el CLV y la ganancia, nunca qué se apuesta."""
    probs, prices, seasons = _history_case(config)
    docs = history.shrinkage_by_season(probs, prices, seasons, ["2022-2023"], config)
    f = probs[probs["match_id"].map(seasons) == "2022-2023"].assign(
        league="E0", season="2022-2023", match_date="2022-09-01", line=2.5, y=1.0,
        propio=np.nan, mercado=np.nan, p_cierre=0.5)
    f["pinnacle"] = f["p_pinnacle"]
    a = history.simulate(f, prices, docs, config)
    b = history.simulate(f.assign(y=0.0, p_cierre=0.9), prices, docs, config)
    key = ["method", "house", "match_id", "selection", "odds", "ev"]
    assert len(a) > 0 and a[key].equals(b[key]) and not a["clv"].equals(b["clv"])
    thr = cal.threshold_for(docs["2022-2023"], "total_goals", config)[0]
    assert thr > 0 and (a["ev"] >= thr).all() and (a["ev"] <= a["ev_bruto"] + 1e-12).all()


def test_under_is_the_complement_of_over():
    p = pd.DataFrame([{"match_id": 1, "league": "E0", "season": "s", "match_date": "d", "market": "total_goals",
                       "selection": "over", "line": 2.5, "p_model": 0.6, "p_naive": 0.5, "y": 1.0}])
    under = history.expand_under(p).set_index("selection").loc["under"]
    assert (under["p_model"], under["y"]) == (0.4, 0.0)


def test_validate_without_backtest_explains_what_to_do(env):  # noqa: F811
    with pytest.raises(history.NoBacktest, match="make backtest"):
        report.run(env[0], env[1], "r", NOW)
    assert report.load(env[1]) is None


# ------------------------------------------------------------------ pantalla
def _document(config) -> dict:
    """Documento con la forma real, hecho con apuestas inventadas SOLO para la prueba."""
    rows = []
    for i, (house, n, wins) in enumerate((("bet365", 120, 60), (history.BEST, 600, 200))):
        for j, m in enumerate(history.METHODS):
            rows.append(_bets(n, 2.0, wins).assign(method=m, house=house, market="total_goals", league="E0",
                                                   season="2022-2023"))
    b = pd.concat(rows, ignore_index=True)
    rng = np.random.default_rng(0)
    p = rng.uniform(0.3, 0.7, 500)
    f = pd.DataFrame({"match_id": range(500), "market": "total_goals", "selection": "over", "line": 2.5,
                      "season": "s", "y": (rng.random(500) < p) * 1.0, "propio": p, "pinnacle": p, "mercado": p})
    summary = stats.grouped(b, ["method", "house", "market"], config)
    for r in summary:
        r["partidos_con_cuota"] = 1000
    return {"created_at": "2026-12-25T10:00:00+00:00", "run_id": "r", "backtest": {"run_id": "x"},
            "periodos": {"prueba": ["2021-2022", "2022-2023"]}, "resumen": summary,
            "por_metodo": stats.grouped(b, ["method", "house"], config),
            "por_liga": stats.grouped(b, ["method", "house", "league"], config),
            "por_temporada": stats.grouped(b, ["method", "house", "season"], config),
            "bankroll": [{"method": m, "house": h} | stats.bankroll_curve(g.assign(p=0.55), config)
                         for (m, h), g in b.groupby(["method", "house"])],
            "calibracion": {"total_goals": history.quality(
                f, {"propio": "propio", "pinnacle": "pinnacle", "mercado": "mercado"}, "pinnacle", config)}}


def test_page_shows_no_data_then_honest_verdict(env, ingest_raw_config, tmp_path, monkeypatch):  # noqa: F811
    import yaml
    from streamlit.testing.v1 import AppTest

    conn, cfg = env[0], env[1]
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(yaml.safe_dump(ingest_raw_config, allow_unicode=True), encoding="utf-8")
    monkeypatch.setenv("FOOTVALUE_CONFIG", str(cfg_file))
    app = AppTest.from_file(str(ROOT / "footvalue" / "ui" / "app.py"), default_timeout=60).run()
    app.sidebar.radio[0].set_value("Validación").run()
    assert not app.exception
    infos = " ".join(i.value for i in app.info)
    assert "make validate" in infos and "Sin datos" in infos

    target = report.path(cfg)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(_document(cfg), default=float), encoding="utf-8")
    paper.settle_manual(conn, _paper(conn, *_pair(conn)), "win", NOW)
    app.run()
    assert not app.exception
    assert any("no está demostrado" in w.value for w in app.warning)
    assert any("pierde incluso" in e.value for e in app.error)
    assert not app.success or all("rentable" not in s.value for s in app.success)
