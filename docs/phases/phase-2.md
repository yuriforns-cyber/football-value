# Fase 2 — Modelo y calibración (CERRADA 2026-12-18)

Aceptada por el usuario, junto con las desviaciones de la sección correspondiente, el sustituto de Pinnacle (ADR 0003) y el offset de faltas tal como está.

## Veredicto (sin maquillar)

**El modelo no bate a la línea sharp en ningún mercado donde existe.** En holdout (2021-22 a 2026-27, temporadas que no intervinieron en ningún ajuste):

| Mercado | Referencia | Partidos | LL modelo | LL referencia | Brier modelo | Brier referencia | Modelo − referencia (LL) [IC 95 %] |
|---|---|---|---|---|---|---|---|
| 1X2 | Pinnacle pre-cierre | 24.608 | 1,0068 | 0,9865 | 0,6020 | 0,5885 | **+0,0203** [+0,0183, +0,0223] → peor |
| 1X2 | Pinnacle cierre | 24.646 | 1,0068 | 0,9831 | 0,6020 | 0,5863 | **+0,0237** [+0,0216, +0,0259] → peor |
| O/U 2.5 | Pinnacle pre-cierre | 24.534 | 0,6821 | 0,6748 | 0,2445 | 0,2410 | **+0,0073** [+0,0060, +0,0086] → peor |
| O/U 2.5 | Pinnacle cierre | 24.581 | 0,6821 | 0,6722 | 0,2445 | 0,2398 | **+0,0098** [+0,0083, +0,0114] → peor |
| Tarjetas | ingenuo (sin cuotas) | 30.124 | 0,6247 | 0,6288 | 0,2173 | 0,2192 | **−0,0041** [−0,0062, −0,0021] → mejor que el ingenuo |
| Córners | ingenuo (sin cuotas) | 30.123 | 0,6692 | 0,6708 | 0,2382 | 0,2390 | −0,0016 [−0,0033, +0,0002] → sin diferencia |

**w calibrado:**

| Mercado | w | IC 95 % | Justificación |
|---|---|---|---|
| 1X2 | **0,00** | 0,00–0,00 | La curva de log-loss según w crece desde w = 0. En la validación anidada, la mezcla queda en +0,0001 frente a Pinnacle solo. |
| O/U 2.5 | **0,00** | 0,00–0,00 | Igual. |
| Tarjetas | no calibrable | — | No hay línea sharp histórica (ADR 0005). |
| Córners | no calibrable | — | No hay línea sharp histórica y el modelo no bate al ingenuo. |

**Qué significa para el negocio:** en 1X2 y O/U, p_final = p_sharp. El valor frente a Winamax solo puede venir de que Winamax pague más que el mercado sharp sin margen, es decir, de comparar precios, no de que el modelo sepa más que el mercado. Ver [ADR 0004](../adr/0004-blend-weight.md).

Informe completo, versionado: [phase-2-backtest/report.md](phase-2-backtest/report.md), con curvas de fiabilidad, calibración por liga, selección y tramo de cuota, rendimiento por temporada y comparación de métodos de de-vig.

## Qué incluye

| Pieza | Ubicación |
|---|---|
| Dataset con **auditoría de columnas** (pre-partido / post-partido / cierre) y hash | `footvalue/models/dataset.py` |
| Goles: Poisson con corrección Dixon-Coles, prior normal (regularización bayesiana), decaimiento temporal, xG opcional | `footvalue/models/goals.py` |
| Tarjetas: binomial negativa con offset de faltas esperadas, efecto árbitro (media y sesgo local), estado de juego esperado, contexto por liga | `footvalue/models/counts.py` |
| Córners: binomial negativa con estilo por equipo y estado de juego esperado | `footvalue/models/counts.py` |
| Backtest walk-forward con barreras anti-fuga | `footvalue/models/backtest.py` |
| De-vig (Shin, multiplicativo, potencia/"logarítmico") | `footvalue/calibration/devig.py` |
| Métricas, w anidado, IC bootstrap, fiabilidad, segmentos | `footvalue/calibration/evaluate.py` |
| Ajuste de hiperparámetros solo en validación | `footvalue/calibration/tuning.py` |
| Informe y manifiesto | `footvalue/calibration/report.py` |
| ADRs y glosario | `docs/adr/`, `docs/glossary.md` |

## Cómo ejecutarlo

```bash
make backtest
```

