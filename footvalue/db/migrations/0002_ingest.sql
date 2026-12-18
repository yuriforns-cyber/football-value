-- =============================================================================
-- 0002_ingest: soporte de ingesta (Fase 1).
--   * xG reportado por la fuente en match_stats (football-data HxG/AxG desde
--     2026-27; Understat por partido). Es dato de la fuente, no un derivado.
--   * odds_snapshots: tipo 'pre_closing' (football-data publica cuotas de
--     viernes/martes, no de apertura) y captured_at_exact (0 = instante
--     aproximado por convención; la fuente no publica la hora de captura).
--   * entity_map: clave externa explícita (homónimos entre países/jugadores)
--     y sugerencia para la cola de revisión.
--   * ingest_jobs: contexto, recursos mutables y fallos permanentes.
--   * raw_files, api_usage, match_external_ids.
-- Las tablas reconstruidas están vacías antes de la Fase 1; aun así se copian.
-- =============================================================================

-- --------------------------------------------------------------- match_stats
ALTER TABLE match_stats ADD COLUMN home_xg REAL CHECK (home_xg >= 0);
ALTER TABLE match_stats ADD COLUMN away_xg REAL CHECK (away_xg >= 0);

-- --------------------------------------------------------------- odds_snapshots
DROP TRIGGER tr_odds_no_update;
DROP TRIGGER tr_odds_no_delete;

CREATE TABLE odds_snapshots_new (
    snapshot_id        INTEGER PRIMARY KEY,
    match_id           INTEGER NOT NULL REFERENCES matches (match_id),
    bookmaker          TEXT    NOT NULL,
    market             TEXT    NOT NULL CHECK (market IN ('match_odds_1x2','total_goals','total_cards','total_corners')),
    selection          TEXT    NOT NULL CHECK (selection IN ('home','draw','away','over','under')),
    line               REAL,
    odds               REAL    NOT NULL CHECK (odds > 1.0),
    captured_at        TEXT    NOT NULL,
    captured_at_exact  INTEGER NOT NULL DEFAULT 1 CHECK (captured_at_exact IN (0, 1)),
    snapshot_kind      TEXT    NOT NULL CHECK (snapshot_kind IN ('opening','pre_closing','closing','intraday','manual')),
    source             TEXT    NOT NULL,
    fetched_at         TEXT    NOT NULL,
    CHECK ((market = 'match_odds_1x2' AND line IS NULL AND selection IN ('home','draw','away'))
        OR (market <> 'match_odds_1x2' AND line IS NOT NULL AND selection IN ('over','under')))
);

INSERT INTO odds_snapshots_new
    (snapshot_id, match_id, bookmaker, market, selection, line, odds, captured_at,
     captured_at_exact, snapshot_kind, source, fetched_at)
SELECT snapshot_id, match_id, bookmaker, market, selection, line, odds, captured_at,
       1, snapshot_kind, source, fetched_at
FROM odds_snapshots;

DROP TABLE odds_snapshots;
ALTER TABLE odds_snapshots_new RENAME TO odds_snapshots;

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

-- --------------------------------------------------------------- entity_map
CREATE TABLE entity_map_new (
    entity_map_id    INTEGER PRIMARY KEY,
    source           TEXT    NOT NULL,
    entity_type      TEXT    NOT NULL CHECK (entity_type IN ('competition','team','player','referee')),
    external_key     TEXT    NOT NULL,             -- 'id:<id>' o 'name:<contexto>|<nombre>'
    external_name    TEXT    NOT NULL,
    external_id      TEXT,
    internal_id      INTEGER,
    suggested_id     INTEGER,                      -- mejor candidato (solo informativo)
    match_score      REAL    CHECK (match_score IS NULL OR (match_score >= 0 AND match_score <= 100)),
    match_method     TEXT    CHECK (match_method IS NULL OR match_method IN ('exact','fixtures','fuzzy','created','manual')),
    status           TEXT    NOT NULL CHECK (status IN ('auto','confirmed','pending_review','rejected')),
    created_at       TEXT    NOT NULL,
    reviewed_at      TEXT,
    UNIQUE (source, entity_type, external_key),
    CHECK (status IN ('pending_review','rejected') OR internal_id IS NOT NULL)
);

INSERT INTO entity_map_new
    (entity_map_id, source, entity_type, external_key, external_name, external_id, internal_id,
     match_score, status, created_at, reviewed_at)
SELECT entity_map_id, source, entity_type, 'name:' || external_name, external_name, external_id,
       internal_id, match_score, status, created_at, reviewed_at
FROM entity_map;

DROP TABLE entity_map;
ALTER TABLE entity_map_new RENAME TO entity_map;
CREATE INDEX ix_entity_map_review ON entity_map (status) WHERE status = 'pending_review';
CREATE INDEX ix_entity_map_internal ON entity_map (entity_type, internal_id);

-- --------------------------------------------------------------- ingest_jobs
ALTER TABLE ingest_jobs ADD COLUMN context_json TEXT;
ALTER TABLE ingest_jobs ADD COLUMN is_mutable INTEGER NOT NULL DEFAULT 0 CHECK (is_mutable IN (0, 1));
ALTER TABLE ingest_jobs ADD COLUMN permanent_failure INTEGER NOT NULL DEFAULT 0 CHECK (permanent_failure IN (0, 1));

-- --------------------------------------------------------------- registro de crudo
-- Espejo de los .meta.json + estado de parseo. Mismo contenido y nombre = una fila.
CREATE TABLE raw_files (
    raw_file_id       INTEGER PRIMARY KEY,
    source            TEXT    NOT NULL,
    name              TEXT    NOT NULL,
    path              TEXT    NOT NULL UNIQUE,     -- relativo a paths.raw_dir
    sha256            TEXT    NOT NULL CHECK (length(sha256) = 64),
    size_bytes        INTEGER NOT NULL CHECK (size_bytes >= 0),
    url               TEXT    NOT NULL,
    http_status       INTEGER,
    content_type      TEXT,
    context_json      TEXT    NOT NULL,
    fetched_at        TEXT    NOT NULL,
    parse_status      TEXT    NOT NULL DEFAULT 'pending' CHECK (parse_status IN ('pending','parsed','error')),
    parser_version    TEXT,
    parsed_at         TEXT,
    parse_error       TEXT,
    pending_entities  INTEGER NOT NULL DEFAULT 0 CHECK (pending_entities >= 0),
    UNIQUE (source, name, sha256)
);
CREATE INDEX ix_raw_files_parse ON raw_files (parse_status, fetched_at);

-- Consumo diario por fuente (API-Football).
CREATE TABLE api_usage (
    source      TEXT    NOT NULL,
    day         TEXT    NOT NULL,                  -- 'AAAA-MM-DD' (UTC)
    requests    INTEGER NOT NULL DEFAULT 0 CHECK (requests >= 0),
    PRIMARY KEY (source, day)
);

-- IDs de partido en cada fuente (Understat, API-Football) -> partido interno.
CREATE TABLE match_external_ids (
    source       TEXT    NOT NULL,
    external_id  TEXT    NOT NULL,
    match_id     INTEGER NOT NULL REFERENCES matches (match_id),
    created_at   TEXT    NOT NULL,
    PRIMARY KEY (source, external_id)
);
CREATE INDEX ix_match_external_ids_match ON match_external_ids (match_id);

-- --------------------------------------------------------------- vistas
CREATE VIEW v_review_queue AS
SELECT entity_map_id, source, entity_type, external_name, external_key,
       suggested_id, match_score, created_at
FROM entity_map
WHERE status = 'pending_review'
ORDER BY entity_type, source, external_name;
