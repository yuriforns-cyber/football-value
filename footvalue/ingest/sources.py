"""Planificación de descargas y validación de respuestas por fuente.

Planificar = decidir qué recursos pedir (JobSpec). Validar = rechazar respuestas
que no son datos (páginas de error/mantenimiento con HTTP 200, errores de API).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta

from footvalue.ingest.http import FetchError, HttpResponse
from footvalue.ingest.jobs import JobSpec
from footvalue.schemas.config import AppConfig, LeagueConfig


def season_start(season: str) -> int:
    return int(season[:4])


def is_current_season(season: str, today: date) -> bool:
    start = season_start(season)
    return date(start, 7, 1) <= today <= date(start + 1, 8, 31)


# --------------------------------------------------------------- football-data
def football_data_code(season: str) -> str:
    start = season_start(season)
    return f"{start % 100:02d}{(start + 1) % 100:02d}"


def plan_football_data(config: AppConfig, leagues: list[LeagueConfig], seasons: list[str],
                       today: date) -> list[JobSpec]:
    src = config.sources.football_data
    jobs = []
    for league in leagues:
        for season in seasons:
            url = src.url_template.format(base_url=src.base_url.rstrip("/"),
                                          season_code=football_data_code(season),
                                          league_code=league.football_data_code)
            jobs.append(JobSpec(
                source="football_data", job_key=f"{league.code}/{season}", url=url,
                raw_name=f"{league.code}_{season}", raw_ext="csv",
                is_mutable=is_current_season(season, today),
                context={"kind": "fd_season", "league": league.code, "season": season}))
    return jobs


def validate_football_data(resp: HttpResponse) -> FetchError | None:
    head = resp.content[:4096].decode("utf-8-sig", errors="replace")
    first_line = head.splitlines()[0] if head else ""
    if "HomeTeam" not in first_line or "<html" in head.lower():
        return FetchError("la respuesta no es un CSV de football-data", permanent=False)
    return None


# --------------------------------------------------------------- Understat
def plan_understat_leagues(config: AppConfig, leagues: list[LeagueConfig], seasons: list[str],
                           today: date) -> list[JobSpec]:
    src = config.sources.understat
    jobs = []
    for league in leagues:
        if not league.understat_code:
            continue
        for season in seasons:
            path = src.league_path.format(league=league.understat_code,
                                          season=season_start(season))
            jobs.append(JobSpec(
                source="understat", job_key=f"league/{league.code}/{season}",
                url=src.base_url.rstrip("/") + path, raw_name=f"league_{league.code}_{season}",
                raw_ext="json", is_mutable=is_current_season(season, today),
                context={"kind": "us_league", "league": league.code, "season": season}))
    return jobs


def plan_understat_matches(config: AppConfig, conn: sqlite3.Connection) -> list[JobSpec]:
    """Una página por partido enlazado que aún no tenga trabajo."""
    src = config.sources.understat
    rows = conn.execute(
        "SELECT e.external_id FROM match_external_ids e JOIN matches m USING (match_id) "
        "WHERE e.source = 'understat' AND NOT EXISTS (SELECT 1 FROM ingest_jobs j "
        "WHERE j.source = 'understat' AND j.job_key = 'match/' || e.external_id) "
        "ORDER BY m.match_date DESC"
    ).fetchall()
    return [JobSpec(source="understat", job_key=f"match/{r['external_id']}",
                    url=src.base_url.rstrip("/") + src.match_path.format(match_id=r["external_id"]),
                    raw_name=f"match_{r['external_id']}", raw_ext="json",
                    context={"kind": "us_match", "understat_match_id": r["external_id"]})
            for r in rows]


def understat_unavailable(content: bytes, markers: list[str]) -> bool:
    text = content[:200_000].decode("utf-8", errors="replace")
    return any(marker in text for marker in markers)


def make_understat_validator(markers: list[str]):
    def validate(resp: HttpResponse) -> FetchError | None:
        if understat_unavailable(resp.content, markers):
            return FetchError("Understat devuelve su página de mantenimiento", permanent=False,
                              source_down=True)
        try:
            json.loads(resp.content)
        except json.JSONDecodeError:
            if b"JSON.parse" not in resp.content:
                return FetchError("respuesta de Understat en formato no reconocido",
                                  permanent=False)
        return None
    return validate


# --------------------------------------------------------------- API-Football
def plan_api_football(config: AppConfig, leagues: list[LeagueConfig], seasons: list[str],
                      today: date, conn: sqlite3.Connection) -> list[JobSpec]:
    """Orden = prioridad (el plan diario es corto): temporada en curso primero."""
    src = config.sources.api_football
    base = src.base_url.rstrip("/")
    if src.allowed_seasons is not None:  # el plan rechaza el resto: no gastar peticiones
        seasons = [s for s in seasons if s in src.allowed_seasons]
    ordered = sorted(seasons, key=lambda s: (not is_current_season(s, today), -season_start(s)))
    jobs: list[JobSpec] = []
    for endpoint, kind in (("fixtures", "af_fixtures"), ("injuries", "af_injuries")):
        for season in ordered[:1]:
            jobs += _af_league_jobs(base, endpoint, kind, leagues, season, today)
    jobs += plan_api_football_lineups(config, conn, today)
    for season in ordered[1:]:
        jobs += _af_league_jobs(base, "fixtures", "af_fixtures", leagues, season, today)
    for season in ordered[1:]:
        jobs += _af_league_jobs(base, "injuries", "af_injuries", leagues, season, today)
    return jobs


def _af_league_jobs(base: str, endpoint: str, kind: str, leagues: list[LeagueConfig],
                    season: str, today: date) -> list[JobSpec]:
    out = []
    for league in leagues:
        if league.api_football_id is None:
            continue
        start = season_start(season)
        out.append(JobSpec(
            source="api_football", job_key=f"{endpoint}/{league.code}/{season}",
            url=f"{base}/{endpoint}?league={league.api_football_id}&season={start}",
            raw_name=f"{endpoint}_{league.code}_{season}", raw_ext="json",
            is_mutable=is_current_season(season, today),
            context={"kind": kind, "league": league.code, "season": season}))
    return out


def plan_api_football_lineups(config: AppConfig, conn: sqlite3.Connection,
                              today: date) -> list[JobSpec]:
    src = config.sources.api_football
    since = (today - timedelta(days=src.lineups_days_back)).isoformat()
    rows = conn.execute(
        "SELECT e.external_id FROM match_external_ids e JOIN matches m USING (match_id) "
        "WHERE e.source = 'api_football' AND m.match_date >= ? ORDER BY m.match_date DESC",
        (since,),
    ).fetchall()
    base = src.base_url.rstrip("/")
    return [JobSpec(source="api_football", job_key=f"lineups/{r['external_id']}",
                    url=f"{base}/fixtures/lineups?fixture={r['external_id']}",
                    raw_name=f"lineups_{r['external_id']}", raw_ext="json",
                    context={"kind": "af_lineups", "fixture_id": r["external_id"]})
            for r in rows]


def api_football_extra_pages(content: bytes) -> int:
    """Número total de páginas que anuncia la respuesta (1 si no pagina)."""
    try:
        paging = json.loads(content).get("paging") or {}
        return max(1, int(paging.get("total") or 1))
    except (json.JSONDecodeError, ValueError, AttributeError):
        return 1


def validate_api_football(resp: HttpResponse) -> FetchError | None:
    try:
        payload = json.loads(resp.content)
    except json.JSONDecodeError:
        return FetchError("respuesta de API-Football no es JSON", permanent=False)
    errors = payload.get("errors") or {}
    if not errors:
        return None
    keys = set(errors) if isinstance(errors, dict) else set()
    text = json.dumps(errors, ensure_ascii=False)
    if keys & {"token", "access"}:
        return FetchError(f"clave de API-Football rechazada: {text}", permanent=True,
                          source_down=True)
    if keys & {"requests", "rateLimit"}:
        return FetchError(f"límite de API-Football: {text}", permanent=False, source_down=True)
    return FetchError(f"API-Football: {text}", permanent=True)


def plan_api_football_card_events(config: AppConfig, conn: sqlite3.Connection,
                                  leagues: list[LeagueConfig]) -> list[JobSpec]:
    """Eventos de tarjetas de partidos con roja en ligas donde football-data no cuenta
    la primera amarilla de una doble amarilla (para medir la corrección)."""
    codes = [lg.code for lg in leagues if not lg.yellow_includes_second_yellow]
    if not codes:
        return []
    base = config.sources.api_football.base_url.rstrip("/")
    marks = ",".join("?" * len(codes))
    rows = conn.execute(
        f"SELECT e.external_id FROM match_external_ids e JOIN matches m USING (match_id) "
        f"JOIN competitions c USING (competition_id) "
        f"JOIN match_stats s ON s.match_id = m.match_id AND s.source = 'football_data' "
        f"WHERE e.source = 'api_football' AND c.code IN ({marks}) "
        f"AND COALESCE(s.home_red, 0) + COALESCE(s.away_red, 0) > 0 "
        f"ORDER BY m.match_date DESC", codes).fetchall()
    return [JobSpec(source="api_football", job_key=f"events/{r['external_id']}",
                    url=f"{base}/fixtures/events?fixture={r['external_id']}",
                    raw_name=f"events_{r['external_id']}", raw_ext="json",
                    context={"kind": "af_events", "fixture_id": r["external_id"]}) for r in rows]
