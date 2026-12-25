-- =============================================================================
-- 0009_extra_markets: mercados derivados del marcador (ADR 0014). Solo añade una columna.
--   * p_cross: probabilidad del cálculo cruzado (1X2 y más de 2,5 de Pinnacle), ya corregida.
--     NULL en las cuotas del escáner principal y donde no se puede calcular.
-- =============================================================================
ALTER TABLE scan_evaluations ADD COLUMN p_cross REAL
    CHECK (p_cross IS NULL OR (p_cross >= 0 AND p_cross <= 1));
