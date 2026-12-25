"""Esquema de config.yaml. Rechaza claves desconocidas y valores fuera de rango."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from footvalue.schemas.enums import (
    LINELESS_MARKETS,
    MARKET_SELECTIONS,
    DevigMethod,
    MarketId,
    Selection,
)

_SEASON_RE = re.compile(r"^(\d{4})-(\d{4})$")


# Los define footvalue/models/derived.py; aquí solo los nombres, para no importar los modelos.
EXTRA_MARKETS = frozenset({"goals_lines", "home_goals", "away_goals", "asian_handicap",
                           "both_teams_score", "double_chance", "draw_no_bet"})


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProjectConfig(StrictModel):
    name: str
    timezone: str


class PathsConfig(StrictModel):
    data_dir: Path
    raw_dir: Path
    manual_dir: Path
    logs_dir: Path
    reports_dir: Path
    backups_dir: Path
    models_dir: Path


class DatabaseConfig(StrictModel):
    engine: Literal["sqlite"]
    path: Path
    journal_mode: Literal["WAL", "DELETE"]
    foreign_keys: bool


class LoggingConfig(StrictModel):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"]
    file: Path
    format: str
    json_file: Path


class LeagueConfig(StrictModel):
    code: str = Field(min_length=1)
    name: str
    country: str
    tier: int = Field(ge=1)
    football_data_code: str
    understat_code: str | None
    api_football_id: int | None
    enabled: bool
    # Semántica de la fuente (football-data notes.txt), no correcciones:
    yellow_includes_second_yellow: bool  # Inglaterra/Escocia: False
    fouls_metric: Literal["fouls", "free_kicks_conceded"]  # F2, B1, G1: free_kicks_conceded

    @property
    def has_xg(self) -> bool:
        return self.understat_code is not None


class SeasonsConfig(StrictModel):
    first: str
    last: str

    @field_validator("first", "last")
    @classmethod
    def _season_format(cls, value: str) -> str:
        match = _SEASON_RE.match(value)
        if not match or int(match.group(2)) != int(match.group(1)) + 1:
            raise ValueError(f"temporada inválida '{value}': formato esperado AAAA-AAAA consecutivo")
        return value

    @model_validator(mode="after")
    def _ordered(self) -> SeasonsConfig:
        if self.first > self.last:
            raise ValueError("seasons.first debe ser anterior o igual a seasons.last")
        return self

    def as_list(self) -> list[str]:
        start, end = int(self.first[:4]), int(self.last[:4])
        return [f"{y}-{y + 1}" for y in range(start, end + 1)]


class BookmakerConfig(StrictModel):
    id: str = Field(pattern=r"^[a-z0-9_]+$")
    name: str
    football_data_prefix: str | None
    exchange_commission: float = Field(ge=0.0, le=0.2)


class BookmakersConfig(StrictModel):
    operating: list[BookmakerConfig] = Field(min_length=1)
    sharp: BookmakerConfig
    market_aggregates: list[str]

    @model_validator(mode="after")
    def _unique_ids(self) -> BookmakersConfig:
        ids = [b.id for b in self.operating]
        if len(ids) != len(set(ids)):
            raise ValueError("bookmakers.operating contiene ids duplicados")
        if self.sharp.football_data_prefix is None:
            raise ValueError("la casa sharp necesita football_data_prefix para el histórico")
        return self


class BankrollConfig(StrictModel):
    initial: float = Field(gt=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class StakingConfig(StrictModel):
    kelly_fraction: float = Field(gt=0, le=1)
    max_stake_pct: float = Field(gt=0, le=0.05)
    max_daily_exposure_pct: float = Field(gt=0, le=1)
    stake_rounding: float = Field(gt=0)
    min_stake: float = Field(ge=0)
    max_exposure_per_match_pct: float = Field(gt=0, le=1)
    max_exposure_per_team_pct: float = Field(gt=0, le=1)
    max_exposure_per_league_pct: float = Field(gt=0, le=1)
    max_exposure_per_market_pct: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def _caps_consistent(self) -> StakingConfig:
        if self.max_stake_pct > self.max_daily_exposure_pct:
            raise ValueError("max_stake_pct no puede superar max_daily_exposure_pct")
        return self


class GoalsModelConfig(StrictModel):
    prior_sd: float = Field(gt=0)
    use_rest: bool
    rest_cap_days: int = Field(ge=1)
    rho_bounds: tuple[float, float]


class CardsModelConfig(StrictModel):
    prior_sd_team: float = Field(gt=0)
    prior_sd_referee: float = Field(gt=0)
    use_fouls_offset: bool


class CornersModelConfig(StrictModel):
    prior_sd_team: float = Field(gt=0)
    use_pace: bool


class RecalibrationConfig(StrictModel):
    """Capa posterior al modelo (ADR 0009). Lista vacía = desactivada."""

    markets: list[MarketId]
    min_train_seasons: int = Field(ge=1)

    @model_validator(mode="after")
    def _only_markets_without_reference(self) -> RecalibrationConfig:
        if not set(self.markets) <= {MarketId.TOTAL_CARDS, MarketId.TOTAL_CORNERS}:
            raise ValueError("model.recalibration.markets solo admite total_cards y total_corners")
        return self


class ModelConfig(StrictModel):
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    seed: int
    time_decay_half_life_days: float = Field(gt=0)
    min_weight: float = Field(gt=0, lt=1)
    xg_min_matches: int = Field(ge=0)
    xg_weight: float = Field(ge=0, le=1)
    dixon_coles: bool
    max_count: int = Field(ge=10)
    goals: GoalsModelConfig
    cards: CardsModelConfig
    corners: CornersModelConfig
    recalibration: RecalibrationConfig


class MarketConfig(StrictModel):
    id: MarketId
    enabled: bool
    selections: list[Selection] = Field(min_length=2)
    lines: list[float]
    devig_method: DevigMethod
    ev_threshold: float = Field(ge=0, le=0.5)
    betting_enabled: bool
    min_odds: float = Field(gt=1)
    max_odds: float = Field(gt=1)

    @model_validator(mode="after")
    def _coherent(self) -> MarketConfig:
        if self.min_odds >= self.max_odds:
            raise ValueError(f"{self.id}: min_odds debe ser menor que max_odds")
        if set(self.selections) != MARKET_SELECTIONS[self.id]:
            raise ValueError(f"selecciones inválidas para {self.id}")
        if self.id in LINELESS_MARKETS:
            if self.lines:
                raise ValueError(f"{self.id} no admite líneas")
        else:
            if not self.lines:
                raise ValueError(f"{self.id} necesita al menos una línea")
            for line in self.lines:
                if line <= 0 or (line * 2) % 2 != 1:
                    raise ValueError(f"línea {line} en {self.id}: solo líneas x.5 en el MVP")
        return self


class RiskConfig(StrictModel):
    timezone: str
    daily_stop_loss_pct: float = Field(gt=0, le=1)
    weekly_stop_loss_pct: float = Field(gt=0, le=1)
    max_drawdown_pct: float = Field(gt=0, le=1)
    losing_streak: int = Field(ge=1)
    cooldown_hours: float = Field(ge=0)
    clv_window: int = Field(ge=1)
    clv_stop_threshold: float


class ValueConfig(StrictModel):
    signal_on: Literal["shrunk", "raw"]
    calibration_min_n: int = Field(ge=30)
    calibration_max_ev: float = Field(gt=0)
    default_shrink_slope: float = Field(ge=0, le=1)
    default_shrink_intercept: float


class UiConfig(StrictModel):
    default_bookmaker: str
    reference_bookmaker: str = Field(pattern=r"^[a-z0-9_]+$")
    sample_window_days: int = Field(ge=30)
    top_features: int = Field(ge=1, le=20)
    reject_reasons: list[str] = Field(min_length=1)


class CardsCountingConfig(StrictModel):
    yellow: int = Field(ge=0)
    red: int = Field(ge=0)
    uk_second_yellow_share: float | None = Field(default=None, ge=0, le=1)


class ConfidenceConfig(StrictModel):
    min_team_matches_green: int = Field(ge=1)
    min_team_matches_amber: int = Field(ge=1)
    max_sharp_deviation_green: float = Field(gt=0, lt=1)
    max_sharp_deviation_amber: float = Field(gt=0, lt=1)

    @model_validator(mode="after")
    def _ordered(self) -> ConfidenceConfig:
        if self.min_team_matches_amber > self.min_team_matches_green:
            raise ValueError("min_team_matches_amber debe ser <= min_team_matches_green")
        if self.max_sharp_deviation_green > self.max_sharp_deviation_amber:
            raise ValueError("max_sharp_deviation_green debe ser <= max_sharp_deviation_amber")
        return self


class RetryConfig(StrictModel):
    max_attempts: int = Field(ge=1)
    backoff_base_seconds: float = Field(gt=0)
    backoff_max_seconds: float = Field(gt=0)


class HttpConfig(StrictModel):
    default_rate_limit_seconds: float = Field(gt=0)
    timeout_seconds: float = Field(gt=0)
    user_agent_template: str
    contact_env: str
    retry: RetryConfig
    circuit_breaker_failures: int = Field(ge=1)

    @field_validator("user_agent_template")
    @classmethod
    def _identifiable(cls, value: str) -> str:
        if "{contact}" not in value or "{version}" not in value:
            raise ValueError("user_agent_template debe incluir {version} y {contact}")
        return value


class OddsColumnsConfig(StrictModel):
    """Prefijos de columna de football-data para una casa (notes.txt)."""

    h2h: str | None  # 1X2: <h2h>H, <h2h>D, <h2h>A
    totals: str | None  # O/U 2.5: <totals>>2.5, <totals><2.5


class FootballDataSource(StrictModel):
    enabled: bool
    base_url: str = Field(pattern=r"^https://")
    url_template: str
    fixtures_url: str = Field(pattern=r"^https://")
    rate_limit_seconds: float | None = Field(default=None, gt=0)
    kickoff_timezone: str
    refresh_after_hours: float = Field(gt=0)
    closing_suffix: str = Field(min_length=1)
    odds_columns: dict[str, OddsColumnsConfig] = Field(min_length=1)

    @field_validator("url_template")
    @classmethod
    def _placeholders(cls, value: str) -> str:
        for key in ("{base_url}", "{season_code}", "{league_code}"):
            if key not in value:
                raise ValueError(f"url_template debe incluir {key}")
        return value


class UnderstatSource(StrictModel):
    enabled: bool
    base_url: str = Field(pattern=r"^https://")
    warmup_path: str
    league_path: str
    match_path: str
    request_headers: dict[str, str]
    rate_limit_seconds: float | None = Field(default=None, gt=0)
    cache_ttl_hours: float = Field(gt=0)
    max_match_pages_per_run: int = Field(ge=0)
    unavailable_markers: list[str]


class ApiFootballSource(StrictModel):
    enabled: bool
    base_url: str = Field(pattern=r"^https://")
    api_key_env: str
    api_key_header: str
    daily_request_limit: int = Field(ge=1)
    rate_limit_seconds: float | None = Field(default=None, gt=0)
    refresh_after_hours: float = Field(gt=0)
    lineups_days_back: int = Field(ge=0)
    allowed_seasons: list[str] | None = None
    card_events_per_run: int = Field(ge=0)
    suspension_keywords: list[str]


class ManualSource(StrictModel):
    enabled: bool


class OddsPapiTournament(StrictModel):
    id: int
    name: str      # tal como lo llama el proveedor: si no coincide, la liga no se usa
    category: str  # país, en el formato del proveedor


class OddsPapiConfig(StrictModel):
    """Intermediario que publica las cuotas de Winamax España (ADR 0011)."""

    base_url: str = Field(pattern=r"^https://")
    api_key_env: str
    monthly_request_limit: int = Field(ge=1)
    rate_limit_seconds: float = Field(gt=0)
    catalog_ttl_days: float = Field(gt=0)
    tournaments_per_request: int = Field(ge=1, le=5)
    tournaments: dict[str, OddsPapiTournament]
    bookmakers: dict[str, str]  # id de casa en footvalue -> nombre en el proveedor
    reference: str              # casa sharp, leída en la misma pasada


class SourcesConfig(StrictModel):
    football_data: FootballDataSource
    understat: UnderstatSource
    api_football: ApiFootballSource
    manual: ManualSource
    oddspapi: OddsPapiConfig


class BackupConfig(StrictModel):
    keep_last: int = Field(ge=1)
    include_raw: bool


class HealthConfig(StrictModel):
    source_max_days_without_new_data: dict[str, int]
    league_max_days_without_match: int = Field(ge=1)
    in_season_months: list[int]

    @field_validator("in_season_months")
    @classmethod
    def _months(cls, value: list[int]) -> list[int]:
        if not value or any(m < 1 or m > 12 for m in value):
            raise ValueError("in_season_months: meses entre 1 y 12")
        return value


class IngestConfig(StrictModel):
    max_invalid_row_share: float = Field(ge=0, le=1)


class EntityMatchingConfig(StrictModel):
    auto_accept_score: float = Field(gt=0, le=100)
    review_min_score: float = Field(gt=0, le=100)
    fixture_min_votes: int = Field(ge=1)
    fixture_min_share: float = Field(gt=0.5, le=1)
    fixture_date_tolerance_days: int = Field(ge=0, le=3)
    strip_tokens: list[str]

    @model_validator(mode="after")
    def _ordered(self) -> EntityMatchingConfig:
        if self.review_min_score >= self.auto_accept_score:
            raise ValueError("review_min_score debe ser menor que auto_accept_score")
        return self


class NullPolicyConfig(StrictModel):
    strategy: Literal["median"]
    flag_suffix: str
    group_by: list[str]


class TuningConfig(StrictModel):
    validation_seasons: int = Field(ge=1)
    prior_sd: list[float] = Field(min_length=1)
    half_life_days: list[float] = Field(min_length=1)


class BacktestConfig(StrictModel):
    scheme: Literal["temporal"]  # validación aleatoria prohibida
    min_train_seasons: int = Field(ge=1)
    refit_every_days: int = Field(ge=1)
    workers: int = Field(ge=1)
    reliability_bins: int = Field(ge=2)
    blend_weight_grid_step: float = Field(gt=0, le=0.5)
    odds_buckets: list[float] = Field(min_length=2)
    sharp_candidates: list[str] = Field(min_length=1)
    tuning: TuningConfig


class EvaluationConfig(StrictModel):
    min_bets_per_market: int = Field(ge=1)
    sharp_close_priority: list[str] = Field(min_length=1)
    drift_z: float = Field(gt=0)
    confidence_level: float = Field(gt=0, lt=1)
    bootstrap_samples: int = Field(ge=100)


class OpsConfig(StrictModel):
    daily_retries: int = Field(ge=0)
    daily_retry_wait_seconds: float = Field(ge=0)


class ExtraMarketsConfig(StrictModel):
    """Mercados derivados del marcador (ADR 0014): solo en papel, sin dinero."""

    enabled: bool
    types: dict[str, str]            # mercado -> tipo de mercado en el proveedor
    informative: dict[MarketId, str]  # se comparan con la referencia, pero nunca dan señal
    exam_from: str                   # temporadas desde las que se examina el cálculo
    ev_threshold: float = Field(ge=0, le=0.5)
    min_odds: float = Field(gt=1)
    max_odds: float = Field(gt=1)

    @model_validator(mode="after")
    def _known(self) -> ExtraMarketsConfig:
        if not set(self.types) <= EXTRA_MARKETS:
            raise ValueError(f"extra_markets.types solo admite {', '.join(sorted(EXTRA_MARKETS))}")
        if not set(self.informative) <= {MarketId.TOTAL_CARDS, MarketId.TOTAL_CORNERS}:
            raise ValueError("extra_markets.informative solo admite total_cards y total_corners")
        if self.min_odds >= self.max_odds:
            raise ValueError("extra_markets: min_odds debe ser menor que max_odds")
        return self


class ScannerConfig(StrictModel):
    enabled: bool
    bookmaker: str
    leagues: list[str]               # por orden de preferencia
    max_groups_per_scan: int = Field(ge=1)  # peticiones por pasada = 2 × grupos
    markets: dict[MarketId, str]     # mercado -> nombre del tipo de mercado en el proveedor
    horizon_hours: float = Field(gt=0)
    interval_minutes: int = Field(ge=5)
    kickoff_tolerance_minutes: int = Field(ge=0, le=180)
    max_reference_gap_minutes: float = Field(gt=0)
    max_plausible_ev: float = Field(gt=0, le=1)
    extra_markets: ExtraMarketsConfig

    @model_validator(mode="after")
    def _only_markets_with_reference(self) -> ScannerConfig:
        if not set(self.markets) <= {MarketId.MATCH_ODDS_1X2, MarketId.TOTAL_GOALS}:
            raise ValueError("scanner.markets solo admite match_odds_1x2 y total_goals")
        return self


class TelegramConfig(StrictModel):
    enabled: bool
    base_url: str = Field(pattern=r"^https://")
    token_env: str
    chat_env: str
    max_per_run: int = Field(ge=1)


class AlertsConfig(StrictModel):
    telegram: TelegramConfig


class AccessConfig(StrictModel):
    max_attempts: int = Field(ge=1)
    lock_seconds: int = Field(ge=1)
    session_minutes: int = Field(ge=1)


class TennisConfig(StrictModel):
    enabled: bool
    folder: str                      # dentro de paths.manual_dir
    warmup_years: int = Field(ge=1)  # años que solo sirven para arrancar el rating
    min_player_matches: int = Field(ge=1)
    ev_threshold: float = Field(ge=0, le=0.5)


class HouseColumns(OddsColumnsConfig):
    """Casa con cuotas históricas en football-data (solo para validar)."""

    name: str


class ValidationConfig(StrictModel):
    test_from: str = Field(pattern=r"^\d{4}-\d{4}$")  # primera temporada de la prueba oficial
    min_signals: int = Field(ge=30)       # por debajo: evidencia insuficiente
    target_edge: float = Field(gt=0, lt=1)  # ventaja para calcular cuántas apuestas harían falta
    overdue_days: int = Field(ge=1)       # sin resultado pasados estos días: avisar
    max_bias: float = Field(gt=0, lt=1)   # desvío medio de probabilidad tolerado
    max_slope_error: float = Field(gt=0, lt=1)
    houses: dict[str, HouseColumns] = Field(min_length=1)


class AppConfig(StrictModel):
    project: ProjectConfig
    paths: PathsConfig
    database: DatabaseConfig
    logging: LoggingConfig
    leagues: list[LeagueConfig] = Field(min_length=1)
    seasons: SeasonsConfig
    bookmakers: BookmakersConfig
    bankroll: BankrollConfig
    staking: StakingConfig
    risk: RiskConfig
    value: ValueConfig
    model: ModelConfig
    markets: list[MarketConfig] = Field(min_length=1)
    cards_counting: CardsCountingConfig
    ui: UiConfig
    confidence: ConfidenceConfig
    http: HttpConfig
    sources: SourcesConfig
    ingest: IngestConfig
    backup: BackupConfig
    health: HealthConfig
    entity_matching: EntityMatchingConfig
    null_policy: NullPolicyConfig
    backtest: BacktestConfig
    evaluation: EvaluationConfig
    ops: OpsConfig
    scanner: ScannerConfig
    alerts: AlertsConfig
    access: AccessConfig
    tennis: TennisConfig
    validation: ValidationConfig

    @model_validator(mode="after")
    def _cross_checks(self) -> AppConfig:
        codes = [lg.code for lg in self.leagues]
        if len(codes) != len(set(codes)):
            raise ValueError("leagues contiene códigos duplicados")
        market_ids = [m.id for m in self.markets]
        if len(market_ids) != len(set(market_ids)):
            raise ValueError("markets contiene mercados duplicados")
        if self.bookmakers.sharp.id not in self.sources.football_data.odds_columns:
            raise ValueError("la casa sharp debe figurar en sources.football_data.odds_columns")
        if self.backtest.min_train_seasons >= len(self.seasons.as_list()):
            raise ValueError("backtest.min_train_seasons deja sin temporadas de validación")
        if self.validation.test_from not in self.seasons.as_list():
            raise ValueError("validation.test_from debe ser una temporada de seasons")
        if set(self.validation.houses) & set(self.sources.football_data.odds_columns):
            raise ValueError("validation.houses no puede repetir una casa de odds_columns")
        if self.scanner.extra_markets.exam_from not in self.seasons.as_list() \
                or self.scanner.extra_markets.exam_from <= self.validation.test_from:
            raise ValueError("scanner.extra_markets.exam_from debe ser una temporada de seasons "
                             "posterior a validation.test_from")
        if self.scanner.bookmaker not in {b.id for b in self.bookmakers.operating}:
            raise ValueError("scanner.bookmaker debe ser una casa de bookmakers.operating")
        if self.scanner.bookmaker not in self.sources.oddspapi.bookmakers:
            raise ValueError("scanner.bookmaker debe figurar en sources.oddspapi.bookmakers")
        if not set(self.scanner.leagues) <= set(self.sources.oddspapi.tournaments) & set(codes):
            raise ValueError("scanner.leagues: cada liga debe estar en leagues y en "
                             "sources.oddspapi.tournaments")
        return self

    @property
    def enabled_leagues(self) -> list[LeagueConfig]:
        return [lg for lg in self.leagues if lg.enabled]

    def league(self, code: str) -> LeagueConfig:
        for lg in self.leagues:
            if lg.code == code:
                return lg
        raise KeyError(f"liga no configurada: {code}")

    def market(self, market_id: MarketId) -> MarketConfig:
        for m in self.markets:
            if m.id == market_id:
                return m
        raise KeyError(f"mercado no configurado: {market_id}")
