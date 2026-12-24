"""Señales en papel: se guardan solas desde la ficha, no tocan el dinero real y se
liquidan con las mismas reglas. Partidos REALES del fixture E0 2023-24."""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime, time, timedelta

import pandas as pd
import pytest
import yaml

from footvalue.calibration.devig import devig
from footvalue.evaluation import paper
from footvalue.evaluation.clv import recent_clv
from footvalue.evaluation.metrics import bets_frame
from footvalue.evaluation.report import build_report
from footvalue.models.dataset import load_dataset
from footvalue.models.production import fit_league
from footvalue.ui import service as svc
from footvalue.valuation.ledger import ledger_state
from footvalue.valuation.risk import set_kill

from .conftest import ROOT, _client_for_tests

BEFORE = datetime(2023, 8, 10, 12, 0, tzinfo=UTC)  # víspera de Burnley 0-3 Man City
AFTER = datetime(2023, 8, 14, 12, 0, tzinfo=UTC)
REF = {"home": 8.0, "draw": 4.8, "away": 1.40}


@pytest.fixture
def env(ingest_config, make_pipeline):
    """Como en la vida real: la ficha se calcula cuando el partido aún no tiene resultado."""
    pipe = make_pipeline(ingest_config, _client_for_tests())
    pipe.run(sources_=["football_data"], leagues=["E0"], seasons=["2023-2024"])
    conn = pipe.conn
    ids = dict(conn.execute("SELECT canonical_name, team_id FROM teams").fetchall())
    models = fit_league(load_dataset(conn, ["E0"]), "E0", pd.Timestamp("2024-06-01"), ingest_config)
    match = svc.MatchInput("E0", ids["Burnley"], ids["Man City"], date(2023, 8, 11))
    return conn, ingest_config, models, match, ids


def _hide_result(conn, day="2023-08-11"):
    """Aparta el resultado del partido y devuelve la función que lo «descarga»."""
    where = "match_id IN (SELECT match_id FROM matches WHERE match_date = ?)"
    rows = [dict(r) for r in conn.execute(f"SELECT * FROM match_stats WHERE {where}", (day,))]
    conn.execute(f"DELETE FROM match_stats WHERE {where}", (day,))

    def arrive():
        for r in rows:
            conn.execute(f"INSERT INTO match_stats ({', '.join(r)}) VALUES ({', '.join('?' * len(r))})",
                         tuple(r.values()))
    return arrive


def _sheet(env, house, now=BEFORE, match=None, market="match_odds_1x2", line=None, ref=REF):
    conn, config, models, m, _ = env
    match = match or m
    cands = svc.build_candidates(models, match, [svc.OddsInput(market, line, house, ref)], config, conn,
                                 now, "winamax")
    return cands, paper.record_signals(conn, config, models, match, cands, bookmaker="winamax", now=now)


def _rows(conn):
    return conn.execute("SELECT * FROM paper_bets ORDER BY paper_id").fetchall()


def test_only_value_signals_are_saved_with_exact_odds(env):
    conn, *_ = env
    _hide_result(conn)
    cands, rep = _sheet(env, {"home": 7.0, "draw": 4.5, "away": 1.60})
    assert [c.selection for c in cands if c.assessment.signal] == ["away"]
    assert rep.saved == 1 and rep.already == 0 and rep.skipped is None
    (row,) = _rows(conn)
    away = next(c for c in cands if c.selection == "away")
    assert (row["selection"], row["odds"], row["match_date"]) == ("away", 1.60, "2023-08-11")
    assert row["p_final"] == away.p_final and row["ev"] == away.ev and row["held_back"] is None
    assert row["detected_at"].startswith("2023-08-10") and row["outcome"] is None


