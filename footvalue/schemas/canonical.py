"""Filas del esquema canónico. Cada modelo refleja 1:1 una tabla de la base.

Los tests comprueban que los campos coinciden con las columnas de la migración,
así que cualquier cambio de esquema exige tocar ambos lados.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, ClassVar

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from footvalue.schemas.enums import (
    AccountStatus,
    RiskEventKind,
    LINELESS_MARKETS,
    MARKET_SELECTIONS,
    AbsenceKind,
    BetOutcome,
    DecisionAction,
    EntityType,
    JobStatus,
    MappingStatus,
    MarketId,
    MatchMethod,
    ParseStatus,
    Selection,
    SnapshotKind,
    Source,
)

NNInt = Annotated[int, Field(ge=0)]


class CanonicalRow(BaseModel):
    """Base: sin claves extra, validación también al asignar."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)
    table: ClassVar[str]


class RawRow(CanonicalRow):
    """Fila de crudo: siempre con procedencia."""

    source: Source
    fetched_at: AwareDatetime


def _check_market_selection_line(market: MarketId, selection: Selection, line: float | None) -> None:
    if selection not in MARKET_SELECTIONS[market]:
        raise ValueError(f"selección '{selection}' no válida para el mercado '{market}'")
    if market in LINELESS_MARKETS and line is not None:
        raise ValueError(f"el mercado '{market}' no lleva línea")
    if market not in LINELESS_MARKETS and line is None:
        raise ValueError(f"el mercado '{market}' necesita línea")


# --------------------------------------------------------------- entidades
class Competition(CanonicalRow):
    table: ClassVar[str] = "competitions"
    competition_id: int | None = None
    code: str
    name: str
    country: str
    tier: int = Field(ge=1)


class Team(CanonicalRow):
    table: ClassVar[str] = "teams"
    team_id: int | None = None
    canonical_name: str = Field(min_length=1)
    country: str | None = None
    created_at: AwareDatetime


class Player(CanonicalRow):
    table: ClassVar[str] = "players"
    player_id: int | None = None
    canonical_name: str = Field(min_length=1)
    birth_date: date | None = None
    created_at: AwareDatetime


class Referee(CanonicalRow):
    table: ClassVar[str] = "referees"
    referee_id: int | None = None
    canonical_name: str = Field(min_length=1)
    created_at: AwareDatetime


class EntityMapEntry(CanonicalRow):
    table: ClassVar[str] = "entity_map"
    entity_map_id: int | None = None
    source: Source
    entity_type: EntityType
    external_key: str = Field(pattern=r"^(id|name):.+")
    external_name: str = Field(min_length=1)
    external_id: str | None = None
    internal_id: int | None = None
    suggested_id: int | None = None
    match_score: float | None = Field(default=None, ge=0, le=100)
    match_method: MatchMethod | None = None
    status: MappingStatus
    created_at: AwareDatetime
    reviewed_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _resolved_has_id(self) -> EntityMapEntry:
        resolved = self.status in (MappingStatus.AUTO, MappingStatus.CONFIRMED)
        if resolved and self.internal_id is None:
            raise ValueError("un mapeo auto/confirmed necesita internal_id")
        return self


# --------------------------------------------------------------- partidos
class Match(RawRow):
    table: ClassVar[str] = "matches"
    match_id: int | None = None
    competition_id: int
    season: str = Field(pattern=r"^\d{4}-\d{4}$")
    match_date: date
    kickoff_utc: AwareDatetime | None = None
    home_team_id: int
    away_team_id: int

    @model_validator(mode="after")
    def _distinct_teams(self) -> Match:
        if self.home_team_id == self.away_team_id:
            raise ValueError("local y visitante no pueden ser el mismo equipo")
        return self


class MatchReferee(RawRow):
    table: ClassVar[str] = "match_referees"
    match_id: int
    referee_id: int


