"""Informe de cobertura de datos por liga y temporada (validación tras la ingesta).

Muestra qué fracción de partidos tiene cada dato. No imputa nada: la política de
nulos (mediana + flag) se aplica en las vistas de features de la Fase 2.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)

_SQL = """
WITH fd AS (SELECT * FROM match_stats WHERE source = 'football_data'),
odds AS (
    SELECT match_id,
           MAX(bookmaker = 'pinnacle' AND snapshot_kind = 'closing' AND market = 'match_odds_1x2') AS pin_close,
           MAX(bookmaker = 'betfair_exchange' AND snapshot_kind = 'closing' AND market = 'match_odds_1x2') AS bfe_close,
           MAX(bookmaker IN ('market_avg','betbrain_avg') AND market = 'match_odds_1x2') AS avg_1x2,
           MAX(market = 'total_goals') AS ou25
    FROM odds_snapshots GROUP BY match_id)
SELECT c.code AS league, m.season, COUNT(*) AS matches,
       AVG(fd.home_goals_ft IS NOT NULL) AS goals,
       AVG(fd.home_shots IS NOT NULL) AS shots,
       AVG(fd.home_corners IS NOT NULL) AS corners,
       AVG(fd.home_yellow IS NOT NULL) AS cards,
       AVG(fd.home_fouls IS NOT NULL) AS fouls,
       AVG(fd.home_xg IS NOT NULL) AS xg_football_data,
       AVG(EXISTS (SELECT 1 FROM match_stats u WHERE u.match_id = m.match_id
                   AND u.source IN ('understat','manual') AND u.home_xg IS NOT NULL)) AS xg_understat,
       AVG(EXISTS (SELECT 1 FROM match_referees r WHERE r.match_id = m.match_id)) AS referee,
       AVG(m.kickoff_utc IS NOT NULL) AS kickoff_time,
       AVG(COALESCE(o.pin_close, 0)) AS pinnacle_closing,
       AVG(COALESCE(o.bfe_close, 0)) AS betfair_exchange_closing,
       AVG(COALESCE(o.avg_1x2, 0)) AS market_avg_1x2,
       AVG(COALESCE(o.ou25, 0)) AS ou25_any
FROM matches m
JOIN competitions c USING (competition_id)
LEFT JOIN fd USING (match_id)
LEFT JOIN odds o USING (match_id)
GROUP BY c.code, m.season
ORDER BY c.code, m.season
"""


def coverage_frame(conn: sqlite3.Connection) -> pd.DataFrame:
    rows = conn.execute(_SQL).fetchall()
    df = pd.DataFrame([dict(r) for r in rows])
    if df.empty:
        return df
    share_cols = [c for c in df.columns if c not in ("league", "season", "matches")]
    df[share_cols] = df[share_cols].astype(float).round(3)
    return df


def write_coverage(conn: sqlite3.Connection, reports_dir: Path) -> Path | None:
    df = coverage_frame(conn)
    if df.empty:
        log.info("Cobertura: no hay partidos cargados")
        return None
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / "ingest_coverage.csv"
    df.to_csv(path, index=False)
    by_league = df.groupby("league").agg(
        temporadas=("season", "count"), partidos=("matches", "sum"),
        corners=("corners", "mean"), tarjetas=("cards", "mean"),
        pinnacle_cierre=("pinnacle_closing", "mean"), bfe_cierre=("betfair_exchange_closing", "mean"))
    log.info("Cobertura por liga (media de temporadas):\n%s", by_league.round(2).to_string())
    log.info("Informe completo: %s", path)
    return path