def test_paper_never_touches_real_money_or_datasets(env):
    conn, config, *_ = env
    _hide_result(conn)
    tables = ("matches", "odds_snapshots", "model_outputs", "decisions", "results", "risk_events")
    count = lambda: {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables}  # noqa: E731
    before, ledger = count(), ledger_state(conn, config, AFTER)
    match = svc.MatchInput("E0", env[4]["Arsenal"], env[4]["Chelsea"], date(2027, 1, 10))
    assert _sheet(env, {"away": 1.60}, match=match)[1].saved == 1
    assert _sheet(env, {"away": 1.60})[1].saved == 1
    pid = _rows(conn)[0]["paper_id"]
    paper.settle_manual(conn, pid, "loss", AFTER)
    assert count() == before and ledger_state(conn, config, AFTER) == ledger
    assert bets_frame(conn, config).empty and recent_clv(conn, config) == []


def test_first_detection_wins_and_void_allows_correction(env):
    conn, config, *_ = env
    arrive = _hide_result(conn)
    assert _sheet(env, {"away": 1.95})[1].saved == 1              # cuota mal tecleada
    _, again = _sheet(env, {"away": 1.60}, now=BEFORE + timedelta(hours=1))
    assert (again.saved, again.already) == (0, 1) and "primera cuota" in again.message()
    pid = _rows(conn)[0]["paper_id"]
    with pytest.raises(ValueError, match="motivo"):
        paper.settle_manual(conn, pid, "void", BEFORE, "  ")
    paper.settle_manual(conn, pid, "void", BEFORE, "cuota mal tecleada")
    assert _sheet(env, {"away": 1.60})[1].saved == 1
    with pytest.raises(ValueError, match="ya está liquidada"):
        paper.settle_manual(conn, pid, "win", BEFORE)
    arrive()
    assert paper.settle_paper(conn, config, AFTER).settled == 1
    total = paper.paper_performance(paper.paper_frame(conn, config), config)["global"].iloc[0]
    assert total["señales"] == 1 and total["ganancia (unidades)"] == pytest.approx(0.60)


def test_saved_signals_cannot_be_edited_or_deleted(env):
    conn, *_ = env
    _hide_result(conn)
    _sheet(env, {"away": 1.60})
    for sql in ("UPDATE paper_bets SET odds = 3.0", "UPDATE paper_bets SET ev = 1", "DELETE FROM paper_bets"):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)
    assert _rows(conn)[0]["odds"] == 1.60


def test_nothing_saved_once_the_match_started_or_has_result(env):
    conn, _, _, match, ids = env
    assert "ya tiene resultado" in _sheet(env, {"away": 1.60})[1].message()
    _hide_result(conn)
    assert _sheet(env, {"away": 1.60}, now=AFTER)[1].skipped
    started = svc.MatchInput("E0", match.home_id, match.away_id, match.match_date, time(20, 0))
    kick = datetime(2023, 8, 11, 18, 0, tzinfo=UTC)               # 20:00 en Madrid
    assert _sheet(env, {"away": 1.60}, now=kick, match=started)[1].skipped
    assert not _rows(conn)
    assert _sheet(env, {"away": 1.60}, now=kick - timedelta(minutes=5), match=started)[1].saved == 1


def test_signals_held_back_by_risk_are_saved_with_reason(env):
    conn, *_ = env
    _hide_result(conn)
    set_kill(conn, True, "pausa", BEFORE, None)
    cands, rep = _sheet(env, {"away": 1.60})
    assert not any(c.assessment.signal for c in cands)
    assert (rep.saved, rep.held_back) == (1, 1)
    row = _rows(conn)[0]
    assert "pausa" in row["held_back"] and row["stake_suggested"] == 0


