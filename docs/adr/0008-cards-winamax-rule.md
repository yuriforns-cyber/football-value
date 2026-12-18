# ADR 0008 — Tarjetas con la regla de Winamax

**Regla (reglamento de Winamax España, aportado por el usuario el 2026-12-18).**
- Amarilla = 1 y roja = 2. La segunda amarilla se ignora, así que una doble amarilla vale 3, igual que amarilla + roja directa.
- Solo cuentan los jugadores en el campo: no los suplentes, sustituidos ni técnicos.
- Cuentan los 90 minutos y el descanso; nada después del pitido final.
- Proveedor de datos: Opta.

**Decisión.**
- `cards_counting` pasa de roja = 1 a roja = 2. El objetivo del modelo se calcula en un único sitio: `card_points` en `footvalue/models/counts.py`.
- La liquidación exacta a partir de eventos está en `settle_cards` (`footvalue/valuation/settlement.py`).

**Corrección del análisis que aportaste.** No es cierto que football-data registre una doble amarilla como "2 amarillas + 1 roja". Según su `notes.txt`:

| Ligas | football-data en una doble amarilla | amarilla + 2×roja | Winamax | Diferencia |
|---|---|---|---|---|
| 13 ligas europeas | 1 amarilla + 1 roja | 3 | 3 | ninguna |
| Inglaterra y Escocia (E0, E1, SC0) | 0 amarillas + 1 roja | 2 | 3 | **−1** |

**Corrección británica.** Se suma (cuota de rojas por doble amarilla) × rojas, mediante `cards_counting.uk_second_yellow_share`. **Sin medir:** API-Football suspendió la cuenta antes de descargar los eventos. Hasta medirla (valor `null`), el objetivo en esas 3 ligas se queda corto en 1 por cada expulsión por doble amarilla. Es un sesgo pequeño en media (rojas por partido ≈ 0,2), pero concentrado en los partidos con expulsión.

**Evidencia** (backtest `20261218T133436Z_9b8f6666`, holdout): con la regla nueva el modelo sigue batiendo al ingenuo, −0,0030 [−0,0052, −0,0010]. Sobreestima ligeramente: +1,6 puntos en el over 3.5 y +1,3 en el over 4.5.

**Diferencias residuales (no corregibles con football-data).**
- Tarjetas a banquillo o técnicos y tarjetas posteriores al pitido: football-data no las separa.
- Córners: Winamax cuenta los **lanzados**, y un córner repetido cuenta como uno. football-data (HC/AC) no documenta cómo cuenta los repetidos.
