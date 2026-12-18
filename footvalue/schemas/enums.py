"""Vocabularios cerrados compartidos por esquemas, base de datos y UI."""

from enum import StrEnum


class Source(StrEnum):
    FOOTBALL_DATA = "football_data"
    UNDERSTAT = "understat"
    API_FOOTBALL = "api_football"
    MANUAL = "manual"
    UI = "ui"


class MarketId(StrEnum):
    MATCH_ODDS_1X2 = "match_odds_1x2"
    TOTAL_GOALS = "total_goals"
    TOTAL_CARDS = "total_cards"
    TOTAL_CORNERS = "total_corners"


class Selection(StrEnum):
    HOME = "home"
    DRAW = "draw"
    AWAY = "away"
    OVER = "over"
    UNDER = "under"


class DevigMethod(StrEnum):
    SHIN = "shin"
    MULTIPLICATIVE = "multiplicative"
    LOGARITHMIC = "logarithmic"
    POWER = "power"


class SnapshotKind(StrEnum):
    OPENING = "opening"
    PRE_CLOSING = "pre_closing"  # football-data: viernes/martes por la tarde
    CLOSING = "closing"
    INTRADAY = "intraday"
    MANUAL = "manual"


class EntityType(StrEnum):
    COMPETITION = "competition"
    TEAM = "team"
    PLAYER = "player"
    REFEREE = "referee"


class MappingStatus(StrEnum):
    AUTO = "auto"
    CONFIRMED = "confirmed"
    PENDING_REVIEW = "pending_review"
    REJECTED = "rejected"


class MatchMethod(StrEnum):
    EXACT = "exact"
    FIXTURES = "fixtures"
    FUZZY = "fuzzy"
    CREATED = "created"
    MANUAL = "manual"


class ParseStatus(StrEnum):
    PENDING = "pending"
    PARSED = "parsed"
    ERROR = "error"


class AbsenceKind(StrEnum):
    INJURY = "injury"
    SUSPENSION = "suspension"


class DecisionAction(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class BetOutcome(StrEnum):
    WIN = "win"
    LOSS = "loss"
    VOID = "void"
    HALF_WIN = "half_win"
    HALF_LOSS = "half_loss"


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


# Selecciones válidas por mercado (fuente única para validadores).
MARKET_SELECTIONS: dict[MarketId, frozenset[Selection]] = {
    MarketId.MATCH_ODDS_1X2: frozenset({Selection.HOME, Selection.DRAW, Selection.AWAY}),
    MarketId.TOTAL_GOALS: frozenset({Selection.OVER, Selection.UNDER}),
    MarketId.TOTAL_CARDS: frozenset({Selection.OVER, Selection.UNDER}),
    MarketId.TOTAL_CORNERS: frozenset({Selection.OVER, Selection.UNDER}),
}

# Mercados sin línea (el resto exige línea).
LINELESS_MARKETS: frozenset[MarketId] = frozenset({MarketId.MATCH_ODDS_1X2})


class RiskEventKind(StrEnum):
    KILL_ON = "kill_on"
    KILL_OFF = "kill_off"
    STOP_DAILY = "stop_daily"
    STOP_WEEKLY = "stop_weekly"
    STOP_DRAWDOWN = "stop_drawdown"
    STOP_CLV = "stop_clv"
    COOLDOWN = "cooldown"


class AccountStatus(StrEnum):
    NORMAL = "normal"
    LIMITED = "limited"
    CLOSED = "closed"
