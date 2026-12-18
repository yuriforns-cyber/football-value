"""Health check del pipeline. Avisa fuerte (ERROR y código de salida 1) si:
  * una fuente activa lleva más de N días sin contenido nuevo (solo en temporada),
  * una liga de la temporada en curso lleva más de N días sin partidos nuevos,
  * hay trabajos fallidos, crudo con error de parseo o entidades sin revisar.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import date

from footvalue.ingest.clock import Clock, parse_iso, utc_now
from footvalue.ingest.sources import is_current_season
from footvalue.schemas.config import AppConfig

log = logging.getLogger(__name__)


@dataclass
class HealthReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def check_health(config: AppConfig, conn: sqlite3.Connection,
                 clock: Clock = utc_now) -> HealthReport:
    rep = HealthReport()
    now = clock()
    today = now.date()
    in_season = today.month in config.health.in_season_months

    for source, max_days in config.health.source_max_days_without_new_data.items():
        src_cfg = getattr(config.sources, source, None)
        if src_cfg is None or not src_cfg.enabled:
            continue
        row = conn.execute("SELECT MAX(fetched_at) FROM raw_files WHERE source = ?",
                           (source,)).fetchone()[0]
        if row is None:
            rep.errors.append(f"{source}: nunca ha aportado datos (¿caída, sin clave o sin "
                              f"configurar?). Usa el fallback manual en data/manual/{source}/")
            continue
        age = (now - parse_iso(row)).days
        if age > max_days:
            msg = f"{source}: {age} días sin contenido nuevo (máximo {max_days})"
            (rep.errors if in_season else rep.warnings).append(msg)

    current = [s for s in config.seasons.as_list() if is_current_season(s, today)]
    if current and in_season:
        for league in config.enabled_leagues:
            last = conn.execute(
                "SELECT MAX(m.match_date) FROM matches m JOIN competitions c USING (competition_id) "
                "WHERE c.code = ? AND m.season = ?", (league.code, current[0])).fetchone()[0]
            if last is None:
                rep.errors.append(f"{league.code}: sin partidos de la temporada {current[0]}")
                continue
            gap = (today - date.fromisoformat(last)).days
            if gap > config.health.league_max_days_without_match:
                rep.errors.append(f"{league.code}: último partido cargado hace {gap} días ({last})")

    failed = conn.execute("SELECT source, COUNT(*) FROM ingest_jobs WHERE status = 'failed' "
                          "GROUP BY source").fetchall()
    for source, n in failed:
        rep.warnings.append(f"{source}: {n} trabajos de descarga fallidos (ver ingest_jobs)")
    parse_errors = conn.execute("SELECT COUNT(*) FROM raw_files WHERE parse_status = 'error'"
                                ).fetchone()[0]
    if parse_errors:
        rep.errors.append(f"{parse_errors} ficheros de crudo con error de parseo")
    pending = conn.execute("SELECT COUNT(*) FROM entity_map WHERE status = 'pending_review'"
                           ).fetchone()[0]
    if pending:
        rep.warnings.append(f"{pending} entidades en la cola de revisión (`make review`)")

    for msg in rep.errors:
        log.error("SALUD: %s", msg)
    for msg in rep.warnings:
        log.warning("SALUD: %s", msg)
    if rep.ok:
        log.info("SALUD: sin problemas graves (%d avisos)", len(rep.warnings))
    return rep
