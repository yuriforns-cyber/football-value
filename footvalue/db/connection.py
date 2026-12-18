"""Conexiones SQLite con los PRAGMA definidos en config.yaml."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from footvalue.schemas.config import DatabaseConfig


def db_path(config: DatabaseConfig, base_dir: Path | None = None) -> Path:
    base = base_dir or Path.cwd()
    return config.path if config.path.is_absolute() else base / config.path


def connect(config: DatabaseConfig, base_dir: Path | None = None) -> sqlite3.Connection:
    path = db_path(config, base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    # isolation_level=None: las transacciones se abren y cierran de forma explícita.
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA journal_mode = {config.journal_mode}")
    conn.execute(f"PRAGMA foreign_keys = {'ON' if config.foreign_keys else 'OFF'}")
    return conn
