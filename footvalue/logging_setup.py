"""Logging: texto legible (consola y fichero) + JSON estructurado (una línea por evento).

Cada línea JSON lleva run_id, versión de modelo y versión de config, para poder
reproducir cualquier salida pasada junto con el snapshot de config (tabla
config_snapshots) y el registro de la ejecución (tabla runs).
"""

from __future__ import annotations

import json
import logging
import secrets
from datetime import UTC, datetime
from pathlib import Path

from footvalue.schemas.config import AppConfig


class _ContextFilter(logging.Filter):
    def __init__(self, run_id: str, model_version: str, config_version: str) -> None:
        super().__init__()
        self.ctx = {"run_id": run_id, "model_version": model_version,
                    "config_version": config_version}

    def filter(self, record: logging.LogRecord) -> bool:
        for key, value in self.ctx.items():
            setattr(record, key, value)
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname, "logger": record.name, "msg": record.getMessage(),
            "run_id": getattr(record, "run_id", None),
            "model_version": getattr(record, "model_version", None),
            "config_version": getattr(record, "config_version", None),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def new_run_id(now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    return f"{now.strftime('%Y%m%dT%H%M%SZ')}_{secrets.token_hex(3)}"


def setup_logging(config: AppConfig, base_dir: Path | None = None,
                  run_id: str | None = None) -> str:
    from footvalue.settings import config_version

    base = base_dir or Path.cwd()

    def resolve(p: Path) -> Path:
        path = p if p.is_absolute() else base / p
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    run_id = run_id or new_run_id()
    ctx = _ContextFilter(run_id, config.model.version, config_version(config))
    text = logging.Formatter(config.logging.format)
    root = logging.getLogger()
    root.setLevel(config.logging.level)
    for handler in list(root.handlers):
        root.removeHandler(handler)
    handlers = [(logging.StreamHandler(), text),
                (logging.FileHandler(resolve(config.logging.file), encoding="utf-8"), text),
                (logging.FileHandler(resolve(config.logging.json_file), encoding="utf-8"),
                 JsonFormatter())]
    for handler, fmt in handlers:
        handler.setFormatter(fmt)
        handler.addFilter(ctx)
        root.addHandler(handler)
    return run_id
