"""Parser de Understat (xG por partido y por disparo, top-5).

ESTADO: SIN VERIFICAR CONTRA RESPUESTA REAL. El 2026-12-18 understat.com devolvía
una página de mantenimiento a todas las peticiones desde el entorno de desarrollo.
Formatos soportados, tomados del código de `soccerdata` (probberechts/soccerdata,
soccerdata/understat.py), que es el cliente mantenido de referencia:
  * actual: JSON de /getLeagueData/<liga>/<año> -> {"dates", "teams", "players"}
            JSON de /getMatchData/<id>          -> {"shots": {"h","a"}, "rosters": {"h","a"}, "tmpl"}
  * histórico: HTML con `var datesData = JSON.parse('...')` / shotsData / rostersData.
Si el formato no se reconoce, el fichero se rechaza y el sistema sigue con el
fallback manual (data/manual/understat).
"""

from __future__ import annotations

import codecs
import json
import logging
import re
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
    parse_float,
    parse_int,
    read_csv_dicts,
)
from footvalue.schemas.canonical import MatchExternalId, MatchStats, PlayerMatchStats, Shot
from footvalue.schemas.config import LeagueConfig

log = logging.getLogger(__name__)

PARSER_VERSION = "understat-1"
_LEGACY_RE = r"var\s+{name}\s*=\s*JSON\.parse\('(?P<data>.*?)'\)"


@dataclass
class USMatch:
    external_id: str | None
    match_date: date
    home_key: str
    home_name: str
    away_key: str
    away_name: str
    home_goals: int | None
    away_goals: int | None
    home_xg: float | None
    away_xg: float | None


@dataclass
class USShot:
    external_id: str
    side: str  # 'h' | 'a'
    player_name: str
    player_external_id: str | None
    minute: int | None
    xg: float
    result: str | None
    situation: str | None
    shot_type: str | None


@dataclass
class USRoster:
    side: str
    player_name: str
    player_external_id: str | None
    minutes: int | None
    goals: int | None
    assists: int | None
    shots: int | None
    xg: float | None
    xa: float | None
    key_passes: int | None
    yellow: int | None
    red: int | None


def _legacy_json(text: str, name: str) -> Any | None:
    m = re.search(_LEGACY_RE.format(name=name), text, re.S)
    if not m:
        return None
    raw = codecs.decode(m.group("data"), "unicode_escape")
    try:
        raw = raw.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return json.loads(raw)


def _load_payload(content: bytes) -> tuple[str, Any]:
    text = content.decode("utf-8", errors="replace")
    try:
        return "json", json.loads(text)
    except json.JSONDecodeError:
        return "html", text


def parse_league(content: bytes) -> list[USMatch]:
    kind, payload = _load_payload(content)
    if kind == "json" and isinstance(payload, dict) and isinstance(payload.get("dates"), list):
        dates = payload["dates"]
    elif kind == "html" and (legacy := _legacy_json(payload, "datesData")) is not None:
        dates = legacy
    else:
        raise ParseError("formato de liga de Understat no reconocido")
    out = []
    for d in dates:
        if not d.get("isResult"):
            continue
        out.append(USMatch(
            external_id=str(d["id"]),
            match_date=parse_day(d["datetime"]),
            home_key=external_key(external_id=d["h"]["id"]), home_name=d["h"]["title"],
            away_key=external_key(external_id=d["a"]["id"]), away_name=d["a"]["title"],
            home_goals=parse_int(d["goals"]["h"]), away_goals=parse_int(d["goals"]["a"]),
            home_xg=parse_float(d["xG"]["h"]), away_xg=parse_float(d["xG"]["a"]),
        ))
    return out


def parse_match(content: bytes) -> tuple[list[USShot], list[USRoster]]:
    kind, payload = _load_payload(content)
    if kind == "json" and isinstance(payload, dict) and "shots" in payload:
        shots_data, rosters = payload["shots"], payload.get("rosters") or {}
    elif kind == "html" and (shots_data := _legacy_json(payload, "shotsData")) is not None:
        rosters = _legacy_json(payload, "rostersData") or {}
    else:
        raise ParseError("formato de partido de Understat no reconocido")
    shots = [
        USShot(external_id=str(s["id"]), side=s["h_a"], player_name=s["player"],
               player_external_id=_opt_str(s.get("player_id")), minute=parse_int(s.get("minute")),
               xg=float(s["xG"]), result=s.get("result"), situation=s.get("situation"),
               shot_type=s.get("shotType"))
        for side in ("h", "a") for s in shots_data.get(side, [])
    ]
    roster = [
        USRoster(side=side, player_name=p["player"], player_external_id=_opt_str(p.get("player_id")),
                 minutes=parse_int(p.get("time")), goals=parse_int(p.get("goals")),
                 assists=parse_int(p.get("assists")), shots=parse_int(p.get("shots")),
                 xg=parse_float(p.get("xG")), xa=parse_float(p.get("xA")),
                 key_passes=parse_int(p.get("key_passes")), yellow=parse_int(p.get("yellow_card")),
                 red=parse_int(p.get("red_card")))
        for side in ("h", "a") for p in (rosters.get(side) or {}).values()
    ]
    return shots, roster


