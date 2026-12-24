-- =============================================================================
-- 0006_paper: señales de la ficha guardadas solas como apuestas en papel.
--   * Tabla APARTE de decisions: el dinero en papel nunca toca el bankroll, los
--     topes, los stops ni las métricas de tus apuestas reales.
--   * El partido se guarda por clave natural (liga, fecha, equipos) y no se crea en
--     matches: así no altera el dataset de los modelos ni la salud de la ingesta.
--   * Una sola fila viva por casa y selección: manda la PRIMERA detección. Solo si se
--     anula (cuota mal tecleada, partido aplazado) puede volver a guardarse.
--   * Lo detectado no se edita ni se borra; solo se liquida, y una vez.
-- =============================================================================
CREATE TABLE paper_bets (
    paper_id           INTEGER PRIMARY KEY,
    competition_id     INTEGER NOT NULL REFERENCES competitions (competition_id),
    match_date         TEXT    NOT NULL,
    kickoff_utc        TEXT,
    home_team_id       INTEGER NOT NULL REFERENCES teams (team_id),
    away_team_id       INTEGER NOT NULL REFERENCES teams (team_id),
    bookmaker          TEXT    NOT NULL,
    market             TEXT    NOT NULL,
    selection          TEXT    NOT NULL,
    line               REAL,
    odds               REAL    NOT NULL CHECK (odds > 1.0),
    reference_json     TEXT,                    -- cuotas de referencia tecleadas (si las hubo)
    p_model            REAL    NOT NULL CHECK (p_model >= 0 AND p_model <= 1),
    p_sharp            REAL    CHECK (p_sharp >= 0 AND p_sharp <= 1),
    p_final            REAL    NOT NULL CHECK (p_final > 0 AND p_final < 1),
    ev                 REAL    NOT NULL,
    ev_shrunk          REAL    NOT NULL,
    threshold          REAL    NOT NULL,
    semaphore          TEXT    NOT NULL CHECK (semaphore IN ('verde', 'ámbar', 'rojo')),
    stake_suggested    REAL    NOT NULL CHECK (stake_suggested >= 0),
    held_back          TEXT,                    -- por qué la app no la propuso con dinero (riesgo)
    detected_at        TEXT    NOT NULL,
    model_version      TEXT    NOT NULL,
    config_version     TEXT    NOT NULL,
    dataset_hash       TEXT,
    run_id             TEXT,
    outcome            TEXT    CHECK (outcome IN ('win', 'loss', 'void')),
    settled_at         TEXT,
    settlement_source  TEXT    CHECK (settlement_source IN ('auto', 'manual')),
    note               TEXT,
    CHECK (home_team_id <> away_team_id),
    CHECK ((outcome IS NULL) = (settled_at IS NULL)),
    CHECK ((outcome IS NULL) = (settlement_source IS NULL)),
    CHECK (outcome IS NULL OR outcome <> 'void' OR length(trim(COALESCE(note, ''))) > 0)
);
CREATE UNIQUE INDEX ux_paper_live ON paper_bets
    (competition_id, match_date, home_team_id, away_team_id, bookmaker, market, selection,
     COALESCE(line, -1))
    WHERE outcome IS NULL OR outcome <> 'void';

CREATE TRIGGER tr_paper_settle_only BEFORE UPDATE ON paper_bets
WHEN OLD.outcome IS NOT NULL
  OR NEW.competition_id IS NOT OLD.competition_id OR NEW.match_date IS NOT OLD.match_date
  OR NEW.home_team_id IS NOT OLD.home_team_id OR NEW.away_team_id IS NOT OLD.away_team_id
  OR NEW.bookmaker IS NOT OLD.bookmaker OR NEW.market IS NOT OLD.market
  OR NEW.selection IS NOT OLD.selection OR NEW.line IS NOT OLD.line OR NEW.odds IS NOT OLD.odds
  OR NEW.p_final IS NOT OLD.p_final OR NEW.ev IS NOT OLD.ev OR NEW.ev_shrunk IS NOT OLD.ev_shrunk
  OR NEW.detected_at IS NOT OLD.detected_at
BEGIN
    SELECT RAISE(ABORT, 'paper_bets: una señal guardada solo se puede liquidar, y una vez');
END;

CREATE TRIGGER tr_paper_no_delete BEFORE DELETE ON paper_bets
BEGIN
    SELECT RAISE(ABORT, 'paper_bets: las señales no se borran; anúlalas con un motivo');
END;
