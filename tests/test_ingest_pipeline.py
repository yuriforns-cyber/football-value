"""Integración de `make ingest` con un cliente HTTP falso (sin red).

football-data: fixtures REALES recortados. Understat y API-Football: MOCK marcados.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from footvalue.ingest import review
from footvalue.ingest.parsers import football_data as fd_parser

from .conftest import (
    AF,
    FD,
    US,
    FakeClient,
    counts,
    default_prefix_routes,
    default_routes,
    fixture_bytes,
)

E0 = dict(leagues=["E0"], seasons=["2023-2024"])


def _client(**overrides) -> FakeClient:
    routes = default_routes()
    routes.update(overrides)
    return FakeClient(routes, default_prefix_routes())


def _raw_files(tmp_path: Path) -> set[str]:
    return {p.relative_to(tmp_path).as_posix() for p in (tmp_path / "data" / "raw").rglob("*")
            if p.is_file()}


# --------------------------------------------------------------- carga completa
def test_full_ingest_all_sources(ingest_config, make_pipeline):
    pipe = make_pipeline(ingest_config, _client())
    report = pipe.run(**E0)
    c = counts(pipe.conn)
    assert c["matches"] == 30 and c["teams"] == 20
    # 30 partidos x 3 casas x 10 cuotas (Pinnacle completo en este recorte)
    assert c["odds_snapshots"] == 900
    assert report.sources["football_data"].files_error == 0

    # Understat (MOCK): equipos con otro nombre resueltos por calendario
    sql = ("SELECT external_name, t.canonical_name, match_method FROM entity_map e "
           "JOIN teams t ON t.team_id = e.internal_id WHERE source = ? AND entity_type = 'team'")
    us = {r[0]: (r[1], r[2]) for r in pipe.conn.execute(sql, ("understat",))}
    assert us["Manchester United"] == ("Man United", "fixtures")
    assert us["Wolverhampton Wanderers"] == ("Wolves", "fixtures")
    assert us["Nottingham Forest"] == ("Nott'm Forest", "fixtures")
    assert us["Arsenal"] == ("Arsenal", "exact")
    assert pipe.conn.execute("SELECT COUNT(*) FROM match_stats WHERE source = 'understat' "
                             "AND home_xg IS NOT NULL").fetchone()[0] == 30
    assert c["shots"] == 5 and c["player_match_stats"] == 4

    # API-Football (MOCK): árbitros por calendario, lesiones y alineaciones
    refs = pipe.conn.execute(
        "SELECT COUNT(*) FROM match_referees a JOIN match_referees b USING (match_id) "
        "WHERE a.source = 'api_football' AND b.source = 'football_data' "
        "AND a.referee_id = b.referee_id").fetchone()[0]
    linked = pipe.conn.execute("SELECT COUNT(*) FROM match_referees WHERE source = 'api_football'"
                               ).fetchone()[0]
    assert linked > 0 and refs == linked  # mismo árbitro interno que football-data
    kinds = dict(pipe.conn.execute("SELECT kind, COUNT(*) FROM injuries_suspensions GROUP BY kind"))
    assert kinds == {"injury": 1, "suspension": 1}  # el tercero: equipo desconocido -> pendiente
    assert c["lineups"] == 5


def test_rerun_does_not_duplicate(ingest_config, make_pipeline, tmp_path):
    client = _client()
    pipe = make_pipeline(ingest_config, client)
    pipe.run(**E0)
    first, files = counts(pipe.conn), _raw_files(tmp_path)
    calls = len(client.calls)
    pipe.run(**E0)
    assert counts(pipe.conn) == first
    assert _raw_files(tmp_path) == files
    # Temporada cerrada y crudo ya descargado: la segunda ejecución no repite descargas
    assert client.count(FD) == 1 and len(client.calls) - calls <= 2  # solo warmups/planificación


def test_reparse_is_idempotent(ingest_config, make_pipeline):
    pipe = make_pipeline(ingest_config, _client())
    pipe.run(**E0)
    first = counts(pipe.conn)
    assert pipe.reparse() > 0
    pipe.run(**E0)
    assert counts(pipe.conn) == first


# --------------------------------------------------------------- reanudación
def test_resume_after_interrupt_during_download(ingest_config, make_pipeline, tmp_path):
    scope = dict(leagues=["E0", "SP2"], seasons=["2023-2024", "2016-2017"],
                 sources_=["football_data"])
    ref_cfg = ingest_config.model_copy(update={"database": ingest_config.database.model_copy(
        update={"path": tmp_path / "ref.sqlite"})})
    reference = make_pipeline(ref_cfg, _client())
    reference.run(**scope)
    expected = counts(reference.conn)
    expected_jobs = dict(reference.conn.execute("SELECT job_key, status FROM ingest_jobs"))
    assert expected["matches"] == 30 + 10 + 10  # SP2/2023-2024 no existe en el fake (404)

    calls = {"n": 0}

    def flaky(url):
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt  # Ctrl+C en mitad de la segunda descarga válida
        return default_routes()[url]

    routes = {u: flaky for u in default_routes() if u.startswith(FD)}
    pipe = make_pipeline(ingest_config, FakeClient(routes))
    with pytest.raises(KeyboardInterrupt):
        pipe.run(**scope)
    states = [r[0] for r in pipe.conn.execute("SELECT status FROM ingest_jobs")]
    assert states.count("running") == 1 and states.count("done") == 1
    assert not list(tmp_path.rglob(".tmp-*"))  # ningún fichero a medias

    resumed = make_pipeline(ingest_config, _client())
    resumed.run(**scope)
    assert counts(resumed.conn) == expected
    assert dict(resumed.conn.execute("SELECT job_key, status FROM ingest_jobs")) == expected_jobs


def test_resume_after_crash_during_parse(ingest_config, make_pipeline, monkeypatch):
    original = fd_parser.load

    def boom(*args, **kwargs):
        original(*args, **kwargs)   # escribe filas...
        raise SystemExit("corte")   # ...y el proceso muere antes del COMMIT

    monkeypatch.setattr(fd_parser, "load", boom)
    pipe = make_pipeline(ingest_config, _client())
    with pytest.raises(SystemExit):
        pipe.run(sources_=["football_data"], **E0)
    assert counts(pipe.conn)["matches"] == 0  # transacción revertida
    monkeypatch.setattr(fd_parser, "load", original)
    pipe.run(sources_=["football_data"], **E0)
    assert counts(pipe.conn)["matches"] == 30 and counts(pipe.conn)["odds_snapshots"] == 900


# --------------------------------------------------------------- caídas y fallback manual
def test_understat_down_falls_back_to_manual(ingest_config, make_pipeline, tmp_path, caplog):
    manual = tmp_path / "data" / "manual" / "understat"
    manual.mkdir(parents=True)
    (manual / "matches_E0.csv").write_text(
        "league,date,home_team,away_team,home_goals,away_goals,home_xg,away_xg\n"
        "E0,2023-08-11,Burnley,Manchester City,0,3,0.31,2.4\n"
        "E0,2023-08-12,Arsenal,Nottingham Forest,2,1,1.9,0.8\n", encoding="utf-8")
    down = fixture_bytes("understat/maintenance_REAL.html")
    pipe = make_pipeline(ingest_config, _client(**{f"{US}/": down}))
    caplog.set_level(logging.WARNING)
    report = pipe.run(sources_=["football_data", "understat"], **E0)
    assert report.sources["understat"].down
    assert "fallback manual" in caplog.text
    rows = pipe.conn.execute("SELECT home_xg FROM match_stats WHERE source = 'manual' "
                             "ORDER BY home_xg").fetchall()
    assert [r[0] for r in rows] == [0.31, 1.9]


def test_football_data_down_uses_manual_csv_same_parser(ingest_config, make_pipeline, tmp_path,
                                                        caplog):
    manual = tmp_path / "data" / "manual" / "football_data"
    manual.mkdir(parents=True)
    (manual / "E0_2023-2024.csv").write_bytes(fixture_bytes("football_data/E0_2023-2024.trim.csv"))
    pipe = make_pipeline(ingest_config, _client(**{f"{FD}/2324/E0.csv": (503, b"")}))
    caplog.set_level(logging.WARNING)
    report = pipe.run(sources_=["football_data"], **E0)
    assert report.sources["football_data"].down is False  # 1 fallo < umbral del cortacircuitos
    assert report.sources["football_data"].fetch_failed == 1
    c = counts(pipe.conn)
    assert c["matches"] == 30 and c["odds_snapshots"] == 900
    assert pipe.conn.execute("SELECT DISTINCT source FROM match_stats").fetchall()[0][0] == "manual"


def test_manual_csv_bad_name_is_rejected_not_fatal(ingest_config, make_pipeline, tmp_path):
    manual = tmp_path / "data" / "manual" / "football_data"
    manual.mkdir(parents=True)
    (manual / "premier.csv").write_bytes(b"Date,HomeTeam,AwayTeam,FTHG,FTAG\n")
    pipe = make_pipeline(ingest_config, _client())
    report = pipe.run(sources_=["football_data"], **E0)
    assert report.sources["football_data"].files_error == 1
    err = pipe.conn.execute("SELECT parse_error FROM raw_files WHERE parse_status = 'error'"
                            ).fetchone()[0]
    assert "E0_2025-2026.csv" in err


def test_transient_error_retried_permanent_not(ingest_raw_config, make_pipeline):
    from footvalue.schemas.config import AppConfig

    cfg = AppConfig.model_validate(ingest_raw_config)
    attempts = {"n": 0}

    def transient(url):
        attempts["n"] += 1
        return (503, b"") if attempts["n"] < 3 else fixture_bytes(
            "football_data/E0_2023-2024.trim.csv")

    client = FakeClient({f"{FD}/2324/E0.csv": transient, f"{FD}/1617/SP2.csv": (404, b"")})
    pipe = make_pipeline(cfg, client)
    pipe.run(sources_=["football_data"], leagues=["E0", "SP2"], seasons=["2023-2024", "2016-2017"])
    jobs = {r["job_key"]: r for r in pipe.conn.execute("SELECT * FROM ingest_jobs")}
    assert jobs["E0/2023-2024"]["status"] == "done" and jobs["E0/2023-2024"]["attempts"] == 2
    assert jobs["SP2/2016-2017"]["status"] == "failed"
    assert jobs["SP2/2016-2017"]["permanent_failure"] == 1 and jobs["SP2/2016-2017"]["attempts"] == 1
    assert pipe.queue.recover("football_data") == (0, 0)  # el 404 no se reintenta solo


def test_circuit_breaker_stops_dead_source(ingest_config, make_pipeline):
    client = FakeClient({}, {FD: (500, b"")})
    pipe = make_pipeline(ingest_config, client)
    report = pipe.run(sources_=["football_data"],
                      seasons=["2016-2017", "2017-2018", "2018-2019", "2019-2020"], leagues=["E0"])
    assert report.sources["football_data"].down
    max_attempts = ingest_config.http.retry.max_attempts
    breaker = ingest_config.http.circuit_breaker_failures
    assert client.count(FD) == max_attempts * breaker  # no sigue golpeando la fuente


# --------------------------------------------------------------- API-Football
def test_api_football_without_key_is_skipped(ingest_config, make_pipeline, monkeypatch, caplog):
    pipe = make_pipeline(ingest_config, _client())
    monkeypatch.delenv("API_FOOTBALL_KEY")
    monkeypatch.setattr("footvalue.settings.load_dotenv", lambda **_: None)
    caplog.set_level(logging.WARNING)
    report = pipe.run(sources_=["football_data", "api_football"], **E0)
    assert "API_FOOTBALL_KEY" in report.sources["api_football"].skipped
    assert pipe.client_factory("x").count(AF) == 0
    assert "fallback manual" in caplog.text


def test_api_football_daily_budget(ingest_raw_config, make_pipeline, caplog):
    from footvalue.schemas.config import AppConfig

    ingest_raw_config["sources"]["api_football"]["daily_request_limit"] = 1
    cfg = AppConfig.model_validate(ingest_raw_config)
    client = _client()
    pipe = make_pipeline(cfg, client)
    caplog.set_level(logging.WARNING)
    report = pipe.run(sources_=["football_data", "api_football"], **E0)
    assert client.count(AF) == 1
    assert report.sources["api_football"].budget_exhausted
    assert "Límite diario" in caplog.text
    assert pipe.conn.execute("SELECT requests FROM api_usage").fetchone()[0] == 1
    sent = [h for url, h in client.calls if url.startswith(AF)][0]
    assert sent == {"x-apisports-key": "clave-de-test"}


# --------------------------------------------------------------- cola de revisión
def test_review_queue_confirm_and_reparse(ingest_config, make_pipeline, tmp_path):
    manual = tmp_path / "data" / "manual" / "api_football"
    manual.mkdir(parents=True)
    (manual / "injuries_E0.csv").write_text(
        "league,team,player,kind,reason,start_date\n"
        "E0,Manchester Utd FC,Jugador Manual,injury,Rodilla,2023-08-20\n", encoding="utf-8")
    pipe = make_pipeline(ingest_config, _client())
    pipe.run(sources_=["football_data", "api_football"], **E0)
    queue = review.pending(pipe.conn)
    entry = next(r for r in queue if r["external_name"] == "Manchester Utd FC")
    assert entry["suggested_name"] == "Man United"
    assert counts(pipe.conn)["injuries_suspensions"] == 2  # la manual queda pendiente
    assert review.confirm(pipe.conn, entry["entity_map_id"], entry["suggested_id"]) >= 1
    pipe.run(sources_=["football_data", "api_football"], **E0)
    assert counts(pipe.conn)["injuries_suspensions"] == 3
