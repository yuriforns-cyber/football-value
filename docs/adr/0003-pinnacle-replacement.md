# ADR 0003 — Sustituto de Pinnacle desde 2025-26 (ACEPTADA, 2026-12-18)

**Problema.** Pinnacle cubre el 41 % de 2025-26 y el 0 % de 2026-27. Sin él no hay p_sharp para decidir hoy.

**Evidencia** (backtest `20261218T021812Z_045b12ff`, muestra común, log-loss, IC 95 %):

| Candidata | Frente a | 1X2 | O/U 2.5 | Partidos |
|---|---|---|---|---|
| Betfair Exchange **cierre** | Pinnacle cierre | +0,0002 [−0,0006, +0,0009] | −0,0000 [−0,0005, +0,0005] | 7.764 |
| Betfair Exchange **pre-cierre** | Pinnacle pre-cierre | **+0,0097 [+0,0063, +0,0130]** | +0,0007 [−0,0003, +0,0017] | 7.690 |
| **Media del mercado pre-cierre** | Pinnacle pre-cierre | +0,0003 [+0,0001, +0,0005] | +0,0002 [+0,0000, +0,0003] | 35.428 |

**Lectura.**
- Para **benchmark y CLV**, el cierre de Betfair Exchange equivale al de Pinnacle: no hay diferencia medible.
- Para **decidir antes del partido**, la media del mercado sin margen está a 0,0003 de Pinnacle, y Betfair Exchange pre-cierre está claramente peor en 1X2 (es probable que la liquidez del exchange el viernes sea baja).

**Decisión aceptada por el usuario.** Tomar como p_sharp de decisión la media del mercado pre-cierre sin margen, y como referencia de CLV el cierre de Betfair Exchange. Requiere una fuente en vivo de esas cuotas. football-data publica un fichero de próximos partidos con cuotas que no se ha ingerido: es trabajo de las Fases 3-4.

**Riesgo.** La "media del mercado" incluye casas *soft*. Si Winamax forma parte de esa media, comparar Winamax contra una media que lo contiene reduce el EV aparente.

**Implementación:** Fases 3-4 (fuente en vivo de cuotas pre-cierre). Hay que resolver el riesgo de que Winamax forme parte de la media.
