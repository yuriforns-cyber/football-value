"""Configuración de logging a consola y fichero según config.yaml."""

from __future__ import annotations

import logging
from pathlib import Path

from footvalue.schemas.config import AppConfig


def setup_logging(config: AppConfig, base_dir: Path | None = None) -> None:
    base = base_dir or Path.cwd()
    log_file = config.logging.file if config.logging.file.is_absolute() else base / config.logging.file
    log_file.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(config.logging.format)
    root = logging.getLogger()
    root.setLevel(config.logging.level)
    for handler in list(root.handlers):
        root.removeHandler(handler)
    for handler in (logging.StreamHandler(), logging.FileHandler(log_file, encoding="utf-8")):
        handler.setFormatter(formatter)
        root.addHandler(handler)
