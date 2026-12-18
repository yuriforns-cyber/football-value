# Fase 5 — Evaluación (CERRADA 2026-12-18)

Aceptada por el usuario. Queda pendiente, por diseño, el informe sobre apuestas reales: se cumplirá cuando se registren desde `make ui`.

## Qué incluye

| Pieza | Ubicación |
|---|---|
| Liquidación automática desde los resultados (regla de Winamax en tarjetas); rechazos con señal liquidados de forma hipotética para medir vetos | `footvalue/evaluation/settle.py` |
| CLV: contra el cierre sharp sin margen (Betfair Exchange → Pinnacle → media), contra el cierre medio del mercado y contra el cierre de tu casa (si lo registras) | `footvalue/evaluation/clv.py` |
| Métricas con IC: yield (bootstrap), ROI, acierto (Wilson), CLV (bootstrap), drawdown; aviso de no concluyente por debajo de 500 apuestas | `footvalue/evaluation/metrics.py` |
| Con y sin vetos, y vetos por motivo | `footvalue/evaluation/metrics.py` |
| Drift de la temporada frente al histórico | `footvalue/evaluation/drift.py` |
| Champion/challenger | `footvalue/evaluation/challenger.py` |
| Informe | `footvalue/evaluation/report.py` → `reports/evaluation/<run_id>/` |
| Dashboard (página «Evaluación»: tablas, curva de bankroll, CLV por apuesta, pendientes) y CLV en el historial | `footvalue/ui/app.py` |
| Stop por CLV conectado a datos reales | `footvalue/ui/service.py`, `cli.py` |
| Tarea diaria con reintentos y runbook | `footvalue/ops/daily.py`, `docs/runbook.md` |
| Migración `0005_evaluation` (`results.settlement_source`) | `footvalue/db/migrations/` |
| Tests | `tests/test_evaluation.py` (9 tests sobre partidos reales; 212 en total) |

## Cómo ejecutarlo

```bash
make evaluate
```

```bash
make daily
```

```bash
make challenger CONFIG=ruta/config_candidata.yaml
```

```bash
make book-closing ARGS="<id_decisión> <cuota_cierre_de_tu_casa>"
```

```bash
make ui
```

(página «Evaluación»)

## Criterio de aceptación: estado honesto

«Reportes generados desde datos reales registrados, con intervalos de confianza»:
- **El código está listo y testado:** liquidación, CLV y métricas se comprueban contra resultados y cierres reales de la Premier 2023-24, con valores calculados a mano. Los IC están en todas las métricas de rendimiento.
- **Tu base tiene 0 decisiones registradas.** `make evaluate` sobre ella genera el informe y dice «Sin datos». No he inventado apuestas. Se cumplirá en cuanto registres las primeras desde `make ui`, y será **concluyente** a partir de 500 apuestas por mercado (con 2-3 picks al día, unos 6-8 meses en el mercado principal).

## Resultados reales ya disponibles

**Drift 2026-27** (11 de 64 comprobaciones con |z| > 2,5):
- Tarjetas muy por debajo en **Serie A** (3,50 frente a 4,60; z = −5,5), **Serie B** (z = −5,6) y **Primeira Liga** (z = −2,9). Por encima en **SP2** (z = +3,5).
- Más goles en LaLiga, Serie A, Eredivisie, Championship y SP2.
- No sé si es real o un cambio de la fuente (football-data cambió columnas y casas esta temporada). **El modelo de tarjetas puede sobreestimar en Italia y Portugal esta temporada: precaución.**

**Champion/challenger** (top-5, holdout): semivida de 180 días frente a 365 → 1X2 +0,0058 [+0,0045, +0,0073] y O/U +0,0010 [+0,0001, +0,0021]. Se mantiene la de 365 días: confirma con datos no usados para elegirla la decisión de la Fase 2.

## Definiciones

| Métrica | Definición |
|---|---|
| Yield | P&L / importe apostado (las nulas no cuentan como apostado) |
| ROI | P&L / bankroll inicial |
| Acierto | ganadas / (decididas); una media ganada cuenta 0,5 |
| CLV sharp | cuota tomada × p de cierre sin margen − 1. Positivo de forma sostenida = ventaja real, aunque el P&L tarde en notarse |
| Con vetos | aceptadas con señal (stake sugerido) |
| Sin vetos | todas las señales del sistema (aceptadas y rechazadas, stake sugerido) |
| Solo vetadas | rechazadas con señal (hipotético): lo que ganaste o perdiste al vetar |

## Decisiones y supuestos (corrígelos)

| # | Supuesto |
|---|---|
| S41 | Tarjetas en ligas británicas con roja y línea a ≤ 1 punto del total: no se liquidan solas (ADR 0008); se dejan para liquidación manual. |
| S42 | Las comparaciones de vetos usan el stake **sugerido** para comparar en igualdad de condiciones. «Tus apuestas» usa el stake real. |
| S43 | Tarjetas y córners no tienen CLV automático: la fuente no publica su cierre. Registra el cierre de Winamax con `make book-closing` si quieres medirlo. |
| S44 | Drift: z sobre la media por partido frente a las 5 temporadas anteriores, con umbral 2,5. Es una alerta, no una prueba de que el modelo esté roto. |
| S45 | API-Football desactivada (cuenta bloqueada). El código sigue listo para otra API con datos de la temporada en curso. |
