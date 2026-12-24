# ADR 0010 — Cálculo en directo

**Problema.** Saber qué probabilidad tiene cada resultado con el partido empezado.

**Decisión.** `footvalue/models/inplay.py` parte de las cuotas **previas** (media del mercado), no del modelo propio, que no mejora al mercado (ADR 0004). De ellas saca los goles esperados de cada equipo y calcula los que faltan con una Poisson. Tres ajustes, estimados con segundas partes reales: qué parte de los goles cae en cada mitad, cuánto cambia el ritmo de quien va perdiendo o ganando, y una corrección del empate.

**Evidencia.** `make inplay-backtest`, 41.158 partidos de 2019-20 a 2026-27, medido **al descanso**. Cada temporada se predice con partidos anteriores a su inicio. Diferencia de log-loss frente a la frecuencia histórica de cada marcador, IC 95 %:

| Mercado | Cálculo | Frecuencia | Diferencia |
|---|---|---|---|
| 1X2 | 0,8205 | 0,8623 | −0,0418 [−0,0442, −0,0394] |
| Goles 2,5 | 0,5557 | 0,5641 | −0,0084 [−0,0097, −0,0071] |

**Límites.**
- La frecuencia por marcador es una referencia fácil: no sabe quién era favorito. Batirla no es batir a una casa.
- No hay cuotas en directo, así que no se puede saber si da valor. Por eso la página informa y **nunca crea señales**.
- Fuera del descanso no está comprobado: se supone un ritmo constante dentro de cada parte.
- La base no dice en qué minuto llegan las rojas. Con expulsados no se da precio.
- El marcador lo escribe el usuario. El plan gratuito del proveedor de cuotas no incluye directo.
