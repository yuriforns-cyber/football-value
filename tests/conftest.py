from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from footvalue.db.connection import connect
from footvalue.db.migrate import migrate
from footvalue.schemas.config import AppConfig

ROOT = Path(__file__).resolve().parents[1]
CONFIG_FILE = ROOT / "config.yaml"


@pytest.fixture
def raw_config() -> dict:
    with CONFIG_FILE.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    # Calibración fija de prueba: el resultado no puede depender de data/models, que es
    # local, cambia con cada backtest y no existe en un clon nuevo (ni en GitHub).
    data["paths"]["models_dir"] = str(ROOT / "tests" / "fixtures" / "models")
    return data


@pytest.fixture
def config(raw_config: dict) -> AppConfig:
    return AppConfig.model_validate(raw_config)


@pytest.fixture
def tmp_config(raw_config: dict, tmp_path: Path) -> AppConfig:
    data = copy.deepcopy(raw_config)
    data["database"]["path"] = str(tmp_path / "test.sqlite")
    return AppConfig.model_validate(data)


@pytest.fixture
def db(tmp_config: AppConfig):
    conn = connect(tmp_config.database)
    migrate(conn)
    yield conn
    conn.close()


# --------------------------------------------------------------- ingesta (Fase 1)
from datetime import UTC, datetime  # noqa: E402

from footvalue.ingest.http import FetchError, HttpResponse  # noqa: E402
from footvalue.ingest.pipeline import IngestPipeline  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
FD = "https://football-data.co.uk/mmz4281"
US = "https://understat.com"
AF = "https://v3.football.api-sports.io"
EMPTY_US_MATCH = b'{"shots": {"h": [], "a": []}, "rosters": {"h": {}, "a": {}}}'
EMPTY_AF = b'{"errors": [], "paging": {"current": 1, "total": 1}, "response": []}'


def fixture_bytes(rel: str) -> bytes:
    return (FIXTURES / rel).read_bytes()


class FixedClock:
    def __init__(self, now: datetime | None = None) -> None:
        self.now = now or datetime(2026, 12, 18, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


class FakeClient:
    """Sirve respuestas por URL. Un valor puede ser bytes, (status, bytes), una
    excepción o un callable(url) -> cualquiera de los anteriores."""

    def __init__(self, routes: dict | None = None, prefix_routes: dict | None = None) -> None:
        self.routes = dict(routes or {})
        self.prefix_routes = dict(prefix_routes or {})
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, *, headers, timeout):
        self.calls.append((url, dict(headers or {})))
        value = self.routes.get(url)
        if value is None:
            value = next((v for p, v in self.prefix_routes.items() if url.startswith(p)), (404, b""))
        if callable(value) and not isinstance(value, type):
            value = value(url)
        if isinstance(value, BaseException):
            raise value
        status, body = value if isinstance(value, tuple) else (200, value)
        return HttpResponse(status, body, url, {"Content-Type": "application/octet-stream"})

    def count(self, prefix: str) -> int:
        return sum(1 for url, _ in self.calls if url.startswith(prefix))


def default_routes() -> dict:
    return {
        f"{FD}/2324/E0.csv": fixture_bytes("football_data/E0_2023-2024.trim.csv"),
        f"{FD}/1617/SP2.csv": fixture_bytes("football_data/SP2_2016-2017.trim.csv"),
        f"{FD}/1617/E0.csv": fixture_bytes("football_data/E0_2016-2017.trim.csv"),
        f"{US}/": b"<html><body>Understat OK</body></html>",
        f"{US}/getLeagueData/EPL/2023": fixture_bytes("understat/league_E0_2023_MOCK.json"),
        f"{US}/getMatchData/22009": fixture_bytes("understat/match_22009_MOCK.json"),
        f"{AF}/fixtures?league=39&season=2023": fixture_bytes("api_football/fixtures_E0_2023_MOCK.json"),
        f"{AF}/injuries?league=39&season=2023": fixture_bytes("api_football/injuries_E0_2023_MOCK.json"),
        f"{AF}/fixtures/lineups?fixture=1035009": fixture_bytes("api_football/lineups_1035009_MOCK.json"),
    }


def default_prefix_routes() -> dict:
    return {f"{US}/getMatchData/": EMPTY_US_MATCH, f"{AF}/fixtures/lineups": EMPTY_AF,
            f"{AF}/fixtures/events": EMPTY_AF}


@pytest.fixture
def ingest_raw_config(raw_config: dict, tmp_path: Path) -> dict:
    data = copy.deepcopy(raw_config)
    for key in ("data_dir", "raw_dir", "manual_dir", "logs_dir", "reports_dir"):
        data["paths"][key] = str(tmp_path / data["paths"][key])
    data["database"]["path"] = str(tmp_path / "data" / "test.sqlite")
    data["logging"]["file"] = str(tmp_path / "logs" / "test.log")
    for lg in data["leagues"]:
        if lg["code"] == "E0":
            lg["api_football_id"] = 39
    data["sources"]["api_football"]["lineups_days_back"] = 5000
    # los tests ejercitan el código de API-Football aunque la fuente esté desactivada en uso real
    data["sources"]["api_football"]["enabled"] = True
    return data


@pytest.fixture
def ingest_config(ingest_raw_config: dict) -> AppConfig:
    return AppConfig.model_validate(ingest_raw_config)


@pytest.fixture
def make_pipeline(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("API_FOOTBALL_KEY", "clave-de-test")
    conns = []

    def factory(config: AppConfig, client: FakeClient, clock: FixedClock | None = None):
        conn = connect(config.database)
        migrate(conn)
        conns.append(conn)
        return IngestPipeline(config, conn, client_factory=lambda _s: client, base_dir=tmp_path,
                              clock=clock or FixedClock(), sleep=lambda _s: None,
                              monotonic=lambda: 0.0)

    yield factory
    for c in conns:
        c.close()


def counts(conn) -> dict[str, int]:
    from footvalue.ingest.pipeline import table_counts

    return table_counts(conn)


__all__ = ["FakeClient", "FetchError"]


def _client_for_tests() -> FakeClient:
    return FakeClient(default_routes(), default_prefix_routes())
