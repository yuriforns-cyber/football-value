# Glosario

## Mercados (MVP)

| Id | Mercado | Selecciones | Línea | Resultado |
|---|---|---|---|---|
| `match_odds_1x2` | 1X2 | home / draw / away | — | Goles a los 90 minutos (FTHG/FTAG) |
| `total_goals` | Más/menos goles | over / under | 2.5 | Goles locales + visitantes > línea |
| `total_cards` | Tarjetas totales | over / under | 3.5 / 4.5 / 5.5 | (amarillas × c_am + rojas × c_roja) de ambos equipos > línea. Pesos en `cards_counting`. **Ojo:** en Inglaterra y Escocia la fuente no cuenta la primera amarilla de una doble amarilla. |
| `total_corners` | Córners totales | over / under | 8.5 / 9.5 / 10.5 | Córners locales + visitantes > línea |

## Tipos de cuota (`odds_snapshots.snapshot_kind`)

| Tipo | Significado | ¿Se puede usar para predecir? |
|---|---|---|
| `pre_closing` | football-data: captura del viernes o martes por la tarde | Sí: se conoce antes de decidir |
| `closing` | Cuota de cierre (en el pitido inicial) | **No.** Solo para benchmark y CLV |
| `manual` | Cuota introducida en la interfaz (Fase 4) | Sí |
| `opening`, `intraday` | Reservados para fuentes con hora de captura | Sí |

## Instante de conocimiento de cada columna (`footvalue/models/dataset.py`)

| Clase | Columnas | Uso permitido |
|---|---|---|
| PRE_MATCH | ids, liga, temporada, fecha, árbitro, días de descanso, cuotas pre-cierre | Inputs del partido a predecir |
| POST_MATCH | goles, tiros, tiros a puerta, córners, faltas, tarjetas, xG | Solo de partidos **anteriores** (entrenamiento) |
| CLOSING | cuotas de cierre | Solo benchmark y CLV; nunca como input |

## Casas y fuentes de cuota

| Id | Qué es |
|---|---|
| `pinnacle` | Pinnacle (PS*/P*). Línea sharp hasta mitad de 2025-26. |
| `betfair_exchange` | Betfair Exchange (BFE*). Desde 2024-25. |
| `market_avg` / `market_max` | Media y máximo del mercado según football-data (Avg*/Max*). |
| `betbrain_avg` / `betbrain_max` | Agregados de Betbrain hasta 2018-19 (BbAv*/BbMx*). |
| `winamax` | Casa con la que operas. No tiene histórico en football-data. |

## Métricas

| Métrica | Definición | Lectura |
|---|---|---|
| Log-loss | −media de log p(resultado observado). En 1X2 es multiclase (por partido); en O/U, binaria (por partido y línea). | Menor es mejor. Es la métrica que decide. |
| Brier | Media de (p − y)². En 1X2 se suma sobre las 3 selecciones. | Menor es mejor. |
| Diferencia de log-loss | modelo − referencia en la misma muestra de partidos | Negativa = el modelo es mejor |
| IC bootstrap | Intervalo al 95 % remuestreando **partidos** (semilla fija) | Si contiene el 0, no hay diferencia demostrada |
| Fiabilidad | Frecuencia observada por tramo de probabilidad prevista | En la diagonal = bien calibrado |
| Sesgo de segmento | p media − frecuencia observada en el segmento | Positivo = sobreestima |
| w | Peso del modelo en p_final = w·p_modelo + (1 − w)·p_sharp | 0 = solo mercado, 1 = solo modelo |
| w anidado | w elegido solo con temporadas anteriores a la evaluada | Estimación honesta del procedimiento |
| De-vig | Quitar el margen de la casa a las probabilidades implícitas | Shin / multiplicativo / potencia ("logarítmico") |
| CLV | Valor frente al cierre: tu cuota comparada con la de cierre sin margen (Fase 5) | Positivo de forma sostenida = ventaja real |

## Validación

| Término | Definición |
|---|---|
| Walk-forward | Reajuste cada 7 días con datos **anteriores** a la fecha de reajuste; se predice la semana siguiente. |
| Temporadas de entrenamiento | Las 3 primeras de cada liga: nunca se evalúan. |
| Validación | Las 2 siguientes: solo sirven para elegir hiperparámetros. |
| Holdout | El resto: el veredicto se da aquí. |
| Ablación | Repetir el backtest quitando o añadiendo una variable para medir su efecto fuera de muestra. |
| Recalibración | Corrección de las probabilidades de tarjetas y córners con la frecuencia reciente de la liga (ADR 0009). |