def _opt_str(value: Any) -> str | None:
    return None if value in (None, "") else str(value)


# --------------------------------------------------------------- carga
def load_league(matches: list[USMatch], ctx: LoadContext, *, league: LeagueConfig) -> LoadStats:
    stats = LoadStats()
    competition_id = ctx.competition_ids[league.code]
    fixtures = [FixtureRef(m.match_date, m.home_key, m.home_name, m.away_key, m.away_name)
                for m in matches]
    teams = ctx.resolver.resolve_teams_by_fixtures(ctx.source, competition_id, fixtures)
    tol = ctx.config.entity_matching.fixture_date_tolerance_days
    for m in matches:
        home_id, away_id = teams.get(m.home_key), teams.get(m.away_key)
        if home_id is None or away_id is None:
            stats.add("rows_pending_entity")
            continue
        match_id = writer.find_match(ctx.conn, competition_id, home_id, away_id, m.match_date, tol)
        if match_id is None:
            stats.add("matches_unmatched")
            stats.issue(f"{m.match_date} {m.home_name}-{m.away_name}: sin partido en football-data")
            continue
        try:
            if m.external_id and ctx.source == "understat":
                writer.link_external_match(ctx.conn, MatchExternalId(
                    source="understat", external_id=m.external_id, match_id=match_id,
                    created_at=ctx.fetched_at))
            stats.add("stats_changed", writer.upsert_match_stats(ctx.conn, MatchStats(
                match_id=match_id, source=ctx.source, fetched_at=ctx.fetched_at,
                home_goals_ft=m.home_goals, away_goals_ft=m.away_goals,
                home_xg=m.home_xg, away_xg=m.away_xg)))
            stats.add("matches_linked")
        except ValidationError as exc:
            stats.add("rows_invalid")
            stats.issue(f"{m.match_date} {m.home_name}-{m.away_name}: {exc.errors()[0]['msg']}")
    check_invalid_share(stats, len(matches), ctx.config.ingest.max_invalid_row_share,
                        f"Understat {league.code}")
    stats.add("rows", len(matches))
    return stats


def load_match(shots: list[USShot], roster: list[USRoster], ctx: LoadContext, *,
               match_id: int) -> LoadStats:
    stats = LoadStats()
    row = ctx.conn.execute("SELECT home_team_id, away_team_id FROM matches WHERE match_id = ?",
                           (match_id,)).fetchone()
    team_of = {"h": row["home_team_id"], "a": row["away_team_id"]}
    for r in roster:
        player_id = ctx.resolver.resolve_player(ctx.source, name=r.player_name,
                                                external_id=r.player_external_id,
                                                team_id=team_of[r.side])
        if player_id is None:
            stats.add("rows_pending_entity")
            continue
        try:
            writer.upsert_player_match_stats(ctx.conn, PlayerMatchStats(
                match_id=match_id, player_id=player_id, team_id=team_of[r.side],
                source=ctx.source, fetched_at=ctx.fetched_at, minutes=r.minutes, goals=r.goals,
                assists=r.assists, shots=r.shots, xg=r.xg, xa=r.xa, key_passes=r.key_passes,
                yellow=r.yellow, red=r.red))
            stats.add("player_rows")
        except ValidationError as exc:
            stats.add("rows_invalid")
            stats.issue(f"roster {r.player_name}: {exc.errors()[0]['msg']}")
    for s in shots:
        if s.side not in team_of:
            stats.add("rows_invalid")
            continue
        player_id = ctx.resolver.resolve_player(ctx.source, name=s.player_name,
                                                external_id=s.player_external_id,
                                                team_id=team_of[s.side])
        try:
            writer.upsert_shot(ctx.conn, Shot(
                match_id=match_id, team_id=team_of[s.side], player_id=player_id,
                external_shot_id=s.external_id, minute=s.minute, xg=s.xg, result=s.result,
                situation=s.situation, shot_type=s.shot_type, source=ctx.source,
                fetched_at=ctx.fetched_at))
            stats.add("shots")
        except ValidationError as exc:
            stats.add("rows_invalid")
            stats.issue(f"disparo {s.external_id}: {exc.errors()[0]['msg']}")
    check_invalid_share(stats, len(shots) + len(roster), ctx.config.ingest.max_invalid_row_share,
                        f"Understat partido {match_id}")
    return stats


