-- =============================================================================
-- 0005_evaluation: evaluación (Fase 5).
--   * results.settlement_source: quién liquidó ('auto' desde resultados de la fuente,
--     'manual' desde la interfaz). Las decisiones RECHAZADAS con señal también se
--     liquidan (hipotéticamente) para medir el coste o beneficio de tus vetos; el
--     bankroll solo usa las aceptadas.
-- =============================================================================
ALTER TABLE results ADD COLUMN settlement_source TEXT NOT NULL DEFAULT 'manual'
    CHECK (settlement_source IN ('auto', 'manual'));