class MatchStats(RawRow):
    table: ClassVar[str] = "match_stats"
    match_id: int
    home_goals_ft: NNInt | None = None
    away_goals_ft: NNInt | None = None
    home_goals_ht: NNInt | None = None
    away_goals_ht: NNInt | None = None
    home_shots: NNInt | None = None
    away_shots: NNInt | None = None
    home_shots_on_target: NNInt | None = None
    away_shots_on_target: NNInt | None = None
    home_corners: NNInt | None = None
    away_corners: NNInt | None = None
    home_fouls: NNInt | None = None
    away_fouls: NNInt | None = None
    home_yellow: NNInt | None = None
    away_yellow: NNInt | None = None
    home_red: NNInt | None = None
    away_red: NNInt | None = None
    home_xg: float | None = Field(default=None, ge=0)
    away_xg: float | None = Field(default=None, ge=0)


class Shot(RawRow):
    table: ClassVar[str] = "shots"
    shot_id: int | None = None
    match_id: int
    team_id: int
    player_id: int | None = None
    external_shot_id: str
    minute: NNInt | None = None
    xg: float = Field(ge=0, le=1)
    result: str | None = None
    situation: str | None = None
    shot_type: str | None = None


class PlayerMatchStats(RawRow):
    table: ClassVar[str] = "player_match_stats"
    match_id: int
    player_id: int
    team_id: int
    minutes: NNInt | None = None
    goals: NNInt | None = None
    assists: NNInt | None = None
    shots: NNInt | None = None
    shots_on_target: NNInt | None = None
    xg: float | None = Field(default=None, ge=0)
    xa: float | None = Field(default=None, ge=0)
    key_passes: NNInt | None = None
    fouls_committed: NNInt | None = None
    fouls_drawn: NNInt | None = None
    yellow: NNInt | None = None
    red: NNInt | None = None


class Lineup(RawRow):
    table: ClassVar[str] = "lineups"
    match_id: int
    player_id: int
    team_id: int
    is_starter: bool
    position: str | None = None


class InjurySuspension(RawRow):
    table: ClassVar[str] = "injuries_suspensions"
    absence_id: int | None = None
    player_id: int
    team_id: int
    match_id: int | None = None
    kind: AbsenceKind
    reason: str | None = None
    start_date: date | None = None
    expected_return: date | None = None


# --------------------------------------------------------------- cuotas
class OddsSnapshot(RawRow):
    table: ClassVar[str] = "odds_snapshots"
    snapshot_id: int | None = None
    match_id: int
    bookmaker: str = Field(min_length=1)
    market: MarketId
    selection: Selection
    line: float | None = None
    odds: float = Field(gt=1.0)
    captured_at: AwareDatetime
    captured_at_exact: bool = True
    snapshot_kind: SnapshotKind

    @model_validator(mode="after")
    def _coherent(self) -> OddsSnapshot:
        _check_market_selection_line(self.market, self.selection, self.line)
        return self


# --------------------------------------------------------------- modelo y decisiones
class ModelOutput(CanonicalRow):
    table: ClassVar[str] = "model_outputs"
    output_id: int | None = None
    match_id: int
    market: MarketId
    selection: Selection
    line: float | None = None
    p_model: float = Field(ge=0, le=1)
    p_sharp: float | None = Field(default=None, ge=0, le=1)
    p_final: float = Field(gt=0, lt=1)
    blend_weight: float = Field(ge=0, le=1)
    fair_odds: float = Field(gt=1.0)
    sample_size: NNInt | None = None
    sharp_deviation: float | None = None
    top_features_json: str | None = None
    model_version: str
    config_version: str
    created_at: AwareDatetime
    dataset_hash: str | None = None

    @model_validator(mode="after")
    def _coherent(self) -> ModelOutput:
        _check_market_selection_line(self.market, self.selection, self.line)
        return self


