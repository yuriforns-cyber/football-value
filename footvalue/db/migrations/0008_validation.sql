-- =============================================================================
-- 0008_validation: validación estadística (ADR 0013). Solo añade; no borra ni cambia filas.
--   * paper_bets: deporte, cuota justa, muestra y estadísticas con las que se calculó cada
--     señal, y el motivo de la nula (aplazada, cancelada u otra).
--   * El disparador pasa a proteger TODAS las columnas de la detección: antes se podían
--     cambiar la probabilidad del modelo, la referencia, el stake o la versión.
--   * house_odds: cuotas históricas de cada casa, copiadas tal cual del fichero original.
--     Tabla aparte de odds_snapshots para no alterar los datos de los modelos.
-- =============================================================================
ALTER TABLE paper_bets ADD COLUMN sport TEXT NOT NULL DEFAULT 'football';
ALTER TABLE paper_bets ADD COLUMN fair_odds REAL CHECK (fair_odds IS NULL OR fair_odds > 1.0);
ALTER TABLE paper_bets ADD COLUMN sample_size INTEGER;
ALTER TABLE paper_bets ADD COLUMN features_json TEXT;
ALTER TABLE paper_bets ADD COLUMN void_kind TEXT
    CHECK (void_kind IS NULL OR void_kind IN ('postponed', 'cancelled', 'other'));

DROP TRIGGER tr_paper_settle_only;
CREATE TRIGGER tr_paper_settle_only BEFORE UPDATE ON paper_bets
WHEN OLD.outcome IS NOT NULL
  OR NEW.paper_id IS NOT OLD.paper_id
  OR NEW.competition_id IS NOT OLD.competition_id OR NEW.match_date IS NOT OLD.match_date
  OR NEW.kickoff_utc IS NOT OLD.kickoff_utc
  OR NEW.home_team_id IS NOT OLD.home_team_id OR NEW.away_team_id IS NOT OLD.away_team_id
  OR NEW.bookmaker IS NOT OLD.bookmaker OR NEW.market IS NOT OLD.market
  OR NEW.selection IS NOT OLD.selection OR NEW.line IS NOT OLD.line OR NEW.odds IS NOT OLD.odds
  OR NEW.reference_json IS NOT OLD.reference_json
  OR NEW.p_model IS NOT OLD.p_model OR NEW.p_sharp IS NOT OLD.p_sharp
  OR NEW.p_final IS NOT OLD.p_final OR NEW.ev IS NOT OLD.ev OR NEW.ev_shrunk IS NOT OLD.ev_shrunk
  OR NEW.threshold IS NOT OLD.threshold OR NEW.semaphore IS NOT OLD.semaphore
  OR NEW.stake_suggested IS NOT OLD.stake_suggested OR NEW.held_back IS NOT OLD.held_back
  OR NEW.detected_at IS NOT OLD.detected_at OR NEW.model_version IS NOT OLD.model_version
  OR NEW.config_version IS NOT OLD.config_version OR NEW.dataset_hash IS NOT OLD.dataset_hash
  OR NEW.run_id IS NOT OLD.run_id OR NEW.sport IS NOT OLD.sport
  OR NEW.fair_odds IS NOT OLD.fair_odds OR NEW.sample_size IS NOT OLD.sample_size
  OR NEW.features_json IS NOT OLD.features_json
  OR (NEW.void_kind IS NOT NULL AND NEW.outcome IS NOT 'void')
BEGIN
    SELECT RAISE(ABORT, 'paper_bets: una señal guardada solo se puede liquidar, y una vez');
END;

CREATE TABLE house_odds (
    match_id       INTEGER NOT NULL REFERENCES matches (match_id),
    bookmaker      TEXT    NOT NULL,
    snapshot_kind  TEXT    NOT NULL CHECK (snapshot_kind IN ('pre_closing', 'closing')),
    market         TEXT    NOT NULL CHECK (market IN ('match_odds_1x2', 'total_goals')),
    line           REAL,
    odds_home      REAL CHECK (odds_home > 1.0),
    odds_draw      REAL CHECK (odds_draw > 1.0),
    odds_away      REAL CHECK (odds_away > 1.0),
    odds_over      REAL CHECK (odds_over > 1.0),
    odds_under     REAL CHECK (odds_under > 1.0),
    raw_file_id    INTEGER NOT NULL REFERENCES raw_files (raw_file_id),
    PRIMARY KEY (match_id, bookmaker, snapshot_kind, market),
    CHECK ((market = 'match_odds_1x2') = (line IS NULL))
) WITHOUT ROWID;

CREATE TRIGGER tr_house_odds_no_update BEFORE UPDATE ON house_odds
BEGIN
    SELECT RAISE(ABORT, 'house_odds: las cuotas originales no se cambian');
END;
CREATE TRIGGER tr_house_odds_no_delete BEFORE DELETE ON house_odds
BEGIN
    SELECT RAISE(ABORT, 'house_odds: las cuotas originales no se borran');
END;

CREATE TABLE house_odds_files (
    raw_file_id   INTEGER NOT NULL REFERENCES raw_files (raw_file_id),
    columns_hash  TEXT    NOT NULL,            -- casas pedidas en config: si cambian, se relee
    rows_new      INTEGER NOT NULL,
    unmatched     INTEGER NOT NULL,            -- filas sin partido en la base
    loaded_at     TEXT    NOT NULL,
    PRIMARY KEY (raw_file_id, columns_hash)
) WITHOUT ROWID;
