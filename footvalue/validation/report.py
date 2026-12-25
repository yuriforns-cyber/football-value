"""Ejecuta la validación histórica, la guarda y la vuelve a leer para la app."""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime
from pathlib import Path

from footvalue.ingest.clock import iso
from footvalue.schemas.config import AppConfig
from footvalue.settings import config_version
from footvalue.validation import history, houses

log = logging.getLogger(__name__)

FILE_NAME = "validation.json"
METHOD_LABEL = {"propio": "Solo tu modelo", "pinnacle": "Escáner (Pinnacle)",
                "mercado": "Ficha (media del mercado)"}
LEVEL_LABEL = {"rentable": "Rentable", "prometedor": "Prometedor", "sin_demostrar": "Sin demostrar",
               "insuficiente": "Insuficiente", "sin_datos": "Sin datos", "pierde": "Pierde"}


def house_label(house: str, config: AppConfig) -> str:
    if house == history.BEST:
        return "Mejor cuota del mercado"
    if house == history.AVERAGE:
        return "Cuota media del mercado"
    known = config.validation.houses.get(house)
    return known.name if known else house


def path(config: AppConfig) -> Path:
    return config.paths.models_dir / FILE_NAME


def run(conn: sqlite3.Connection, config: AppConfig, run_id: str, now: datetime) -> dict:
    houses.load_houses(conn, config, now)
    backtest = history.latest_backtest(config)
    result, bets = history.build(conn, config, backtest)
    result = {"created_at": iso(now), "run_id": run_id, "config_version": config_version(config),
              **result}
    out = config.paths.reports_dir / "validation" / run_id
    out.mkdir(parents=True, exist_ok=True)
    bets.to_csv(out / "apuestas_simuladas.csv.gz", index=False)
    text = json.dumps(result, ensure_ascii=False, default=float)
    (out / FILE_NAME).write_text(text, encoding="utf-8")
    target = path(config)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(target)
    log.info("Validación guardada en %s", target)
    return result


def load(config: AppConfig) -> dict | None:
    target = path(config)
    return json.loads(target.read_text(encoding="utf-8")) if target.exists() else None
