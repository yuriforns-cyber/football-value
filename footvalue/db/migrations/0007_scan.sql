-- =============================================================================
-- 0007_scan: escáner automático y avisos (ADR 0011). Solo añade tablas.
--   * scan_runs: cada pasada, también las fallidas, con su cobertura y su gasto.
--   * scan_evaluations: TODA cuota valorada, dé señal o no. Sin las descartadas no se
--     puede saber si el umbral es bueno. Las señales siguen yendo a paper_bets.
--   * alerts: avisos de la app. dedupe_key impide avisar dos veces de lo mismo.
-- =============================================================================
CREATE TABLE scan_runs (
    scan_id           INTEGER PRIMARY KEY,
    started_at        TEXT    NOT NULL,
    finished_at       TEXT,
    status            TEXT    NOT NULL CHECK (status IN ('running', 'ok', 'partial', 'error')),
    provider          TEXT    NOT NULL,
    matches_expected  INTEGER NOT NULL DEFAULT 0 CHECK (matches_expected >= 0),
    matches_priced    INTEGER NOT NULL DEFAULT 0 CHECK (matches_priced >= 0),
    evaluations       INTEGER NOT NULL DEFAULT 0 CHECK (evaluations >= 0),
    signals           INTEGER NOT NULL DEFAULT 0 CHECK (signals >= 0),
    requests          INTEGER NOT NULL DEFAULT 0 CHECK (requests >= 0),
    message           TEXT,
    run_id            TEXT,
    CHECK ((status = 'running') = (finished_at IS NULL))
);

CREATE TABLE scan_evaluations (
    evaluation_id     INTEGER PRIMARY KEY,
    scan_id           INTEGER NOT NULL REFERENCES scan_runs (scan_id),
    competition_id    INTEGER NOT NULL REFERENCES competitions (competition_id),
    match_date        TEXT    NOT NULL,
    kickoff_utc       TEXT    NOT NULL,
    home_team_id      INTEGER NOT NULL REFERENCES teams (team_id),
    away_team_id      INTEGER NOT NULL REFERENCES teams (team_id),
    bookmaker         TEXT    NOT NULL,
    market            TEXT    NOT NULL,
    selection         TEXT    NOT NULL,
    line              REAL,
    odds              REAL    NOT NULL CHECK (odds > 1.0),
    price_changed_at  TEXT,                    -- última vez que la casa movió ese precio
    captured_at       TEXT    NOT NULL,
    reference_json    TEXT,
    p_model           REAL    NOT NULL,
    p_sharp           REAL,
    p_final           REAL    NOT NULL,
    ev                REAL    NOT NULL,
    ev_shrunk         REAL    NOT NULL,
    threshold         REAL    NOT NULL,
    semaphore         TEXT    NOT NULL,
    discard_reason    TEXT,                    -- NULL = señal de valor
    UNIQUE (scan_id, competition_id, match_date, home_team_id, away_team_id, market, selection, line)
);
CREATE INDEX ix_scan_eval_match ON scan_evaluations (competition_id, match_date, home_team_id, away_team_id);

CREATE TABLE alerts (
    alert_id     INTEGER PRIMARY KEY,
    created_at   TEXT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('signal', 'problem')),
    title        TEXT NOT NULL,
    body         TEXT NOT NULL,
    dedupe_key   TEXT NOT NULL UNIQUE,
    expires_at   TEXT,                         -- el inicio del partido: después ya no sirve
    seen_at      TEXT,
    sent_at      TEXT,                         -- enviado a Telegram
    send_error   TEXT
);
