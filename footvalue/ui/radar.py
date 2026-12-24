"""Radar: próximos partidos y cuota mínima que debe pagar tu casa para que haya señal.

Lee el fichero público de próximos partidos de football-data (media del mercado
pre-cierre, la referencia de la ADR 0003). NO consulta tu casa de apuestas: tú
comparas. No escribe nada en la base.

La cuota mínima usa las mismas reglas que la ficha (devig, mezcla, encogimiento,
umbral y rango de cuotas). No mira tu bankroll ni los bloqueos de riesgo: eso lo
hace la ficha con la cuota real.
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

from footvalue.calibration.devig import devig
from footvalue.calibration.recalibrate import load_recalibration
from footvalue.ingest.entities import RESOLVED, external_key
from footvalue.ingest.http import HttpClient, classify_status
from footvalue.ingest.parsers.football_data import TOTALS_LINE, FDFixture, parse_fixtures
from footvalue.ingest.sources import validate_football_data
from footvalue.models.production import LeagueModels, price_match
from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import MarketId
from footvalue.ui.service import SELECTIONS, blend_weights, semaphore
from footvalue.valuation import calibration as cal
from footvalue.valuation.ev import expected_value

SOURCE = "football_data"
REFERENCE = "market_avg"  # ADR 0003: media del mercado, no la máxima
ODDS_STEP = 100           # las cuotas se mueven de céntimo en céntimo

ModelsFor = Callable[[str], LeagueModels]


@dataclass(frozen=True)
class RadarMatch:
    league: str
    kickoff: datetime | None  # con zona horaria del usuario (config: risk.timezone)
    fixture: FDFixture
    home_id: int | None
    away_id: int | None
    referee_id: int | None


@dataclass(frozen=True)
class RadarPrice:
    market: str
    selection: str
    line: float | None
    reference: float | None  # media del mercado (None en tarjetas)
    p_final: float
    min_odds: float | None   # None = ninguna cuota admitida daría señal
    semaphore: str | None = None


@dataclass
class FixturesFile:
    fixtures: list[FDFixture]
    updated_at: datetime | None
    invalid_rows: int = 0
    issues: list[str] = field(default_factory=list)


def fetch_fixtures(client: HttpClient, config: AppConfig) -> FixturesFile:
    """Descarga y lee los próximos partidos. Lanza FetchError o ParseError si no se puede."""
    src = config.sources.football_data
    resp = client.get(src.fixtures_url, headers=None, timeout=config.http.timeout_seconds)
    error = classify_status(resp.status) or validate_football_data(resp)
    if error is not None:
        raise error
    fixtures, stats = parse_fixtures(resp.content, odds=src.odds_columns[REFERENCE])
    return FixturesFile(fixtures, _last_modified(resp.headers), stats.counts["rows_invalid"],
                        stats.issues)


def _last_modified(headers) -> datetime | None:
    raw = next((v for k, v in headers.items() if k.lower() == "last-modified"), None)
    try:
        return parsedate_to_datetime(raw).astimezone(UTC) if raw else None
    except ValueError:
        return None


def upcoming(fixtures: list[FDFixture], config: AppConfig, conn: sqlite3.Connection,
             now: datetime) -> list[RadarMatch]:
    """Partidos de tus ligas que aún no han empezado, por orden de inicio."""
    leagues = {lg.football_data_code: lg for lg in config.enabled_leagues}
    source_tz = ZoneInfo(config.sources.football_data.kickoff_timezone)
    user_tz = ZoneInfo(config.risk.timezone)
    out = []
    for fx in fixtures:
        league = leagues.get(fx.division)
        if league is None:
            continue
        kickoff = None
        if fx.kickoff_local is not None:
            kickoff = datetime.combine(fx.match_date, fx.kickoff_local, source_tz).astimezone(user_tz)
            if kickoff <= now:
                continue
        elif fx.match_date < now.astimezone(source_tz).date():
            continue
        out.append(RadarMatch(
            league.code, kickoff, fx,
            _known_id(conn, "team", external_key(context=league.country, name=fx.home)),
            _known_id(conn, "team", external_key(context=league.country, name=fx.away)),
            _known_id(conn, "referee", external_key(name=fx.referee)) if fx.referee else None))
    return sorted(out, key=lambda m: (m.fixture.match_date, m.kickoff is None,
                                      m.kickoff or now, m.league, m.fixture.home))


def _known_id(conn: sqlite3.Connection, entity_type: str, key: str) -> int | None:
    """Solo consulta: el radar nunca crea equipos ni árbitros."""
    row = conn.execute("SELECT internal_id, status FROM entity_map WHERE source = ? AND "
                       "entity_type = ? AND external_key = ?", (SOURCE, entity_type, key)).fetchone()
    return row["internal_id"] if row and row["status"] in RESOLVED else None


def min_signal_odds(p: float, market: str, config: AppConfig, calibration: dict | None,
                    commission: float = 0.0) -> float | None:
    """Menor cuota a partir de la cual hay señal con ESA y con todas las mayores del rango.

    El encogimiento cambia por tramos de cuota, así que la señal puede aparecer y
    desaparecer al subir; se baja desde el máximo para que «esta cuota o más» sea cierto.
    """
    mcfg = config.market(MarketId(market))
    if not mcfg.betting_enabled:
        return None
    threshold = cal.threshold_for(calibration, market, config)[0]
    best = None
    lowest = math.ceil(round(mcfg.min_odds * ODDS_STEP, 6))
    highest = math.floor(round(mcfg.max_odds * ODDS_STEP, 6))
    for cents in range(highest, lowest - 1, -1):
        odds = cents / ODDS_STEP
        ev = expected_value(p, odds, commission)
        if config.value.signal_on == "shrunk":
            ev = cal.shrinkage_for(calibration, market, odds, config).apply(ev)
        if ev < threshold:
            break
        best = odds
    return best


def _commission(config: AppConfig) -> float:
    return next((b.exchange_commission for b in config.bookmakers.operating
                 if b.id == config.ui.default_bookmaker), 0.0)


def market_prices(match: RadarMatch, config: AppConfig, calibration: dict | None,
                  models_for: ModelsFor) -> list[RadarPrice]:
    """1X2 y goles, con la media del mercado como referencia. Un mercado con cuotas
    incompletas se omite. Los modelos solo se piden si la mezcla los usa (w > 0)."""
    weights = blend_weights(config)
    out = []
    for market in (MarketId.MATCH_ODDS_1X2, MarketId.TOTAL_GOALS):
        mcfg = config.market(market)
        line = TOTALS_LINE if market is MarketId.TOTAL_GOALS else None
        sels = SELECTIONS[market.value]
        reference = [match.fixture.odds.get((market, s)) for s in sels]
        if not mcfg.enabled or None in reference or (line is not None and line not in mcfg.lines):
            continue
        p_final = dict(zip(sels, map(float, devig(reference, mcfg.devig_method.value))))
        w = weights.get(market.value, 1.0)
        if w > 0:
            if match.home_id is None or match.away_id is None:
                continue
            p_model = {p.selection: p.p_model for p in _model_prices(match, config, models_for)
                       if p.market == market.value and p.line == line}
            p_final = {s: w * p_model[s] + (1 - w) * p_final[s] for s in sels}
        out += [RadarPrice(market.value, s, line, ref, p_final[s],
                           min_signal_odds(p_final[s], market.value, config, calibration,
                                           _commission(config)))
                for s, ref in zip(sels, reference)]
    return out


def card_prices(match: RadarMatch, config: AppConfig, calibration: dict | None,
                models_for: ModelsFor) -> list[RadarPrice]:
    """Tarjetas: precio solo del modelo (ADR 0005). Vacío si no se reconoce a los equipos."""
    market = MarketId.TOTAL_CARDS.value
    if (match.home_id is None or match.away_id is None
            or not config.market(MarketId.TOTAL_CARDS).enabled):
        return []
    teams = models_for(match.league).team_matches
    sample = min(teams.get(match.home_id, 0), teams.get(match.away_id, 0))
    level = semaphore(config, sample, None, market)[0]
    return [RadarPrice(market, p.selection, p.line, None, p.p_model,
                       min_signal_odds(p.p_model, market, config, calibration, _commission(config)),
                       level)
            for p in _model_prices(match, config, models_for) if p.market == market]


def _model_prices(match: RadarMatch, config: AppConfig, models_for: ModelsFor):
    return price_match(models_for(match.league), match.home_id, match.away_id, config,
                       match.referee_id, recalibration=load_recalibration(config))
