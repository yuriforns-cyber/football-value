"""Trazabilidad por ejecución: snapshot de config (por config_version) y registro del run."""

from __future__ import annotations

import sqlite3

import yaml

from footvalue.ingest.clock import iso, utc_now
from footvalue.schemas.config import AppConfig
from footvalue.settings import config_version


def register_run(conn: sqlite3.Connection, config: AppConfig, run_id: str, command: str) -> str:
    version = config_version(config)
    conn.execute(
        "INSERT INTO config_snapshots (config_version, config_yaml, created_at) VALUES (?, ?, ?) "
        "ON CONFLICT (config_version) DO NOTHING",
        (version, yaml.safe_dump(config.model_dump(mode="json"), allow_unicode=True,
                                 sort_keys=False), iso(utc_now())))
    conn.execute("INSERT INTO runs (run_id, command, started_at, config_version, model_version) "
                 "VALUES (?, ?, ?, ?, ?) ON CONFLICT (run_id) DO NOTHING",
                 (run_id, command, iso(utc_now()), version, config.model.version))
    return version
