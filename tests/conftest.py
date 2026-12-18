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
        return yaml.safe_load(fh)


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
