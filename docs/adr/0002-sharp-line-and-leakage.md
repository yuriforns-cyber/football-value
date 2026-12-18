# ADR 0002 — Pinnacle pre-cierre en la mezcla; el cierre solo para benchmark

**Decisión.** En p_final = w·p_modelo + (1 − w)·p_sharp, p_sharp es Pinnacle **pre-cierre** sin margen. El cierre no entra nunca como input: solo sirve para el benchmark y el CLV.

**Alternativa descartada.** Usar el cierre como p_sharp, que es lo habitual en muchos backtests.

**Motivo.** En vivo decides antes del cierre. Usar el cierre en el backtest es una fuga: el benchmark mejora unas 0,003-0,004 de log-loss en 1X2 (Pinnacle pre 0,9865 frente a cierre 0,9831 en holdout) y los resultados saldrían inflados.

**Cómo se garantiza.** El registro de columnas clasifica el cierre como `CLOSING`. `predict_block` rechaza cualquier columna que no sea pre-partido, y el test de mutación altera el cierre sin que cambien las predicciones.

**Pendiente en la Fase 1.** La captura pre-cierre de football-data es del viernes o martes y su hora exacta no se conoce (`captured_at_exact = 0`). En vivo tu cuota será más cercana al cierre que eso.
