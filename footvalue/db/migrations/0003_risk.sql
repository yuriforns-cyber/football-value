-- =============================================================================
-- 0003_risk: gestión de riesgo y trazabilidad (Fase 3).
--   * risk_events: kill switch, stops y enfriamientos (solo inserción: auditoría).
--   * bookmaker_accounts: histórico del estado de cada cuenta (normal/limitada/
--     cerrada) y su stake máximo. El estado vigente es el último valid_from <= ahora.
--   * config_snapshots: config completa por config_version (reproducibilidad).
--   * runs: cada ejecución con su run_id, versiones de modelo y config.
-- =============================================================================

CREATE TABLE risk_events (
    event_id       INTEGER PRIMARY KEY,
    kind           TEXT NOT NULL CHECK (kind IN ('kill_on', 'kill_off', 'stop_daily', 'stop_weekly',
                                                 'stop_drawdown', 'stop_clv', 'cooldown')),
    reason         TEXT NOT NULL CHECK (length(trim(reason)) > 0),
    details_json   TEXT,
    created_at     TEXT NOT NULL,
    run_id         TEXT
);
CREATE INDEX ix_risk_events_kind ON risk_events (kind, created_at);

CREATE TRIGGER tr_risk_events_no_update BEFORE UPDATE ON risk_events
BEGIN
    SELECT RAISE(ABORT, 'risk_events es de solo inserción (auditoría)');
END;

CREATE TRIGGER tr_risk_events_no_delete BEFORE DELETE ON risk_events
BEGIN
    SELECT RAISE(ABORT, 'risk_events es de solo inserción (auditoría)');
END;

CREATE TABLE bookmaker_accounts (
    account_id     INTEGER PRIMARY KEY,
    bookmaker      TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('normal', 'limited', 'closed')),
    max_stake      REAL CHECK (max_stake IS NULL OR max_stake > 0),
    valid_from     TEXT NOT NULL,
    note           TEXT,
    created_at     TEXT NOT NULL,
    CHECK (status <> 'limited' OR max_stake IS NOT NULL)
);
CREATE INDEX ix_bookmaker_accounts ON bookmaker_accounts (bookmaker, valid_from);

CREATE TABLE config_snapshots (
    config_version TEXT PRIMARY KEY,
    config_yaml    TEXT NOT NULL,
    created_at     TEXT NOT NULL
);

CREATE TABLE runs (
    run_id         TEXT PRIMARY KEY,
    command        TEXT NOT NULL,
    started_at     TEXT NOT NULL,
    config_version TEXT NOT NULL REFERENCES config_snapshots (config_version),
    model_version  TEXT NOT NULL
);