class Decision(CanonicalRow):
    table: ClassVar[str] = "decisions"
    decision_id: int | None = None
    output_id: int
    snapshot_id: int
    bookmaker: str = Field(min_length=1)
    odds_offered: float = Field(gt=1.0)
    ev: float
    ev_shrunk: float
    stake_suggested: float = Field(ge=0)
    stake_real: float | None = Field(default=None, ge=0)
    action: DecisionAction
    reject_reason: str | None = None
    decided_at: AwareDatetime
    model_version: str
    config_version: str

    @model_validator(mode="after")
    def _reason_on_reject(self) -> Decision:
        if self.action == DecisionAction.REJECTED and not (self.reject_reason or "").strip():
            raise ValueError("un rechazo necesita motivo")
        return self


class BetResult(CanonicalRow):
    table: ClassVar[str] = "results"
    result_id: int | None = None
    decision_id: int
    outcome: BetOutcome
    settled_at: AwareDatetime
    settlement_source: str = Field(default="manual", pattern=r"^(auto|manual)$")


# --------------------------------------------------------------- ingesta
class IngestJob(CanonicalRow):
    table: ClassVar[str] = "ingest_jobs"
    job_id: int | None = None
    source: Source
    job_key: str = Field(min_length=1)
    url: str | None = None
    status: JobStatus
    attempts: int = Field(default=0, ge=0)
    last_error: str | None = None
    next_attempt_at: AwareDatetime | None = None
    http_status: int | None = None
    content_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    raw_path: str | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    context_json: str | None = None
    is_mutable: bool = False
    permanent_failure: bool = False


class RawFile(CanonicalRow):
    table: ClassVar[str] = "raw_files"
    raw_file_id: int | None = None
    source: Source
    name: str = Field(min_length=1)
    path: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)
    url: str
    http_status: int | None = None
    content_type: str | None = None
    context_json: str
    fetched_at: AwareDatetime
    parse_status: ParseStatus = ParseStatus.PENDING
    parser_version: str | None = None
    parsed_at: AwareDatetime | None = None
    parse_error: str | None = None
    pending_entities: int = Field(default=0, ge=0)


class ApiUsage(CanonicalRow):
    table: ClassVar[str] = "api_usage"
    source: Source
    day: date
    requests: int = Field(default=0, ge=0)


class MatchExternalId(CanonicalRow):
    table: ClassVar[str] = "match_external_ids"
    source: Source
    external_id: str = Field(min_length=1)
    match_id: int
    created_at: AwareDatetime


class RiskEvent(CanonicalRow):
    table: ClassVar[str] = "risk_events"
    event_id: int | None = None
    kind: RiskEventKind
    reason: str = Field(min_length=1)
    details_json: str | None = None
    created_at: AwareDatetime
    run_id: str | None = None


class BookmakerAccount(CanonicalRow):
    table: ClassVar[str] = "bookmaker_accounts"
    account_id: int | None = None
    bookmaker: str = Field(min_length=1)
    status: AccountStatus
    max_stake: float | None = Field(default=None, gt=0)
    valid_from: AwareDatetime
    note: str | None = None
    created_at: AwareDatetime

    @model_validator(mode="after")
    def _limited_needs_cap(self) -> BookmakerAccount:
        if self.status == AccountStatus.LIMITED and self.max_stake is None:
            raise ValueError("una cuenta limitada necesita max_stake")
        return self


class ConfigSnapshot(CanonicalRow):
    table: ClassVar[str] = "config_snapshots"
    config_version: str = Field(min_length=1)
    config_yaml: str
    created_at: AwareDatetime


class Run(CanonicalRow):
    table: ClassVar[str] = "runs"
    run_id: str = Field(min_length=1)
    command: str
    started_at: AwareDatetime
    config_version: str
    model_version: str


ALL_ROW_MODELS: tuple[type[CanonicalRow], ...] = (
    Competition,
    Team,
    Player,
    Referee,
    EntityMapEntry,
    Match,
    MatchReferee,
    MatchStats,
    Shot,
    PlayerMatchStats,
    Lineup,
    InjurySuspension,
    OddsSnapshot,
    ModelOutput,
    Decision,
    BetResult,
    IngestJob,
    RawFile,
    ApiUsage,
    MatchExternalId,
    RiskEvent,
    BookmakerAccount,
    ConfigSnapshot,
    Run,
)
