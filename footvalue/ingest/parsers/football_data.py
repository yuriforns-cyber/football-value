"""Parser de football-data.co.uk (CSV por liga y temporada).

Formato verificado con ficheros reales 2016-17 a 2026-27 (ver docs/phases/phase-1.md):
  * Fecha dd/mm/yy (hasta ~2017-18) o dd/mm/yyyy; 'Time' existe desde 2019-20.
  * Hora en Europe/London (config: sources.football_data.kickoff_timezone).
  * Cuotas pre-cierre (viernes/martes) y de cierre (prefijo + 'C').
  * Estadísticas, árbitro y xG solo donde la fuente los publica; ausente = NULL.
El mismo parser procesa los CSV manuales en este formato (data/manual/football_data).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from footvalue.ingest import writer
from footvalue.ingest.parsers.base import (
    LoadContext,
    LoadStats,
    ParseError,
    check_invalid_share,
    parse_float,
    parse_int,
    read_csv_dicts,
)
from footvalue.schemas.canonical import Match, MatchReferee, MatchStats, OddsSnapshot
from footvalue.schemas.config import LeagueConfig, OddsColumnsConfig
from footvalue.schemas.enums import MarketId, Selection, SnapshotKind

log = logging.getLogger(__name__)

PARSER_VERSION = "football_data-2"

# Columna(s) de la fuente -> campo canónico. Alias según notes.txt (HG/AG).
STAT_COLUMNS: dict[str, tuple[str, ...]] = {
    "home_goals_ft": ("FTHG", "HG"), "away_goals_ft": ("FTAG", "AG"),
    "home_goals_ht": ("HTHG",), "away_goals_ht": ("HTAG",),
    "home_shots": ("HS",), "away_shots": ("AS",),
    "home_shots_on_target": ("HST",), "away_shots_on_target": ("AST",),
    "home_corners": ("HC",), "away_corners": ("AC",),
    "home_fouls": ("HF",), "away_fouls": ("AF",),
    "home_yellow": ("HY",), "away_yellow": ("AY",),
    "home_red": ("HR",), "away_red": ("AR",),
}
XG_COLUMNS = {"home_xg": "HxG", "away_xg": "AxG"}
GOAL_FIELDS = ("home_goals_ft", "away_goals_ft", "home_goals_ht", "away_goals_ht")
# Bloque de estadísticas (todo salvo goles): si una fila trae un valor inválido o
# incoherente, el bloque entero es sospechoso (columnas desplazadas en la fuente).
BLOCK_FIELDS = tuple(f for f in [*STAT_COLUMNS, *XG_COLUMNS] if f not in GOAL_FIELDS)
H2H_SUFFIX = {Selection.HOME: "H", Selection.DRAW: "D", Selection.AWAY: "A"}
TOTALS_LINE = 2.5
TOTALS_SUFFIX = {Selection.OVER: ">2.5", Selection.UNDER: "<2.5"}


@dataclass
class OddsQuote:
    bookmaker: str
    kind: SnapshotKind
    market: MarketId
    selection: Selection
    line: float | None
    odds: float


@dataclass
class FDRow:
    line_no: int
    division: str | None
    match_date: date
    kickoff_local: time | None
    home: str
    away: str
    referee: str | None
    stats: dict[str, float | int | None]
    odds: list[OddsQuote] = field(default_factory=list)


@dataclass
class FDParsed:
    rows: list[FDRow]
    total_rows: int
    stats: LoadStats


def _parse_date(value: str) -> date:
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError(f"fecha no reconocida: '{value}'")


def _parse_time(value: str | None) -> time | None:
    if not value:
        return None
    return datetime.strptime(value.strip(), "%H:%M").time()


def parse(content: bytes, *, odds_columns: dict[str, OddsColumnsConfig],
          closing_suffix: str) -> FDParsed:
    records = read_csv_dicts(content, required={"Date", "HomeTeam", "AwayTeam"})
    if records and not ({"FTHG", "HG"} & set(records[0])):
        raise ParseError("faltan columnas de goles (FTHG/HG)")
    stats = LoadStats()
    rows: list[FDRow] = []
    total = 0
    for idx, rec in enumerate(records, start=2):
        if not rec.get("HomeTeam") and not rec.get("AwayTeam"):
            continue
        total += 1
        try:
            match_date = _parse_date(rec["Date"])
            kickoff = _parse_time(rec.get("Time"))
            home, away = rec["HomeTeam"], rec["AwayTeam"]
            if not home or not away:
                raise ValueError("equipo vacío")
        except ValueError as exc:
            stats.add("rows_invalid")
            stats.issue(f"línea {idx}: {exc}")
            continue
        values: dict[str, float | int | None] = {}
        bad_block = False
        for field_name, columns in STAT_COLUMNS.items():
            raw = next((rec[c] for c in columns if c in rec), None)
            try:
                values[field_name] = parse_int(raw)
            except ValueError:
                values[field_name] = None
                bad_block = bad_block or field_name in BLOCK_FIELDS
                stats.add("values_invalid")
                stats.issue(f"línea {idx}: valor no entero en {columns[0]}='{raw}'")
        for field_name, column in XG_COLUMNS.items():
            try:
                values[field_name] = parse_float(rec.get(column))
            except ValueError:
                values[field_name] = None
                bad_block = True
                stats.add("values_invalid")
        _enforce_consistency(values, bad_block, idx, stats)
        row = FDRow(idx, rec.get("Div") or None, match_date, kickoff, home, away,
                    rec.get("Referee") or None, values)
        _collect_odds(rec, row, odds_columns, closing_suffix, stats)
        rows.append(row)
    return FDParsed(rows, total, stats)


@dataclass(frozen=True)
class FDFixture:
    """Partido por jugar (fixtures.csv) con las cuotas de una casa o media."""

    division: str
    match_date: date
    kickoff_local: time | None  # hora de la fuente (config: kickoff_timezone)
    home: str
    away: str
    referee: str | None
    odds: dict[tuple[MarketId, Selection], float]


def parse_fixtures(content: bytes, *, odds: OddsColumnsConfig) -> tuple[list[FDFixture], LoadStats]:
    """fixtures.csv: mismas columnas que el histórico, pero sin goles ni estadísticas."""
    records = read_csv_dicts(content, required={"Div", "Date", "HomeTeam", "AwayTeam"})
    columns: dict[tuple[MarketId, Selection], str] = {}
    if odds.h2h:
        columns |= {(MarketId.MATCH_ODDS_1X2, s): f"{odds.h2h}{c}" for s, c in H2H_SUFFIX.items()}
    if odds.totals:
        columns |= {(MarketId.TOTAL_GOALS, s): f"{odds.totals}{c}" for s, c in TOTALS_SUFFIX.items()}
    stats = LoadStats()
    out: list[FDFixture] = []
    for idx, rec in enumerate(records, start=2):
        try:
            if not (rec["Div"] and rec["HomeTeam"] and rec["AwayTeam"]):
                raise ValueError("liga o equipo vacío")
            match_date, kickoff = _parse_date(rec["Date"]), _parse_time(rec.get("Time"))
        except ValueError as exc:
            stats.add("rows_invalid")
            stats.issue(f"línea {idx}: {exc}")
            continue
        quotes = {}
        for key, column in columns.items():
            try:
                price = parse_float(rec.get(column))
            except ValueError:
                price = 0.0
            if price is None:
                continue
            if not price > 1.0:
                stats.add("odds_invalid")
                continue
            quotes[key] = price
        out.append(FDFixture(rec["Div"], match_date, kickoff, rec["HomeTeam"], rec["AwayTeam"],
                             rec.get("Referee") or None, quotes))
    return out, stats


def _enforce_consistency(values: dict[str, float | int | None], bad_block: bool, line_no: int,
                         stats: LoadStats) -> None:
    """Anula datos incoherentes en vez de cargarlos como válidos."""
    reasons = []
    for side in ("home", "away"):
        shots, on_target = values.get(f"{side}_shots"), values.get(f"{side}_shots_on_target")
        if shots is not None and on_target is not None and on_target > shots:
            reasons.append(f"{side}: tiros a puerta ({on_target}) > tiros ({shots})")
        ht, ft = values.get(f"{side}_goals_ht"), values.get(f"{side}_goals_ft")
        if ht is not None and ft is not None and ht > ft:
            values[f"{side}_goals_ht"] = None
            stats.add("values_inconsistent")
            stats.issue(f"línea {line_no}: {side}: goles al descanso ({ht}) > finales ({ft}); "
                        f"se anulan los del descanso")
    if bad_block or reasons:
        for field_name in BLOCK_FIELDS:
            values[field_name] = None
        stats.add("stat_blocks_discarded")
        stats.issue(f"línea {line_no}: bloque de estadísticas descartado (columnas inválidas o "
                    f"incoherentes{': ' + '; '.join(reasons) if reasons else ''})")


def _collect_odds(rec: dict[str, str], row: FDRow, odds_columns: dict[str, OddsColumnsConfig],
                  closing_suffix: str, stats: LoadStats) -> None:
    for bookmaker, cols in odds_columns.items():
        for kind, suffix in ((SnapshotKind.PRE_CLOSING, ""), (SnapshotKind.CLOSING, closing_suffix)):
            specs: list[tuple[MarketId, Selection, float | None, str]] = []
            if cols.h2h:
                specs += [(MarketId.MATCH_ODDS_1X2, sel, None, f"{cols.h2h}{suffix}{code}")
                          for sel, code in H2H_SUFFIX.items()]
            if cols.totals:
                specs += [(MarketId.TOTAL_GOALS, sel, TOTALS_LINE, f"{cols.totals}{suffix}{code}")
                          for sel, code in TOTALS_SUFFIX.items()]
            for market, selection, line, column in specs:
                raw = rec.get(column)
                if not raw:
                    continue
                try:
                    price = float(raw)
                except ValueError:
                    price = 0.0
                if price <= 1.0:
                    stats.add("odds_invalid")
                    continue
                row.odds.append(OddsQuote(bookmaker, kind, market, selection, line, price))


def load(parsed: FDParsed, ctx: LoadContext, *, league: LeagueConfig, season: str) -> LoadStats:
    stats = parsed.stats
    fd_cfg = ctx.config.sources.football_data
    tz = ZoneInfo(fd_cfg.kickoff_timezone)
    competition_id = ctx.competition_ids[league.code]
    start_year = int(season[:4])
    window = (date(start_year, 7, 1), date(start_year + 1, 8, 31))
    divisions = {r.division for r in parsed.rows if r.division}
    if divisions and divisions != {league.football_data_code}:
        stats.issue(f"columna Div={sorted(divisions)} distinta de {league.football_data_code}")
        if league.football_data_code not in divisions:
            raise ParseError(f"el fichero es de {sorted(divisions)}, no de {league.code}")

    for row in parsed.rows:
        if not window[0] <= row.match_date <= window[1]:
            stats.issue(f"línea {row.line_no}: fecha {row.match_date} fuera de la temporada {season}")
        home_id = ctx.resolver.resolve_team_primary(ctx.source, row.home, league.country)
        away_id = ctx.resolver.resolve_team_primary(ctx.source, row.away, league.country)
        if home_id is None or away_id is None:
            stats.add("rows_pending_entity")
            continue
        kickoff_utc = (datetime.combine(row.match_date, row.kickoff_local, tz).astimezone(UTC)
                       if row.kickoff_local else None)
        try:
            match = Match(competition_id=competition_id, season=season, match_date=row.match_date,
                          kickoff_utc=kickoff_utc, home_team_id=home_id, away_team_id=away_id,
                          source=ctx.source, fetched_at=ctx.fetched_at)
            match_id, is_new = writer.upsert_match(ctx.conn, match)
            stats.add("matches_new" if is_new else "matches_existing")
            stats.add("stats_changed", writer.upsert_match_stats(ctx.conn, MatchStats(
                match_id=match_id, source=ctx.source, fetched_at=ctx.fetched_at, **row.stats)))
        except ValidationError as exc:
            stats.add("rows_invalid")
            stats.issue(f"línea {row.line_no}: {exc.errors()[0]['msg']}")
            continue
        if row.referee:
            referee_id = ctx.resolver.resolve_referee(ctx.source, row.referee, creator=True)
            if referee_id is not None:
                writer.upsert_match_referee(ctx.conn, MatchReferee(
                    match_id=match_id, referee_id=referee_id, source=ctx.source,
                    fetched_at=ctx.fetched_at))
        # La fuente no publica el instante de captura: se usa la hora de inicio
        # (o medianoche local) y se marca captured_at_exact = False.
        captured = kickoff_utc or datetime.combine(row.match_date, time(0, 0), tz).astimezone(UTC)
        snapshots = []
        for q in row.odds:
            try:
                snapshots.append(OddsSnapshot(
                    match_id=match_id, bookmaker=q.bookmaker, market=q.market,
                    selection=q.selection, line=q.line, odds=q.odds, captured_at=captured,
                    captured_at_exact=False, snapshot_kind=q.kind, source=ctx.source,
                    fetched_at=ctx.fetched_at))
            except ValidationError:
                stats.add("odds_invalid")
        stats.add("odds_new", writer.insert_odds(ctx.conn, snapshots))
        stats.add("odds_seen", len(snapshots))

    check_invalid_share(stats, parsed.total_rows, ctx.config.ingest.max_invalid_row_share,
                        f"football-data {league.code} {season}")
    stats.add("rows", parsed.total_rows)
    return stats