def test_settlement_and_clv_match_real_result(env):
    conn, config, *_ = env
    arrive = _hide_result(conn)
    _sheet(env, {"away": 1.60})
    _sheet(env, {"under": 2.90}, market="total_goals", line=2.5, ref={"over": 1.60, "under": 2.40})
    assert paper.settle_paper(conn, config, AFTER).pending_no_data == 2
    arrive()
    assert paper.settle_paper(conn, config, AFTER).settled == 2
    assert paper.settle_paper(conn, config, AFTER).settled == 0
    df = paper.paper_frame(conn, config).set_index("selection")
    assert df.loc["away", "outcome"] == "win" and df.loc["under", "outcome"] == "loss"  # 0-3
    close = dict(conn.execute(
        "SELECT selection, odds FROM odds_snapshots JOIN matches m USING (match_id) WHERE "
        "m.match_date = '2023-08-11' AND bookmaker = 'pinnacle' AND snapshot_kind = 'closing' "
        "AND market = 'match_odds_1x2'").fetchall())
    p = devig([close["home"], close["draw"], close["away"]], "shin")[2]
    assert df.loc["away", "clv_sharp"] == pytest.approx(1.60 * p - 1)
    perf = paper.paper_performance(paper.paper_frame(conn, config), config)
    assert perf["global"].iloc[0]["ganancia (unidades)"] == pytest.approx(0.60 - 1)
    assert perf["global"].iloc[0]["concluyente (≥ mín.)"] == "NO" and len(perf["por_mercado"]) == 2


def test_wrong_date_by_one_day_still_settles_but_not_further(env):
    conn, config, _, match, _ = env
    for offset, settled in ((1, 1), (4, 0)):
        other = svc.MatchInput("E0", match.home_id, match.away_id,
                               match.match_date + timedelta(days=offset))
        assert _sheet(env, {"away": 1.60}, match=other)[1].saved == 1
        assert paper.settle_paper(conn, config, AFTER).settled == settled


def test_report_includes_paper_section(env, tmp_path):
    conn, config, *_ = env
    text = build_report(conn, config, tmp_path, "vacio", AFTER).read_text(encoding="utf-8")
    assert "Todavía no hay señales guardadas" in text
    arrive = _hide_result(conn)
    _sheet(env, {"away": 1.60})
    arrive()
    text = build_report(conn, config, tmp_path, "uno", AFTER).read_text(encoding="utf-8")
    assert "Señales en papel" in text and "1 liquidadas" in text
    assert (tmp_path / "uno" / "papel_global.csv").exists()


@pytest.mark.parametrize("dry_run", [False, True])
def test_app_saves_on_calculate_unless_dry_run(env, ingest_raw_config, tmp_path, monkeypatch, dry_run):
    from streamlit.testing.v1 import AppTest

    conn = env[0]
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(yaml.safe_dump(ingest_raw_config, allow_unicode=True), encoding="utf-8")
    monkeypatch.setenv("FOOTVALUE_CONFIG", str(cfg_file))
    app = AppTest.from_file(str(ROOT / "footvalue" / "ui" / "app.py"), default_timeout=60).run()
    next(t for t in app.toggle if t.label.startswith("Dry-run")).set_value(dry_run).run()
    app.number_input(key="sheet-match_odds_1x2-home-h").set_value(2.40)
    for sel, ref in (("home", 2.10), ("draw", 3.50), ("away", 3.70)):
        app.number_input(key=f"sheet-match_odds_1x2-{sel}-r").set_value(ref)
    app.run()
    next(b for b in app.button if b.label == "Calcular ficha").click().run()
    assert not app.exception
    assert len(_rows(conn)) == (0 if dry_run else 1)
    notices = [x.value for x in [*app.success, *app.info]]
    assert any(("Dry-run activado" if dry_run else "guardada(s) automáticamente") in n for n in notices)
    app.sidebar.radio[0].set_value("Señales en papel").run()
    assert not app.exception
    if dry_run:
        return
    next(b for b in app.button if b.label == "Guardar resultado").click().run()
    assert any("motivo" in e.value for e in app.error)
    next(t for t in app.text_input if t.label.startswith("Motivo")).set_value("prueba").run()
    next(b for b in app.button if b.label == "Guardar resultado").click().run()
    assert not app.exception and _rows(conn)[0]["outcome"] == "void"
