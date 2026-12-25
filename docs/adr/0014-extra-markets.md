# ADR 0014 — Más mercados y más ligas en el escáner

**Problema.** El escáner solo leía dos ligas y dos mercados (1X2 y goles 2,5), aunque la misma respuesta de OddsPapi trae entre 70 y 129 mercados de Winamax por partido sin gastar más peticiones.

**Decisión.** Valorar los mercados que se deducen del marcador: otras líneas de goles, goles por equipo, hándicap asiático (líneas enteras y medias), ambos marcan, doble oportunidad y empate no válido. Los modelos no cambian y no hay ninguno nuevo. Córners y tarjetas se comparan, pero solo a título informativo.

**Tres probabilidades por cuota** (`scan/extra.py`):

- *Referencia*: Pinnacle en ese mercado y en la misma pasada, sin margen. Doble oportunidad y empate no válido se calculan desde su 1X2. Decide el EV.
- *Cruzada*: matriz de marcadores que reproduce exactamente el 1X2 y el más de 2,5 de Pinnacle, con una corrección por apuesta sacada del histórico. Tiene que confirmar el valor.
- *Propia*: la matriz del modelo de goles. Se enseña y se guarda, pero no decide.

**Una señal exige**: referencia completa, línea aprobada en el examen, EV encogido ≥ 3 % (encogimiento por defecto, a la mitad), cuota entre 1,40 y 4,00, precio con hora, EV ≤ 15 % y valor también según la cruzada. Como mucho una por partido, porque casi todas son la misma apuesta con otro nombre. Siempre en papel, con importe 0.

**Evidencia** (`make validate-markets`, 24.531 partidos con cuotas previas de Pinnacle, 2021-22 a 2025-26). La corrección se ajusta con 2021-22 a 2023-24 y se examina desde 2024-25. Aprueban las 34 apuestas medidas. Error logarítmico en el examen, menos es mejor:

| Apuesta | Partidos | Frecuencia de la liga | Modelo propio | Cruzada |
|---|---|---|---|---|
| Más de 1,5 goles | 7.719 | 0,5569 | 0,5521 | 0,5458 |
| Más de 3,5 goles | 7.719 | 0,6025 | 0,5930 | 0,5870 |
| Local, más de 1,5 | 7.719 | 0,6835 | 0,6487 | 0,6362 |
| Visitante, más de 1,5 | 7.719 | 0,6415 | 0,6144 | 0,6057 |
| Hándicap local −1,5 | 7.719 | 0,5157 | 0,4732 | 0,4626 |
| Ambos marcan | 7.719 | 0,6912 | 0,6893 | 0,6852 |

El modelo propio queda por detrás de la cruzada en las 34. Por eso no decide.

**Rentabilidad: sin demostrar.** Solo hay cuotas antiguas de hándicap. Con estas mismas reglas salen 8 apuestas en Bet365 (2 aciertos) y 30 con la mejor cuota del mercado (−8,4 %, margen de −44 % a +28 %). Muy pocas para concluir nada.

**Primera lectura real** (cuotas guardadas el 2026-12-25, 8 partidos de Premier): 505 cuotas valoradas en vez de 40, ninguna señal. La referencia y la cruzada difieren de media entre 0,2 y 1,6 puntos según el mercado, así que líneas y lados están bien interpretados.

**Primera pasada con varias ligas** (2026-12-25, 18:10): 38 de 38 partidos de cinco ligas, 2.311 cuotas, ninguna señal, 2 peticiones.

**Ligas.** Las 16 del modelo, por orden de preferencia. Cada pasada lee las 5 primeras que tengan partidos en las próximas 48 h y gasta 2 peticiones, igual que antes con dos ligas. `max_groups_per_scan: 2` leería 10 por el doble.

**Fuera, y por qué.**
- Primera parte, resultado exacto y goleador: sin cálculo comprobado.
- Líneas de cuarto (2,25): reparten la apuesta en dos, y Winamax no ofrecía ninguna en la lectura del 2026-12-25.
- Córners y tarjetas: sin un segundo cálculo que confirme a Pinnacle, y en tarjetas no está comprobado que las dos casas cuenten igual.
- Aces y resto del tenis: no hay datos descargados.
- Lesiones, alineaciones y jugadores: ninguna fuente activa los da. La página lo avisa.

**Límites.**
- «Apta» quiere decir que la probabilidad es fiable, no que se gane dinero.
- El examen mide la cruzada. La cuota directa de Pinnacle en estos mercados no tiene histórico, salvo en hándicap.
- La cruzada y la referencia vienen de la misma casa: detectan errores de un mercado secundario, no un error general de Pinnacle.
- Se guardan unas 60 cuotas por partido y pasada. Con cuatro pasadas al día la base puede crecer unos cientos de MB al año.
