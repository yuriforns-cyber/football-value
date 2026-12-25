"""Cuotas históricas de cada casa, leídas de los ficheros de football-data ya descargados.

No descarga nada. Copia las cuotas tal cual a `house_odds` y nunca las cambia: si un fichero
más nuevo trae otra cuota para el mismo partido, se conserva la primera. Los ficheros se
leen del más antiguo al más reciente y cada uno una sola vez por conjunto de casas.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from footvalue.ingest.clock import iso
from footvalue.ingest.entities import external_key
from footvalue.ingest.parsers import football_data as fd
from footvalue.ingest.raw_store import RawStore
from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import Selection

log = logging.getLogger(__name__)

COLUMNS = {Selection.HOME: "odds_home", Selection.DRAW: "odds_draw", Selection.AWAY: "odds_away",
           Selection.OVER: "odds_over", Selection.UNDER: "odds_under"}


@dataclass
class HousesReport:
    files: int = 0
    rows: int = 0
    unmatched: int = 0
    missing_files: int = 0


def _columns_hash(config: AppConfig) -> str:
    spec = {k: [h.h2h, h.totals] for k, h in sorted(config.validation.houses.items())}
    return hashlib.sha256(json.dumps(spec).encode()).hexdigest()[:16]


def load_houses(conn: sqlite3.Connection, config: AppConfig, now: datetime) -> HousesReport:
    rep, digest = HousesReport(), _columns_hash(config)
    store = RawStore(conn, config.paths.raw_dir)
    files = conn.execute(
        "SELECT r.raw_file_id, r.name, r.path, r.sha256, r.context_json FROM raw_files r "
        "LEFT JOIN house_odds_files f ON f.raw_file_id = r.raw_file_id AND f.columns_hash = ? "
        "WHERE r.source = 'football_data' AND r.parse_status = 'parsed' AND f.raw_file_id IS NULL "
        "ORDER BY r.fetched_at, r.raw_file_id", (digest,)).fetchall()
    if not files:
        return rep
    teams = {r["external_key"]: r["internal_id"] for r in conn.execute(
        "SELECT external_key, internal_id FROM entity_map WHERE source = 'football_data' "
        "AND entity_type = 'team' AND status IN ('auto', 'confirmed')")}
    competitions = dict(conn.execute("SELECT code, competition_id FROM competitions").fetchall())
    for file in files:
        context = json.loads(file["context_json"] or "{}")
        league, season = context.get("league"), context.get("season")
        if context.get("kind") != "fd_season" or league not in competitions:
            continue
        try:
            content = store.read(file["path"], file["sha256"])
        except FileNotFoundError:
            rep.missing_files += 1
            log.warning("Cuotas por casa: falta el fichero original %s", file["path"])
            continue
        parsed = fd.parse(content, odds_columns=config.validation.houses,
                          closing_suffix=config.sources.football_data.closing_suffix)
        new, unmatched = _load_file(conn, parsed, file["raw_file_id"], competitions[league], season,
                                    config.league(league).country, teams, digest, now)
        rep.files += 1
        rep.rows += new
        rep.unmatched += unmatched
    log.info("Cuotas por casa: %d ficheros leídos, %d filas nuevas, %d partidos sin emparejar",
             rep.files, rep.rows, rep.unmatched)
    return rep


def _load_file(conn, parsed: fd.FDParsed, raw_file_id: int, competition_id: int, season: str,
               country: str, teams: dict[str, int], digest: str, now: datetime) -> tuple[int, int]:
    matches = {(r["match_date"], r["home_team_id"], r["away_team_id"]): r["match_id"]
               for r in conn.execute("SELECT match_id, match_date, home_team_id, away_team_id FROM "
                                     "matches WHERE competition_id = ? AND season = ?",
                                     (competition_id, season))}
    rows, unmatched = [], 0
    for row in parsed.rows:
        key = (row.match_date.isoformat(), teams.get(external_key(context=country, name=row.home)),
               teams.get(external_key(context=country, name=row.away)))
        match_id = matches.get(key)
        if match_id is None:
            unmatched += 1
            continue
        grouped: dict[tuple, dict[str, float]] = {}
        for q in row.odds:
            grouped.setdefault((q.bookmaker, q.kind.value, q.market.value, q.line), {})[
                COLUMNS[q.selection]] = q.odds
        for (house, kind, market, line), odds in grouped.items():
            rows.append((match_id, house, kind, market, line,
                         *(odds.get(c) for c in COLUMNS.values()), raw_file_id))
    conn.execute("BEGIN")
    try:
        before = conn.total_changes
        conn.executemany(
            "INSERT INTO house_odds (match_id, bookmaker, snapshot_kind, market, line, "
            f"{', '.join(COLUMNS.values())}, raw_file_id) VALUES ({', '.join('?' * 11)}) "
            "ON CONFLICT DO NOTHING", rows)
        new = conn.total_changes - before
        conn.execute("INSERT INTO house_odds_files VALUES (?, ?, ?, ?, ?)",
                     (raw_file_id, digest, new, unmatched, iso(now)))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return new, unmatched
