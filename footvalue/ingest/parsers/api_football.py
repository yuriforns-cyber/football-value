"""Parser de API-Football v3: árbitros (fixtures), lesiones/sanciones (injuries) y
alineaciones (fixtures/lineups).

ESTADO: SIN VERIFICAR CONTRA RESPUESTA REAL (no hay clave en el entorno de
desarrollo). La estructura sigue la documentación pública de API-Football v3:
  fixtures:  response[].fixture{id, referee, date}, teams{home, away}{id, name}
  injuries:  response[].player{id, name, type, reason}, team{id, name}, fixture{id, date}
  lineups:   response[].team{id, name}, startXI[].player{id, name, pos}, substitutes[]...
Fallback manual: data/manual/api_football/{referees,injuries,lineups}*.csv.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Any

from pydantic import ValidationError

from footvalue.ingest import writer
from footvalue.ingest.entities import FixtureRef, external_key
from footvalue.ingest.parsers.base import (
    LoadContext,
    LoadStats,
    ParseError,
    check_invalid_share,
    parse_day,
    read_csv_dicts,
)
from footvalue.schemas.canonical import (
    InjurySuspension,
    Lineup,
    MatchExternalId,
    MatchReferee,
)
from footvalue.schemas.config import LeagueConfig
from footvalue.schemas.enums import AbsenceKind

log = logging.getLogger(__name__)

PARSER_VERSION = "api_football-1"


def payload_response(content: bytes) -> list[dict[str, Any]]:
    try:
        payload = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ParseError("respuesta de API-Football no es JSON") from exc
    errors = payload.get("errors")
    if errors:
        raise ParseError(f"API-Football devolvió errores: {errors}")
    response = payload.get("response")
    if not isinstance(response, list):
        raise ParseError("respuesta de API-Football sin lista 'response'")
    return response


@dataclass
class AFFixture:
    fixture_id: str
    match_date: date
    referee: str | None
    home_key: str
    home_name: str
    away_key: str
    away_name: str


@dataclass
class AFInjury:
    player_id: str | None
    player_name: str
    team_key: str
    team_name: str
    fixture_id: str | None
    fixture_date: date | None
    reason: str | None
    type: str | None


@dataclass
class AFLineup:
    team_key: str
    team_name: str
    player_id: str | None
    player_name: str
    is_starter: bool
    position: str | None


def parse_fixtures(content: bytes) -> list[AFFixture]:
    out = []
    for item in payload_response(content):
        fx, teams = item["fixture"], item["teams"]
        out.append(AFFixture(
            fixture_id=str(fx["id"]), match_date=parse_day(fx["date"]),
            referee=(fx.get("referee") or "").strip() or None,
            home_key=external_key(external_id=teams["home"]["id"]),
            home_name=teams["home"]["name"],
            away_key=external_key(external_id=teams["away"]["id"]),
            away_name=teams["away"]["name"]))
    return out


def parse_injuries(content: bytes) -> list[AFInjury]:
    out = []
    for item in payload_response(content):
        player, team, fx = item["player"], item["team"], item.get("fixture") or {}
        out.append(AFInjury(
            player_id=None if player.get("id") is None else str(player["id"]),
            player_name=player["name"], team_key=external_key(external_id=team["id"]),
            team_name=team["name"],
            fixture_id=None if fx.get("id") is None else str(fx["id"]),
            fixture_date=parse_day(fx["date"]) if fx.get("date") else None,
            reason=player.get("reason"), type=player.get("type")))
    return out


def parse_lineups(content: bytes) -> list[AFLineup]:
    out = []
    for item in payload_response(content):
        team = item["team"]
        for group, starter in (("startXI", True), ("substitutes", False)):
            for entry in item.get(group) or []:
                p = entry["player"]
                out.append(AFLineup(
                    team_key=external_key(external_id=team["id"]), team_name=team["name"],
                    player_id=None if p.get("id") is None else str(p["id"]),
                    player_name=p["name"], is_starter=starter, position=p.get("pos")))
    return out


def absence_kind(reason: str | None, type_: str | None, keywords: list[str]) -> AbsenceKind:
    text = f"{reason or ''} {type_ or ''}".lower()
    if any(k.lower() in text for k in keywords):
        return AbsenceKind.SUSPENSION
    return AbsenceKind.INJURY


# --------------------------------------------------------------- carga
def load_fixtures(fixtures: list[AFFixture], ctx: LoadContext, *,
                  league: LeagueConfig) -> LoadStats:
    stats = LoadStats()
    competition_id = ctx.competition_ids[league.code]
    refs = [FixtureRef(f.match_date, f.home_key, f.home_name, f.away_key, f.away_name)
            for f in fixtures]
    teams = ctx.resolver.resolve_teams_by_fixtures(ctx.source, competition_id, refs)
    tol = ctx.config.entity_matching.fixture_date_tolerance_days
    by_referee: dict[str, list[int]] = defaultdict(list)
    for f in fixtures:
        home_id, away_id = teams.get(f.home_key), teams.get(f.away_key)
        if home_id is None or away_id is None:
            stats.add("rows_pending_entity")
            continue
        match_id = writer.find_match(ctx.conn, competition_id, home_id, away_id, f.match_date, tol)
        if match_id is None:
            stats.add("matches_unmatched")  # futuros o no cargados desde football-data
            continue
        if ctx.source == "api_football":
            writer.link_external_match(ctx.conn, MatchExternalId(
                source="api_football", external_id=f.fixture_id, match_id=match_id,
                created_at=ctx.fetched_at))
        stats.add("matches_linked")
        if f.referee:
            by_referee[f.referee].append(match_id)
    _load_referees(by_referee, ctx, stats)
    stats.add("rows", len(fixtures))
    return stats


def _load_referees(by_referee: dict[str, list[int]], ctx: LoadContext, stats: LoadStats) -> None:
    for name, match_ids in by_referee.items():
        referee_id = ctx.resolver.resolve_referee(ctx.source, name, creator=True,
                                                  match_ids=match_ids)
        if referee_id is None:
            stats.add("rows_pending_entity", len(match_ids))
            continue
        for match_id in match_ids:
            writer.upsert_match_referee(ctx.conn, MatchReferee(
                match_id=match_id, referee_id=referee_id, source=ctx.source,
                fetched_at=ctx.fetched_at))
            stats.add("referees")


def _team_from_map(ctx: LoadContext, key: str) -> int | None:
    row = ctx.resolver.lookup(ctx.source, "team", key)
    return row["internal_id"] if row is not None and row["status"] in ("auto", "confirmed") else None


def load_injuries(items: list[AFInjury], ctx: LoadContext) -> LoadStats:
    stats = LoadStats()
    keywords = ctx.config.sources.api_football.suspension_keywords
    rows = []
    for it in items:
        team_id = _team_from_map(ctx, it.team_key)
        if team_id is None:
            stats.add("rows_pending_entity")
            continue
        player_id = ctx.resolver.resolve_player(ctx.source, name=it.player_name,
                                                external_id=it.player_id, team_id=team_id)
        if player_id is None:
            stats.add("rows_pending_entity")
            continue
        match_id = (writer.match_by_external_id(ctx.conn, "api_football", it.fixture_id)
                    if it.fixture_id else None)
        try:
            rows.append(InjurySuspension(
                player_id=player_id, team_id=team_id, match_id=match_id,
                kind=absence_kind(it.reason, it.type, keywords), reason=it.reason,
                start_date=it.fixture_date, source=ctx.source, fetched_at=ctx.fetched_at))
        except ValidationError as exc:
            stats.add("rows_invalid")
            stats.issue(f"lesión {it.player_name}: {exc.errors()[0]['msg']}")
    stats.add("injuries_new", writer.insert_injuries(ctx.conn, rows))
    check_invalid_share(stats, len(items), ctx.config.ingest.max_invalid_row_share,
                        "API-Football lesiones")
    stats.add("rows", len(items))
    return stats


def load_lineups(items: list[AFLineup], ctx: LoadContext, *, match_id: int) -> LoadStats:
    stats = LoadStats()
    for it in items:
        team_id = _team_from_map(ctx, it.team_key)
        if team_id is None:
            stats.add("rows_pending_entity")
            continue
        player_id = ctx.resolver.resolve_player(ctx.source, name=it.player_name,
                                                external_id=it.player_id, team_id=team_id)
        if player_id is None:
            stats.add("rows_pending_entity")
            continue
        try:
            writer.upsert_lineup(ctx.conn, Lineup(
                match_id=match_id, player_id=player_id, team_id=team_id,
                is_starter=it.is_starter, position=it.position, source=ctx.source,
                fetched_at=ctx.fetched_at))
            stats.add("lineup_rows")
        except ValidationError as exc:
            stats.add("rows_invalid")
            stats.issue(f"alineación {it.player_name}: {exc.errors()[0]['msg']}")
    check_invalid_share(stats, len(items), ctx.config.ingest.max_invalid_row_share,
                        f"API-Football alineación {match_id}")
    return stats


# --------------------------------------------------------------- fallback manual
def _manual_match_ids(ctx: LoadContext, recs: list[dict[str, str]],
                      stats: LoadStats) -> dict[tuple[str, date, str, str], int]:
    """Resuelve (liga, fecha, local, visitante) de un CSV manual a match_id."""
    tol = ctx.config.entity_matching.fixture_date_tolerance_days
    keys = {(ctx.config.league(r["league"]).code, parse_day(r["date"]), r["home_team"],
             r["away_team"]) for r in recs}
    out: dict[tuple[str, date, str, str], int] = {}
    for code in {k[0] for k in keys}:
        league = ctx.config.league(code)
        comp = ctx.competition_ids[code]
        mine = [k for k in keys if k[0] == code]
        teams = ctx.resolver.resolve_teams_by_fixtures(ctx.source, comp, [
            FixtureRef(d, external_key(context=league.country, name=h), h,
                       external_key(context=league.country, name=a), a) for _, d, h, a in mine])
        for k in mine:
            _, d, h, a = k
            home = teams.get(external_key(context=league.country, name=h))
            away = teams.get(external_key(context=league.country, name=a))
            match_id = writer.find_match(ctx.conn, comp, home, away, d, tol) if home and away else None
            if match_id is None:
                stats.issue(f"{code} {d} {h}-{a}: partido no encontrado")
            else:
                out[k] = match_id
    return out


def _rec_key(ctx: LoadContext, r: dict[str, str]) -> tuple[str, date, str, str]:
    return (ctx.config.league(r["league"]).code, parse_day(r["date"]), r["home_team"],
            r["away_team"])


def load_manual_referees(content: bytes, ctx: LoadContext) -> LoadStats:
    stats = LoadStats()
    recs = read_csv_dicts(content, {"league", "date", "home_team", "away_team", "referee"})
    match_ids = _manual_match_ids(ctx, recs, stats)
    by_referee: dict[str, list[int]] = defaultdict(list)
    for r in recs:
        mid = match_ids.get(_rec_key(ctx, r))
        if mid is None:
            stats.add("rows_pending_entity")
        elif r["referee"]:
            by_referee[r["referee"]].append(mid)
    _load_referees(by_referee, ctx, stats)
    return stats


def load_manual_injuries(content: bytes, ctx: LoadContext) -> LoadStats:
    """Columnas: league, team, player, kind (injury|suspension), reason, start_date,
    expected_return. Equipos y jugadores se resuelven sin crear equipos nuevos."""
    stats = LoadStats()
    recs = read_csv_dicts(content, {"league", "team", "player", "kind"})
    rows = []
    for i, r in enumerate(recs, start=2):
        try:
            league = ctx.config.league(r["league"])
            team_id = _manual_team(ctx, league, r["team"])
            if team_id is None:
                stats.add("rows_pending_entity")
                continue
            player_id = ctx.resolver.resolve_player(ctx.source, name=r["player"],
                                                    external_id=None, team_id=team_id)
            if player_id is None:
                stats.add("rows_pending_entity")
                continue
            rows.append(InjurySuspension(
                player_id=player_id, team_id=team_id, kind=r["kind"],
                reason=r.get("reason") or None,
                start_date=parse_day(r["start_date"]) if r.get("start_date") else None,
                expected_return=parse_day(r["expected_return"]) if r.get("expected_return") else None,
                source=ctx.source, fetched_at=ctx.fetched_at))
        except (KeyError, ValueError, ValidationError) as exc:
            stats.add("rows_invalid")
            stats.issue(f"fila {i}: {exc}")
    stats.add("injuries_new", writer.insert_injuries(ctx.conn, rows))
    check_invalid_share(stats, len(recs), ctx.config.ingest.max_invalid_row_share,
                        "lesiones manuales")
    return stats


def _manual_team(ctx: LoadContext, league: LeagueConfig, name: str) -> int | None:
    """Equipo de CSV manual sin calendario: entity_map, exacto o fuzzy; nunca crea."""
    key = external_key(context=league.country, name=name)
    row = ctx.resolver.lookup(ctx.source, "team", key)
    if row is not None:
        return row["internal_id"] if row["status"] in ("auto", "confirmed") else None
    return ctx.resolver.resolve_team_secondary(ctx.source, name, key,
                                               ctx.competition_ids[league.code])


def load_manual_lineups(content: bytes, ctx: LoadContext) -> LoadStats:
    stats = LoadStats()
    recs = read_csv_dicts(content, {"league", "date", "home_team", "away_team", "team", "player",
                                    "is_starter"})
    match_ids = _manual_match_ids(ctx, recs, stats)
    for i, r in enumerate(recs, start=2):
        mid = match_ids.get(_rec_key(ctx, r))
        league = ctx.config.league(r["league"])
        team_id = _manual_team(ctx, league, r["team"]) if mid else None
        player_id = (ctx.resolver.resolve_player(ctx.source, name=r["player"], external_id=None,
                                                 team_id=team_id) if team_id else None)
        if player_id is None:
            stats.add("rows_pending_entity")
            continue
        try:
            writer.upsert_lineup(ctx.conn, Lineup(
                match_id=mid, player_id=player_id, team_id=team_id,
                is_starter=r["is_starter"].strip().lower() in ("1", "true", "si", "sí", "yes"),
                position=r.get("position") or None, source=ctx.source,
                fetched_at=ctx.fetched_at))
            stats.add("lineup_rows")
        except ValidationError as exc:
            stats.add("rows_invalid")
            stats.issue(f"fila {i}: {exc.errors()[0]['msg']}")
    check_invalid_share(stats, len(recs), ctx.config.ingest.max_invalid_row_share,
                        "alineaciones manuales")
    return stats
