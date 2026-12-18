"""Parsers por fuente: leen solo de data/raw, sin red, y escriben al esquema canónico.

`dispatch` elige el parser según la fuente y el `kind` guardado con cada crudo.
Los CSV manuales (fuente 'manual') pasan por el mismo parser/validación que la
fuente a la que sustituyen.
"""

from __future__ import annotations

import re
from typing import Any

from footvalue.ingest import writer
from footvalue.ingest.parsers import api_football, football_data, understat
from footvalue.ingest.parsers.base import LoadContext, LoadStats, ParseError

_MANUAL_FD_NAME = re.compile(r"^(?P<league>[A-Za-z0-9]+)_(?P<season>\d{4}-\d{4})$")


def dispatch(raw_source: str, context: dict[str, Any], content: bytes,
             ctx: LoadContext) -> tuple[LoadStats, str]:
    kind = context.get("kind")
    cfg = ctx.config
    if raw_source == "football_data" and kind == "fd_season":
        return _football_data(content, ctx, context["league"], context["season"])
    if raw_source == "understat" and kind == "us_league":
        matches = understat.parse_league(content)
        return (understat.load_league(matches, ctx, league=cfg.league(context["league"])),
                understat.PARSER_VERSION)
    if raw_source == "understat" and kind == "us_match":
        match_id = writer.match_by_external_id(ctx.conn, "understat", context["understat_match_id"])
        if match_id is None:
            raise ParseError(f"partido Understat {context['understat_match_id']} sin enlazar")
        shots, roster = understat.parse_match(content)
        return understat.load_match(shots, roster, ctx, match_id=match_id), understat.PARSER_VERSION
    if raw_source == "api_football" and kind == "af_fixtures":
        return (api_football.load_fixtures(api_football.parse_fixtures(content), ctx,
                                           league=cfg.league(context["league"])),
                api_football.PARSER_VERSION)
    if raw_source == "api_football" and kind == "af_injuries":
        return (api_football.load_injuries(api_football.parse_injuries(content), ctx),
                api_football.PARSER_VERSION)
    if raw_source == "api_football" and kind == "af_lineups":
        match_id = writer.match_by_external_id(ctx.conn, "api_football", context["fixture_id"])
        if match_id is None:
            raise ParseError(f"fixture {context['fixture_id']} sin partido enlazado")
        return (api_football.load_lineups(api_football.parse_lineups(content), ctx,
                                          match_id=match_id), api_football.PARSER_VERSION)
    if raw_source == "api_football" and kind == "af_events":
        from footvalue.valuation.settlement import parse_card_events

        stats = LoadStats()
        stats.add("card_events", len(parse_card_events(content)))  # se valida; queda en crudo
        return stats, api_football.PARSER_VERSION
    if raw_source == "api_football" and kind == "af_leagues":
        return LoadStats(), api_football.PARSER_VERSION  # solo consulta (make api-football-leagues)
    if raw_source == "manual" and kind == "manual":
        return _manual(context, content, ctx)
    raise ParseError(f"sin parser para fuente={raw_source} kind={kind}")


def _football_data(content: bytes, ctx: LoadContext, league_code: str,
                   season: str) -> tuple[LoadStats, str]:
    fd_cfg = ctx.config.sources.football_data
    parsed = football_data.parse(content, odds_columns=fd_cfg.odds_columns,
                                 closing_suffix=fd_cfg.closing_suffix)
    stats = football_data.load(parsed, ctx, league=ctx.config.league(league_code), season=season)
    return stats, football_data.PARSER_VERSION


def _manual(context: dict[str, Any], content: bytes, ctx: LoadContext) -> tuple[LoadStats, str]:
    target, stem = context["target"], context["stem"]
    version = f"manual/{target}"
    if target == "football_data":
        m = _MANUAL_FD_NAME.match(stem)
        if not m:
            raise ParseError(f"nombre inválido '{stem}.csv': se espera <LIGA>_<AAAA-AAAA>.csv "
                             f"(p. ej. E0_2025-2026.csv)")
        stats, v = _football_data(content, ctx, m["league"].upper(), m["season"])
        return stats, f"{version}+{v}"
    prefixes = {
        "understat": {"matches": understat.load_manual_matches,
                      "shots": understat.load_manual_shots},
        "api_football": {"referees": api_football.load_manual_referees,
                         "injuries": api_football.load_manual_injuries,
                         "lineups": api_football.load_manual_lineups},
    }.get(target, {})
    for prefix, loader in prefixes.items():
        if stem.startswith(prefix):
            return loader(content, ctx), version
    raise ParseError(f"CSV manual '{target}/{stem}.csv' no reconocido: prefijos válidos "
                     f"{sorted(prefixes)}")
