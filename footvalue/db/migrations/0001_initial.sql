-- =============================================================================
-- 0001_initial: esquema canónico mínimo.
-- Convenciones:
--   * Timestamps en TEXT ISO-8601 UTC ('2026-12-18T10:00:00+00:00').
--   * Tablas de crudo: llevan source y fetched_at; no contienen derivados.
--   * Derivados: SOLO en vistas (prefijo v_).
--   * NULL = dato ausente en la fuente. La imputación (mediana + flag) se hace
--     en vistas, nunca sobre el crudo.
-- =============================================================================

-- --------------------------------------------------------------- entidades
CREATE TABLE competitions (
    competition_id   INTEGER PRIMARY KEY,
    code             TEXT    NOT NULL UNIQUE,      -- = leagues[].code en config.yaml
    name             TEXT    NOT NULL,
    country          TEXT    NOT NULL,
    tier             INTEGER NOT NULL CHECK (tier >= 1)
);

CREATE TABLE teams (
    team_id          INTEGER PRIMARY KEY,
    canonical_name   TEXT    NOT NULL UNIQUE,
    country          TEXT,
    created_at       TEXT    NOT NULL
);

CREATE TABLE players (
    player_id        INTEGER PRIMARY KEY,
    canonical_name   TEXT    NOT NULL,             -- no único: homónimos
    birth_date       TEXT,
    created_at       TEXT    NOT NULL
);

CREATE TABLE referees (
    referee_id       INTEGER PRIMARY KEY,
    canonical_name   TEXT    NOT NULL UNIQUE,
    created_at       TEXT    NOT NULL
);

-- (fuente, nombre externo) -> id interno. internal_id NULL = en cola de revisión.
CREATE TABLE entity_map (
    entity_map_id    INTEGER PRIMARY KEY,
    source           TEXT    NOT NULL,
    entity_type      TEXT    NOT NULL CHECK (entity_type IN ('competition','team','player','referee')),
    external_name    TEXT    NOT NULL,
    external_id      TEXT,
    internal_id      INTEGER,
    match_score      REAL    CHECK (match_score IS NULL OR (match_score >= 0 AND match_score <= 100)),
    status           TEXT    NOT NULL CHECK (status IN ('auto','confirmed','pending_review','rejected')),
    created_at       TEXT    NOT NULL,
    reviewed_at      TEXT,
    UNIQUE (source, entity_type, external_name),
    CHECK (status IN ('pending_review','rejected') OR internal_id IS NOT NULL)
);
CREATE INDEX ix_entity_map_review ON entity_map (status) WHERE status = 'pending_review';

-- --------------------------------------------------------------- partidos
CREATE TABLE matches (
    match_id         INTEGER PRIMARY KEY,
    competition_id   INTEGER NOT NULL REFERENCES competitions (competition_id),
    season           TEXT    NOT NULL,             -- '2025-2026'
    match_date       TEXT    NOT NULL,             -- 'AAAA-MM-DD'
    kickoff_utc      TEXT,
    home_team_id     INTEGER NOT NULL REFERENCES teams (team_id),
    away_team_id     INTEGER NOT NULL REFERENCES teams (team_id),
    source           TEXT    NOT NULL,
    fetched_at       TEXT    NOT NULL,
    UNIQUE (competition_id, match_date, home_team_id, away_team_id),
    CHECK (home_team_id <> away_team_id)
);
CREATE INDEX ix_matches_date ON matches (match_date);

-- Árbitro por fuente (football-data solo lo trae en algunas ligas).
CREATE TABLE match_referees (
    match_id         INTEGER NOT NULL REFERENCES matches (match_id),
    referee_id       INTEGER NOT NULL REFERENCES referees (referee_id),
    source           TEXT    NOT NULL,
    fetched_at       TEXT    NOT NULL,
    PRIMARY KEY (match_id, source)
);

