# ADR 0013 — Validación estadística

**Problema.** Había backtest de probabilidades, pero ninguna medida de si las señales ganan dinero, y la etiqueta «concluyente» solo contaba apuestas: con 500 y un margen que incluía el cero decía «sí».

**Decisión.** `make validate` y la página «Validación». Los modelos no cambian. Lo histórico (simulado) y lo real (señales en papel) van en pestañas distintas y no se suman nunca.

**Tres periodos por temporada de prueba** (desde `validation.test_from`, 2021-22: con las anteriores se eligieron los hiperparámetros, ADR 0006):

- *Entrenamiento*: el backtest progresivo reajusta los modelos solo con partidos anteriores.
- *Calibración*: el peso modelo/mercado y el encogimiento del EV se ajustan con temporadas anteriores a la de prueba. El fichero de producción (`value_calibration.json`) usa todo el histórico, así que aquí no sirve: habría fuga.
- *Prueba*: solo se mide. Se decide con cuotas previas; el cierre solo mide el CLV.

**Niveles de evidencia** (`validation/stats.py`):

| Nivel | Criterio |
|---|---|
| Rentable | ≥ 500 apuestas y todo el margen del yield > 0 |
| Prometedor | ≥ 100 y todo el margen del CLV > 0 |
| Sin demostrar | hay muestra y nada claro |
| Insuficiente / Sin datos | < 100 / 0 |
| Pierde | ≥ 100 y todo el margen del yield < 0 |

Los márgenes se calculan por partido, no por apuesta. Al comparar varios grupos el criterio se endurece (Bonferroni); el margen que se enseña sigue siendo el del 95 %.

**Evidencia** (backtest `20261224T210133Z_50a4ae36`, 2021-22 a 2026-27, 1 unidad por apuesta):

| Método | Cuota | Mercado | Apuestas | Yield [IC 95 %] | CLV | Nivel |
|---|---|---|---|---|---|---|
| Solo el modelo | mejor del mercado | 1X2 | 14.062 | −6,5 % [−9,1, −4,0] | −2,4 % | Pierde |
| Solo el modelo | mejor del mercado | goles | 14.454 | −3,0 % [−4,7, −1,3] | −2,2 % | Pierde |
| Escáner (Pinnacle) | mejor del mercado | 1X2 | 1.200 | +3,9 % [−5,3, +13,0] | +3,9 % | Prometedor |
| Escáner (Pinnacle) | mejor del mercado | goles | 553 | +3,1 % [−7,2, +12,6] | +3,1 % | Prometedor |
| Escáner (Pinnacle) | Bet365 | 1X2 | 153 | +6,0 % [−23,5, +37,4] | +0,2 % | Sin demostrar |
| Escáner (Pinnacle) | William Hill | 1X2 | 184 | +12,7 % [−6,6, +33,8] | +5,9 % | Prometedor |

Ninguna combinación es «Rentable». Confirmar una ventaja del 3 % pide unas 13.000 apuestas en goles y 23.000 en 1X2 con las cuotas del escáner; el CLV avisa con cientos.

**Cuotas por casa.** Los ficheros descargados ya traían Bet365, Bwin, William Hill, Interwetten, VC Bet, Ladbrokes y 1xBet. Se copian a `house_odds`, tabla aparte y protegida: `odds_snapshots` y el conjunto de datos de los modelos no cambian (mismo `dataset_hash`).

**Señales.** `paper_bets` guarda además deporte, cuota justa, muestra y estadísticas usadas, y ninguna columna de la detección se puede cambiar después. Aplazada: automática si el partido aparece jugado en otra fecha de la misma temporada. Cancelada: a mano, porque la fuente no lo dice. Si faltan resultados, `scan-loop` los descarga.

**Límites.**
- Winamax no tiene cuotas históricas: solo la validan las señales reales.
- Las cuotas previas no llevan hora exacta. La de una casa y la de Pinnacle pueden ser de momentos distintos, y eso crea valor aparente (sospecha en William Hill: CLV alto).
- «Mejor cuota del mercado» mezcla muchas casas: es un techo.
- Tarjetas y córners no tienen cuotas: se mide si aciertan, no si ganan.
- SUPUESTO: una apuesta aplazada es nula. Depende de las reglas de la casa.
- El bankroll simulado aplica Kelly, tope por apuesta y tope diario; no los topes por liga, equipo o mercado, ni los stops.
