"""Tipos comunes de los parsers. Un parser lee bytes de data/raw y escribe filas
canónicas validadas; nunca hace red."""

from __future__ import annotations

import csv
import io
import logging
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime

from footvalue.ingest.entities import EntityResolver
from footvalue.schemas.config import AppConfig

log = logging.getLogger(__name__)


class ParseError(Exception):
    """El fichero no se puede cargar (formato, validación masiva...). Se revierte entero."""


@dataclass
class LoadContext:
    conn: sqlite3.Connection
    config: AppConfig
    resolver: EntityResolver
    source: str  # valor de la columna `source` en las filas escritas
    fetched_at: datetime
    competition_ids: dict[str, int]


@dataclass
class LoadStats:
    counts: Counter = field(default_factory=Counter)
    issues: list[str] = field(default_factory=list)

    def add(self, key: str, n: int = 1) -> None:
        self.counts[key] += n

    def issue(self, message: str, limit: int = 20) -> None:
        self.counts["issues"] += 1
        if len(self.issues) < limit:
            self.issues.append(message)

    def merge(self, other: LoadStats) -> None:
        self.counts.update(other.counts)
        self.issues.extend(other.issues[: max(0, 20 - len(self.issues))])


def decode_text(content: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ParseError("no se pudo decodificar el fichero")  # pragma: no cover (latin-1 no falla)


def read_csv_dicts(content: bytes, required: set[str]) -> list[dict[str, str]]:
    """CSV -> lista de dicts con cabeceras sin espacios; valida columnas requeridas."""
    reader = csv.reader(io.StringIO(decode_text(content)))
    try:
        header = [h.strip() for h in next(reader)]
    except StopIteration as exc:
        raise ParseError("CSV vacío") from exc
    missing = required - set(header)
    if missing:
        raise ParseError(f"faltan columnas obligatorias: {sorted(missing)}")
    rows = []
    for values in reader:
        if not any(v.strip() for v in values):
            continue
        rows.append({h: (values[i].strip() if i < len(values) else "")
                     for i, h in enumerate(header) if h})
    return rows


def parse_int(value: str | None) -> int | None:
    if value is None or str(value).strip() == "":
        return None
    number = float(value)
    if not number.is_integer():
        raise ValueError(f"no es entero: {value}")
    return int(number)


def parse_float(value: str | float | None) -> float | None:
    if value is None or str(value).strip() == "":
        return None
    return float(value)


def parse_day(value: str) -> date:
    """Fechas 'AAAA-MM-DD' (o con hora) de los CSV manuales y fuentes JSON."""
    return date.fromisoformat(str(value).strip()[:10])


def check_invalid_share(stats: LoadStats, total: int, max_share: float, what: str) -> None:
    invalid = stats.counts["rows_invalid"]
    if total and invalid / total > max_share:
        raise ParseError(f"{what}: {invalid}/{total} filas inválidas "
                         f"(> {max_share:.0%}); se rechaza el fichero. Ejemplos: {stats.issues[:3]}")