-- Estadísticas de partido, una fila por (partido, fuente). Sin FTR: es derivado.
CREATE TABLE match_stats (
    match_id               INTEGER NOT NULL REFERENCES matches (match_id),
    source                 TEXT    NOT NULL,
    fetched_at             TEXT    NOT NULL,
    home_goals_ft          INTEGER CHECK (home_goals_ft >= 0),
    away_goals_ft          INTEGER CHECK (away_goals_ft >= 0),
    home_goals_ht          INTEGER CHECK (home_goals_ht >= 0),
    away_goals_ht          INTEGER CHECK (away_goals_ht >= 0),
    home_shots             INTEGER CHECK (home_shots >= 0),
    away_shots             INTEGER CHECK (away_shots >= 0),
    home_shots_on_target   INTEGER CHECK (home_shots_on_target >= 0),
    away_shots_on_target   INTEGER CHECK (away_shots_on_target >= 0),
    home_corners           INTEGER CHECK (home_corners >= 0),
    away_corners           INTEGER CHECK (away_corners >= 0),
    home_fouls             INTEGER CHECK (home_fouls >= 0),
    away_fouls             INTEGER CHECK (away_fouls >= 0),
    home_yellow            INTEGER CHECK (home_yellow >= 0),
    away_yellow            INTEGER CHECK (away_yellow >= 0),
    home_red               INTEGER CHECK (home_red >= 0),
    away_red               INTEGER CHECK (away_red >= 0),
    PRIMARY KEY (match_id, source)
);

-- Disparos con xG (Understat). El xG de partido es una vista.
CREATE TABLE shots (
    shot_id          INTEGER PRIMARY KEY,
    match_id         INTEGER NOT NULL REFERENCES matches (match_id),
    team_id          INTEGER NOT NULL REFERENCES teams (team_id),
    player_id        INTEGER REFERENCES players (player_id),
    external_shot_id TEXT    NOT NULL,
    minute           INTEGER CHECK (minute >= 0),
    xg               REAL    NOT NULL CHECK (xg >= 0 AND xg <= 1),
    result           TEXT,
    situation        TEXT,
    shot_type        TEXT,
    source           TEXT    NOT NULL,
    fetched_at       TEXT    NOT NULL,
    UNIQUE (source, external_shot_id)
);

-- Estadística de jugador por partido (crudo). La versión /90 es la vista
-- v_player_stats_90: normalizar por minutos es un derivado.
CREATE TABLE player_match_stats (
    match_id         INTEGER NOT NULL REFERENCES matches (match_id),
    player_id        INTEGER NOT NULL REFERENCES players (player_id),
    team_id          INTEGER NOT NULL REFERENCES teams (team_id),
    source           TEXT    NOT NULL,
    fetched_at       TEXT    NOT NULL,
    minutes          INTEGER CHECK (minutes >= 0),
    goals            INTEGER CHECK (goals >= 0),
    assists          INTEGER CHECK (assists >= 0),
    shots            INTEGER CHECK (shots >= 0),
    shots_on_target  INTEGER CHECK (shots_on_target >= 0),
    xg               REAL    CHECK (xg >= 0),
    xa               REAL    CHECK (xa >= 0),
    key_passes       INTEGER CHECK (key_passes >= 0),
    fouls_committed  INTEGER CHECK (fouls_committed >= 0),
    fouls_drawn      INTEGER CHECK (fouls_drawn >= 0),
    yellow           INTEGER CHECK (yellow >= 0),
    red              INTEGER CHECK (red >= 0),
    PRIMARY KEY (match_id, player_id, source)
);

CREATE TABLE lineups (
    match_id         INTEGER NOT NULL REFERENCES matches (match_id),
    player_id        INTEGER NOT NULL REFERENCES players (player_id),
    team_id          INTEGER NOT NULL REFERENCES teams (team_id),
    is_starter       INTEGER NOT NULL CHECK (is_starter IN (0, 1)),
    position         TEXT,
    source           TEXT    NOT NULL,
    fetched_at       TEXT    NOT NULL,
    PRIMARY KEY (match_id, player_id, source)
);

