"""Fase 4 (aceptación): flujo manual de punta a punta que escribe en decisions y
odds_snapshots. Datos: fixture REAL recortado de football-data (E0 2023-24)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pandas as pd
import pytest

from footvalue.models.dataset import load_dataset
from footvalue.models.production import fit_league, price_match
from footvalue.ui import service as svc
from footvalue.valuation.ledger import ledger_state

from .conftest import _client_for_tests

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


@pytest.fixture
def loaded(ingest_config, make_pipeline):
    pipe = make_pipeline(ingest_config, _client_for_tests())
    pipe.run(sources_=["football_data"], leagues=["E0"], seasons=["2023-2024"])
    conn = pipe.conn
    ids = dict(conn.execute("SELECT canonical_name, team_id FROM teams").fetchall())
    models = fit_league(load_dataset(conn, ["E0"]), "E0", pd.Timestamp("2024-01-01"), ingest_config)
    match = svc.MatchInput("E0", ids["Arsenal"], ids["Chelsea"], date(2027, 1, 10))
    return conn, ingest_config, models, match


def _odds():
    return [svc.OddsInput("match_odds_1x2", None, {"home": 2.40, "draw": 3.4, "away": 3.1},
                          {"home": 2.10, "draw": 3.50, "away": 3.70}),
            svc.OddsInput("total_goals", 2.5, {"over": 1.90}, {})]


def _count(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_production_prices_are_coherent(loaded):
    conn, config, models, match = loaded
    prices = price_match(models, match.home_id, match.away_id, config)
    one = {p.selection: p.p_model for p in prices if p.market == "match_odds_1x2"}
    assert sum(one.values()) == pytest.approx(1.0)
    ou = {p.selection: p.p_model for p in prices if p.market == "total_goals"}
    assert ou["over"] + ou["under"] == pytest.approx(1.0)
    assert all(len(p.contributions) <= config.ui.top_features for p in prices)
    assert len(models.dataset_hash) == 64


def test_candidates_sorted_with_semaphore_and_top_features(loaded):
    conn, config, models, match = loaded
    cands = svc.build_candidates(models, match, _odds(), config, conn, NOW, "winamax")
    assert [c.ev_shrunk for c in cands] == sorted((c.ev_shrunk for c in cands), reverse=True)
    home = next(c for c in cands if c.market == "match_odds_1x2" and c.selection == "home")
    assert home.p_final == pytest.approx(home.p_sharp)          # w = 1 si no hay blend_weights...
    assert home.semaphore in ("verde", "ámbar", "rojo") and home.contributions
    over = next(c for c in cands if c.market == "total_goals")
    assert over.p_sharp is None and over.semaphore == "rojo"   # sin referencia en mercado sharp
    assert _count(conn, "decisions") == 0                      # construir la ficha no escribe


def test_end_to_end_accept_and_reject_write_decisions_and_odds(loaded):
    conn, config, models, match = loaded
    cands = svc.build_candidates(models, match, _odds(), config, conn, NOW, "winamax")
    home = next(c for c in cands if c.selection == "home")
    draw = next(c for c in cands if c.selection == "draw")
    n_odds = _count(conn, "odds_snapshots")

    acc = svc.record_decision(conn, config, models, match, home, action="accepted", now=NOW,
                              bookmaker="winamax", stake_real=20.0)
    rej = svc.record_decision(conn, config, models, match, draw, action="rejected", now=NOW,
                              bookmaker="winamax", reject_template="La cuota ya se ha movido",
                              reject_text="bajó a 3,2")
    assert _count(conn, "decisions") == 2
    # cuota de la casa + 3 de referencia por decisión (la referencia se comparte: misma clave)
    assert _count(conn, "odds_snapshots") == n_odds + 1 + 3 + 1
    d = conn.execute("SELECT * FROM decisions WHERE decision_id = ?", (acc.decision_id,)).fetchone()
    assert d["action"] == "accepted" and d["stake_real"] == 20.0 and d["odds_offered"] == 2.40
    r = conn.execute("SELECT * FROM decisions WHERE decision_id = ?", (rej.decision_id,)).fetchone()
    assert r["reject_reason"] == "[La cuota ya se ha movido] bajó a 3,2" and r["stake_real"] is None
    mo = conn.execute("SELECT * FROM model_outputs WHERE output_id = ?", (d["output_id"],)).fetchone()
    assert mo["dataset_hash"] == models.dataset_hash and mo["top_features_json"]
    snap = conn.execute("SELECT * FROM odds_snapshots WHERE snapshot_id = ?", (d["snapshot_id"],)).fetchone()
    assert snap["bookmaker"] == "winamax" and snap["source"] == "ui" and snap["snapshot_kind"] == "manual"
    m = conn.execute("SELECT * FROM matches WHERE match_id = ?", (mo["match_id"],)).fetchone()
    assert m["source"] == "ui" and m["match_date"] == "2027-01-10"
    # el mismo partido se reutiliza: no se duplica
    assert _count(conn, "matches") == 31

    # registrar stake real y liquidar -> el bankroll cambia
    svc.set_stake_real(conn, acc.decision_id, 25.0)
    svc.settle(conn, acc.decision_id, "win", NOW)
    st = ledger_state(conn, config, NOW)
    assert st.bankroll == pytest.approx(config.bankroll.initial + 25.0 * 1.40)
    hist = svc.history(conn)
    assert len(hist) == 2 and set(hist["acción"]) == {"accepted", "rejected"}


def test_dry_run_writes_nothing(loaded):
    conn, config, models, match = loaded
    cands = svc.build_candidates(models, match, _odds(), config, conn, NOW, "winamax")
    before = {t: _count(conn, t) for t in ("decisions", "odds_snapshots", "model_outputs", "matches",
                                          "risk_events")}
    res = svc.record_decision(conn, config, models, match, cands[0], action="accepted", now=NOW,
                              bookmaker="winamax", dry_run=True)
    assert res.dry_run and res.decision_id is None
    assert {t: _count(conn, t) for t in before} == before


def test_reject_requires_reason_and_stake_rules(loaded):
    conn, config, models, match = loaded
    cands = svc.build_candidates(models, match, _odds(), config, conn, NOW, "winamax")
    with pytest.raises(ValueError, match="motivo"):
        svc.record_decision(conn, config, models, match, cands[0], action="rejected", now=NOW,
                            bookmaker="winamax")
    rej = svc.record_decision(conn, config, models, match, cands[0], action="rejected", now=NOW,
                              bookmaker="winamax", reject_template="Otro")
    with pytest.raises(ValueError, match="aceptadas"):
        svc.set_stake_real(conn, rej.decision_id, 10.0)
    with pytest.raises(ValueError):
        svc.build_candidates(models, match, [svc.OddsInput("match_odds_1x2", None, {"home": 2.0},
                                                           {"home": 2.0})], config, conn, NOW, "winamax")


def test_sheet_export(loaded):
    conn, config, models, match = loaded
    frame = svc.sheet_frame(svc.build_candidates(models, match, _odds(), config, conn, NOW, "winamax"))
    for col in ("cuota casa", "cuota justa", "EV", "EV encogido", "stake €", "semáforo", "señal"):
        assert col in frame.columns
    assert frame.to_csv(index=False)


def test_streamlit_app_renders_all_pages(loaded, ingest_raw_config, tmp_path, monkeypatch):
    """La app arranca y las tres páginas se renderizan sin excepciones."""
    import yaml
    from streamlit.testing.v1 import AppTest

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(yaml.safe_dump(ingest_raw_config, allow_unicode=True), encoding="utf-8")
    monkeypatch.setenv("FOOTVALUE_CONFIG", str(cfg_file))
    from .conftest import ROOT

    app = AppTest.from_file(str(ROOT / "footvalue" / "ui" / "app.py"), default_timeout=60).run()
    assert not app.exception
    assert any("Ficha de partido" in h.value for h in app.header)
    for page in ("Historial", "Evaluación", "Riesgo"):
        app.sidebar.radio[0].set_value(page).run()
        assert not app.exception


def test_streamlit_manual_flow_end_to_end(loaded, ingest_raw_config, ingest_config, tmp_path,
                                          monkeypatch):
    """Como un usuario: cuotas -> «Calcular ficha» -> «Aceptar» / «Rechazar» -> se escribe en
    decisions y odds_snapshots de la base configurada."""
    import yaml
    from streamlit.testing.v1 import AppTest

    from footvalue.db.connection import connect

    from .conftest import ROOT

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(yaml.safe_dump(ingest_raw_config, allow_unicode=True), encoding="utf-8")
    monkeypatch.setenv("FOOTVALUE_CONFIG", str(cfg_file))
    app = AppTest.from_file(str(ROOT / "footvalue" / "ui" / "app.py"), default_timeout=60).run()
    for sel, house, ref in (("home", 2.40, 2.10), ("draw", 3.40, 3.50), ("away", 3.10, 3.70)):
        app.number_input(key=f"sheet-match_odds_1x2-{sel}-h").set_value(house)
        app.number_input(key=f"sheet-match_odds_1x2-{sel}-r").set_value(ref)
    app.run()  # en el navegador cada cambio provoca una recarga que habilita el botón
    next(b for b in app.button if b.label == "Calcular ficha").click().run()
    assert not app.exception
    assert app.dataframe, "la ficha debe mostrar la tabla de candidatas"
    app.button(key="acc-0").click().run()
    assert not app.exception and any("registrada" in s.value for s in app.success)
    app.button(key="rej-1").click().run()
    assert not app.exception

    conn = connect(ingest_config.database)
    rows = conn.execute("SELECT d.action, d.reject_reason, o.bookmaker, o.source FROM decisions d "
                        "JOIN odds_snapshots o USING (snapshot_id) ORDER BY d.decision_id").fetchall()
    conn.close()
    assert [r["action"] for r in rows] == ["accepted", "rejected"]
    assert rows[1]["reject_reason"].startswith("[") and all(r["source"] == "ui" for r in rows)


def test_streamlit_stake_real_follows_recalculation(loaded, ingest_raw_config, tmp_path, monkeypatch):
    """Al recalcular la ficha, «Stake real» y el motivo de rechazo no heredan los de la anterior."""
    import yaml
    from streamlit.testing.v1 import AppTest

    from .conftest import ROOT

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(yaml.safe_dump(ingest_raw_config, allow_unicode=True), encoding="utf-8")
    monkeypatch.setenv("FOOTVALUE_CONFIG", str(cfg_file))
    app = AppTest.from_file(str(ROOT / "footvalue" / "ui" / "app.py"), default_timeout=60).run()

    def sheet(house: float) -> tuple[float, float]:
        app.number_input(key="sheet-match_odds_1x2-home-h").set_value(house)
        for sel, ref in (("home", 2.10), ("draw", 3.50), ("away", 3.70)):
            app.number_input(key=f"sheet-match_odds_1x2-{sel}-r").set_value(ref)
        app.run()
        next(b for b in app.button if b.label == "Calcular ficha").click().run()
        assert not app.exception
        suggested = next(m for m in app.metric if m.label == "Stake sugerido").value
        real = next(n for n in app.number_input if n.label == "Stake real (€)").value
        return float(suggested.split()[0]), real

    first, real = sheet(2.25)
    assert real == first > 0
    next(t for t in app.text_input if t.label == "Detalle (opcional)").set_value("nota vieja").run()
    second, real = sheet(2.35)
    assert second > first and real == second
    assert next(t for t in app.text_input if t.label == "Detalle (opcional)").value == ""


def test_streamlit_dry_run_survives_page_change(loaded, ingest_raw_config, tmp_path, monkeypatch):
    """Ir a otra página y volver no apaga el Dry-run (se guardaría una apuesta de práctica)."""
    import yaml
    from streamlit.testing.v1 import AppTest

    from .conftest import ROOT

    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(yaml.safe_dump(ingest_raw_config, allow_unicode=True), encoding="utf-8")
    monkeypatch.setenv("FOOTVALUE_CONFIG", str(cfg_file))
    app = AppTest.from_file(str(ROOT / "footvalue" / "ui" / "app.py"), default_timeout=60).run()

    def dry_run():
        return next(t for t in app.toggle if t.label.startswith("Dry-run"))

    assert dry_run().value is False
    for wanted in (True, False):
        dry_run().set_value(wanted).run()
        app.sidebar.radio[0].set_value("Historial").run()
        app.sidebar.radio[0].set_value("Ficha de partido").run()
        assert not app.exception and dry_run().value is wanted
