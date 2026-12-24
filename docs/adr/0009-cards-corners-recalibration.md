# ADR 0009 — Recalibración de tarjetas y córners con la frecuencia de la liga

**Problema.** El modelo de conteo exagera en estos mercados: sus probabilidades se alejan demasiado de la media de la liga. En las dos últimas temporadas no bate con claridad al ingenuo ni en tarjetas ni en córners.

**Decisión.** Añadir una capa posterior, `footvalue/calibration/recalibrate.py`:

`logit(p) = a + b·logit(p_modelo) + c·logit(p_liga)`, con b y c ≥ 0.

- `p_liga` es la frecuencia de esa línea en la liga durante los 365 días previos, la misma que usa el ingenuo.
- Un único ajuste por mercado, con todas las ligas y líneas juntas.
- El modelo original no cambia. Se activa por mercado en `model.recalibration.markets`; una lista vacía devuelve el comportamiento anterior.
- `make backtest` calcula los parámetros y los guarda en `data/models/recalibration.json`. Si `model.version` no coincide, no se aplican.

**Sin fuga.** Cada temporada usa parámetros ajustados con partidos anteriores al primer partido de esa temporada en cualquier liga. No basta con usar «temporadas anteriores»: unas ligas empiezan antes de que otras acaben. Hay una prueba que falla si se cambia ese corte.

**Evidencia** (backtest `20261224T210133Z_50a4ae36`, holdout 2021-22 a 2026-27, diferencia de log-loss, IC 95 %):

| Mercado | Modelo − ingenuo | Recalibrado − ingenuo | Recalibrado − modelo |
|---|---|---|---|
| Tarjetas | −0,0031 [−0,0052, −0,0010] | −0,0072 [−0,0084, −0,0059] | −0,0040 [−0,0050, −0,0031] |
| Córners | −0,0015 [−0,0032, +0,0000] | −0,0038 [−0,0047, −0,0030] | −0,0022 [−0,0030, −0,0014] |

En las dos últimas temporadas, el recalibrado también bate al ingenuo: −0,0065 [−0,0088, −0,0041] en tarjetas y −0,0042 [−0,0060, −0,0025] en córners.

**Límites.**
- La forma de la mezcla se eligió entre tres variantes mirando estas mismas temporadas. Los parámetros sí están fuera de muestra, pero la elección de la variante no: hay que confirmarla con partidos nuevos.
- Batir al ingenuo no es batir a la casa. Sigue sin haber cuotas de estos mercados (ADR 0005), así que no hay evidencia de rentabilidad.
- No mejora todas las ligas. En tarjetas, el sesgo medio empeora en Premier (−3,1 → −3,5 puntos), Championship, Escocia, LaLiga 2, Bundesliga, 2. Bundesliga y, muy poco, Eredivisie. En todas ellas la probabilidad corregida del over se queda corta.
- Los córners siguen con `betting_enabled: false`.

**Alternativas descartadas.** Recalibrar solo con el modelo (mejora menos) y añadir un término por liga con más peso a lo reciente (no mejora a la elegida).