CREATE TABLE injuries_suspensions (
    absence_id       INTEGER PRIMARY KEY,
    player_id        INTEGER NOT NULL REFERENCES players (player_id),
    team_id          INTEGER NOT NULL REFERENCES teams (team_id),
    match_id         INTEGER REFERENCES matches (match_id),
    kind             TEXT    NOT NULL CHECK (kind IN ('injury','suspension')),
    reason           TEXT,
    start_date       TEXT,
    expected_return  TEXT,
    source           TEXT    NOT NULL,
    fetched_at       TEXT    NOT NULL
);
CREATE UNIQUE INDEX ux_injuries_natural ON injuries_suspensions
    (source, player_id, kind, COALESCE(start_date, ''), COALESCE(match_id, -1));

-- --------------------------------------------------------------- cuotas
-- Solo inserción: una cuota nunca se sobrescribe ni se borra (triggers abajo).
CREATE TABLE odds_snapshots (
    snapshot_id      INTEGER PRIMARY KEY,
    match_id         INTEGER NOT NULL REFERENCES matches (match_id),
    bookmaker        TEXT    NOT NULL,
    market           TEXT    NOT NULL CHECK (market IN ('match_odds_1x2','total_goals','total_cards','total_corners')),
    selection        TEXT    NOT NULL CHECK (selection IN ('home','draw','away','over','under')),
    line             REAL,
    odds             REAL    NOT NULL CHECK (odds > 1.0),
    captured_at      TEXT    NOT NULL,
    snapshot_kind    TEXT    NOT NULL CHECK (snapshot_kind IN ('opening','closing','intraday','manual')),
    source           TEXT    NOT NULL,
    fetched_at       TEXT    NOT NULL,
    CHECK ((market = 'match_odds_1x2' AND line IS NULL AND selection IN ('home','draw','away'))
        OR (market <> 'match_odds_1x2' AND line IS NOT NULL AND selection IN ('over','under')))
);
CREATE UNIQUE INDEX ux_odds_natural ON odds_snapshots
    (match_id, bookmaker, market, selection, COALESCE(line, -1), captured_at, snapshot_kind);
CREATE INDEX ix_odds_match ON odds_snapshots (match_id, market);

CREATE TRIGGER tr_odds_no_update BEFORE UPDATE ON odds_snapshots
BEGIN
    SELECT RAISE(ABORT, 'odds_snapshots es de solo inserción: inserta una fila nueva');
END;

CREATE TRIGGER tr_odds_no_delete BEFORE DELETE ON odds_snapshots
BEGIN
    SELECT RAISE(ABORT, 'odds_snapshots es de solo inserción: no se borran cuotas');
END;

-- --------------------------------------------------------------- modelo y decisiones
CREATE TABLE model_outputs (
    output_id          INTEGER PRIMARY KEY,
    match_id           INTEGER NOT NULL REFERENCES matches (match_id),
    market             TEXT    NOT NULL,
    selection          TEXT    NOT NULL,
    line               REAL,
    p_model            REAL    NOT NULL CHECK (p_model >= 0 AND p_model <= 1),
    p_sharp            REAL    CHECK (p_sharp >= 0 AND p_sharp <= 1),
    p_final            REAL    NOT NULL CHECK (p_final > 0 AND p_final < 1),
    blend_weight       REAL    NOT NULL CHECK (blend_weight >= 0 AND blend_weight <= 1),
    fair_odds          REAL    NOT NULL CHECK (fair_odds > 1.0),
    sample_size        INTEGER CHECK (sample_size >= 0),
    sharp_deviation    REAL,
    top_features_json  TEXT,
    model_version      TEXT    NOT NULL,
    config_version     TEXT    NOT NULL,
    created_at         TEXT    NOT NULL
);
CREATE INDEX ix_model_outputs_match ON model_outputs (match_id, market);