Tarda unos 6 minutos en 4 núcleos, con ajuste y ablaciones incluidos. Para una prueba rápida:

```bash
make backtest ARGS="--leagues E0 --no-ablations"
```

```bash
make test
```

Salidas en `reports/backtest/<run_id>/`: `report.md`, `metrics.json`, `predictions.csv.gz`, curvas de fiabilidad, `config_snapshot.yaml` y `manifest.json`. El w calibrado va además a `data/models/blend_weights.json`, junto con el hash del dataset, para las Fases 3-4.

## Integridad y anti-fuga (puntos del roadmap)

| Punto | Cómo se cumple |
|---|---|
| Test explícito de fuga temporal | `test_no_temporal_leakage_by_mutation`: se alteran todos los datos post-partido y de cierre desde la fecha de decisión, y todo lo posterior al bloque. Las predicciones salen idénticas. |
| Auditoría de columnas | Registro `Timing` por columna. `predict_block` rechaza columnas no pre-partido y entrenamientos con fechas ≥ la de decisión. |
| Versionado del dataset | sha256 del dataset en `manifest.json` y `blend_weights.json`. |
| Seeds y determinismo | Semilla única en config (bootstrap). Los ajustes son deterministas: el resultado es idéntico bit a bit con 1 y con 4 procesos (verificado). |
| Ficheros dorados | `tests/fixtures/golden/` (liga sintética MOCK). He verificado que el test falla si cambia el modelo. |
| Calibración por segmentos | Por liga, por selección y por tramo de cuota de Pinnacle, en el informe. |

## Desviaciones de la especificación (todas con evidencia; decídelas tú)

1. **Semivida de 365 días** en lugar de ~180. Con 180 empeora en validación (ADR 0006).
2. **Sin descanso** en el modelo de goles: empeora el log-loss en validación y en holdout. Probable causa: solo hay partidos de liga.
3. **Sin ritmo de juego en córners**: empeora en validación y en holdout. El estilo de cada equipo se mantiene.
4. **Dixon-Coles sin λ₃** (no es el bivariado completo). Ver ADR 0001.
5. **El offset de faltas en tarjetas se mantiene** porque lo pide la especificación, aunque el holdout sugiere quitarlo (en validación no es concluyente). **Decídelo tú.**

## Otros hallazgos

- **De-vig:** en Pinnacle 1X2, potencia 0,9914 · Shin 0,9915 · multiplicativo 0,9918 (pre-cierre). Las diferencias son de 10⁻⁴; mantengo Shin para 1X2 y multiplicativo para O/U, como fija la especificación.
- **Sustituto de Pinnacle:** el cierre de Betfair Exchange equivale al de Pinnacle. Para decidir antes del partido, la media del mercado sin margen está a 0,0003 de Pinnacle y Betfair Exchange pre-cierre es peor en 1X2 (+0,0097). **Decisión tuya** (ADR 0003).
- **Fiabilidad:** en 1X2, el modelo es algo conservador en probabilidades altas (predice 0,64 y ocurre el 0,72). En O/U es demasiado extremo en las colas.
- **Tarjetas:** la sobredispersión α tiende a 0 (Poisson) a nivel de equipo y partido.
- **xG:** sin efecto medible con los 2.326 partidos de 2026-27 que lo tienen.

## Supuestos (corrígelos)

| # | Supuesto |
|---|---|
| S21 | Regla de selección de hiperparámetros: mínimo de log-loss 1X2 + log-loss O/U en validación, con el mismo peso para ambos mercados. |
| S22 | Línea base ingenua de tarjetas y córners: frecuencia de la liga en los 365 días previos. |
| S23 | El total de tarjetas y córners se modela como suma de dos binomiales negativas independientes dado el partido. No se modela la correlación entre equipos (por ejemplo, partidos calientes). |
| S24 | Los equipos sin historial en la ventana (ascendidos) parten de la media de la liga. Esto probablemente los sobrevalora en las primeras jornadas. |
| S25 | Las cuotas pre-cierre de football-data (viernes/martes) se usan como "lo que sabrías al decidir". En vivo decidirás más cerca del cierre. |

## Fuera de alcance (no adelantado)

- Modelo de producción serializado para predecir partidos futuros: lo necesita la Fase 4, que es donde se construirá.
- Intervalos de credibilidad por predicción: Fase 3 (EV con encogimiento).
- Champion/challenger y drift: Fase 5.
