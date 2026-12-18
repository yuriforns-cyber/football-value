-- =============================================================================
-- 0004_ui: trazabilidad de las salidas del modelo en la interfaz (Fase 4).
--   * model_outputs.dataset_hash: hash del dataset con el que se entrenó el modelo
--     que produjo la salida (junto a model_version y config_version).
-- =============================================================================
ALTER TABLE model_outputs ADD COLUMN dataset_hash TEXT;