CREATE TABLE decisions (
    decision_id        INTEGER PRIMARY KEY,
    output_id          INTEGER NOT NULL REFERENCES model_outputs (output_id),
    snapshot_id        INTEGER NOT NULL REFERENCES odds_snapshots (snapshot_id),
    bookmaker          TEXT    NOT NULL,
    odds_offered       REAL    NOT NULL CHECK (odds_offered > 1.0),
    ev                 REAL    NOT NULL,
    ev_shrunk          REAL    NOT NULL,
    stake_suggested    REAL    NOT NULL CHECK (stake_suggested >= 0),
    stake_real         REAL    CHECK (stake_real >= 0),
    action             TEXT    NOT NULL CHECK (action IN ('accepted','rejected')),
    reject_reason      TEXT,
    decided_at         TEXT    NOT NULL,
    model_version      TEXT    NOT NULL,
    config_version     TEXT    NOT NULL,
    CHECK (action = 'accepted' OR (reject_reason IS NOT NULL AND length(trim(reject_reason)) > 0))
);

-- Liquidación de apuestas. P&L, ROI y CLV son derivados: vistas en Fase 5.
CREATE TABLE results (
    result_id          INTEGER PRIMARY KEY,
    decision_id        INTEGER NOT NULL UNIQUE REFERENCES decisions (decision_id),
    outcome            TEXT    NOT NULL CHECK (outcome IN ('win','loss','void','half_win','half_loss')),
    settled_at         TEXT    NOT NULL
);

-- --------------------------------------------------------------- ingesta
CREATE TABLE ingest_jobs (
    job_id             INTEGER PRIMARY KEY,
    source             TEXT    NOT NULL,
    job_key            TEXT    NOT NULL,           -- p. ej. 'E0/2023-2024'
    url                TEXT,
    status             TEXT    NOT NULL CHECK (status IN ('pending','running','done','failed')),
    attempts           INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error         TEXT,
    next_attempt_at    TEXT,
    http_status        INTEGER,
    content_sha256     TEXT    CHECK (content_sha256 IS NULL OR length(content_sha256) = 64),
    raw_path           TEXT,
    created_at         TEXT    NOT NULL,
    updated_at         TEXT    NOT NULL,
    UNIQUE (source, job_key)
);
CREATE INDEX ix_ingest_jobs_status ON ingest_jobs (status, next_attempt_at);

-- --------------------------------------------------------------- vistas
CREATE VIEW v_player_stats_90 AS
SELECT
    player_id,
    team_id,
    source,
    COUNT(*)                                        AS matches,
    SUM(minutes)                                    AS minutes,
    90.0 * SUM(goals)           / SUM(minutes)      AS goals_90,
    90.0 * SUM(assists)         / SUM(minutes)      AS assists_90,
    90.0 * SUM(shots)           / SUM(minutes)      AS shots_90,
    90.0 * SUM(shots_on_target) / SUM(minutes)      AS shots_on_target_90,
    90.0 * SUM(xg)              / SUM(minutes)      AS xg_90,
    90.0 * SUM(xa)              / SUM(minutes)      AS xa_90,
    90.0 * SUM(key_passes)      / SUM(minutes)      AS key_passes_90,
    90.0 * SUM(fouls_committed) / SUM(minutes)      AS fouls_committed_90,
    90.0 * SUM(fouls_drawn)     / SUM(minutes)      AS fouls_drawn_90,
    90.0 * SUM(yellow)          / SUM(minutes)      AS yellow_90,
    90.0 * SUM(red)             / SUM(minutes)      AS red_90
FROM player_match_stats
WHERE minutes > 0
GROUP BY player_id, team_id, source;

CREATE VIEW v_match_xg AS
SELECT
    s.match_id,
    s.source,
    SUM(CASE WHEN s.team_id = m.home_team_id THEN s.xg ELSE 0 END) AS home_xg,
    SUM(CASE WHEN s.team_id = m.away_team_id THEN s.xg ELSE 0 END) AS away_xg,
    COUNT(*)                                                        AS n_shots
FROM shots s
JOIN matches m ON m.match_id = s.match_id
GROUP BY s.match_id, s.source;