# --------------------------------------------------------------- fallback manual
MANUAL_MATCH_COLUMNS = {"league", "date", "home_team", "away_team", "home_goals", "away_goals",
                        "home_xg", "away_xg"}
MANUAL_SHOT_COLUMNS = {"league", "date", "home_team", "away_team", "side", "player", "minute",
                       "xg"}


def _manual_key(league: LeagueConfig, name: str) -> str:
    return external_key(context=league.country, name=name)


def load_manual_matches(content: bytes, ctx: LoadContext) -> LoadStats:
    """data/manual/understat/matches*.csv -> mismo flujo que la liga de Understat."""
    stats = LoadStats()
    by_league: dict[str, list[USMatch]] = {}
    for rec in read_csv_dicts(content, MANUAL_MATCH_COLUMNS):
        try:
            league = ctx.config.league(rec["league"])
            by_league.setdefault(league.code, []).append(USMatch(
                external_id=None, match_date=parse_day(rec["date"]),
                home_key=_manual_key(league, rec["home_team"]), home_name=rec["home_team"],
                away_key=_manual_key(league, rec["away_team"]), away_name=rec["away_team"],
                home_goals=parse_int(rec["home_goals"]), away_goals=parse_int(rec["away_goals"]),
                home_xg=parse_float(rec["home_xg"]), away_xg=parse_float(rec["away_xg"])))
        except (KeyError, ValueError) as exc:
            stats.add("rows_invalid")
            stats.issue(f"fila manual inválida: {exc}")
    for code, matches in by_league.items():
        stats.merge(load_league(matches, ctx, league=ctx.config.league(code)))
    return stats


def load_manual_shots(content: bytes, ctx: LoadContext) -> LoadStats:
    """data/manual/understat/shots*.csv: disparos con xG, agrupados por partido."""
    stats = LoadStats()
    groups: dict[tuple[str, date, str, str], list[USShot]] = {}
    records = read_csv_dicts(content, MANUAL_SHOT_COLUMNS)
    for i, rec in enumerate(records):
        try:
            key = (ctx.config.league(rec["league"]).code, parse_day(rec["date"]),
                   rec["home_team"], rec["away_team"])
            if rec["side"] not in ("h", "a"):
                raise ValueError(f"side debe ser h o a, no '{rec['side']}'")
            ext = rec.get("shot_id") or f"{key[1]}:{key[2]}:{key[3]}:{i}"
            groups.setdefault(key, []).append(USShot(
                external_id=f"manual:{ext}", side=rec["side"], player_name=rec["player"],
                player_external_id=None, minute=parse_int(rec["minute"]), xg=float(rec["xg"]),
                result=rec.get("result") or None, situation=rec.get("situation") or None,
                shot_type=rec.get("shot_type") or None))
        except (KeyError, ValueError) as exc:
            stats.add("rows_invalid")
            stats.issue(f"disparo manual inválido (fila {i + 2}): {exc}")
    tol = ctx.config.entity_matching.fixture_date_tolerance_days
    for code in {k[0] for k in groups}:
        league = ctx.config.league(code)
        competition_id = ctx.competition_ids[code]
        keys = [k for k in groups if k[0] == code]
        fixtures = [FixtureRef(d, _manual_key(league, h), h, _manual_key(league, a), a)
                    for _, d, h, a in keys]
        teams = ctx.resolver.resolve_teams_by_fixtures(ctx.source, competition_id, fixtures)
        for _, d, h, a in keys:
            home_id, away_id = teams.get(_manual_key(league, h)), teams.get(_manual_key(league, a))
            match_id = (writer.find_match(ctx.conn, competition_id, home_id, away_id, d, tol)
                        if home_id and away_id else None)
            if match_id is None:
                stats.add("rows_pending_entity", len(groups[(code, d, h, a)]))
                continue
            stats.merge(load_match(groups[(code, d, h, a)], [], ctx, match_id=match_id))
    check_invalid_share(stats, len(records), ctx.config.ingest.max_invalid_row_share,
                        "Understat manual (disparos)")
    return stats
