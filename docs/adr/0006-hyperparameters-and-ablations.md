# ADR 0006 — Hiperparámetros y variables decididos solo en validación

**Protocolo.**
- Temporadas de cada liga: 3 de entrenamiento, 2 de validación (2019-20 y 2020-21) y holdout (2021-22 a 2026-27).
- Hiperparámetros y variables se eligen con la validación, mediante una regla fijada de antemano. El holdout solo confirma.

**Decisiones.**

| Parámetro / variable | Validación | Holdout | Decisión |
|---|---|---|---|
| Semivida: 180 días (especificación) frente a 365 | objetivo 1,7045 frente a 1,7001 (con prior 0,35) | — | **365 días** (desviación de la especificación) |
| prior_sd de ataque y defensa | mínimo en 0,25 (superficie casi plana: ±0,0005) | — | 0,25 |
| Descanso (diferencia de días) | empeora 1X2: +0,0006 [+0,0001, +0,0011] | +0,0005 [+0,0002, +0,0007] | **fuera** |
| Ritmo (tiros) como offset en córners | empeora: +0,0015 [+0,0004, +0,0026] | +0,0012 [+0,0006, +0,0017] | **fuera** (desviación de la especificación; el estilo queda en los efectos de equipo) |
| Offset de faltas esperadas en tarjetas | quitarlo: −0,0006 [−0,0012, +0,0001] (no concluyente) | quitarlo: −0,0008 [−0,0013, −0,0004] | **se mantiene**, porque lo pide la especificación y la validación no da evidencia. El holdout apunta a quitarlo: **decídelo tú** |
| xG de football-data (peso 0,5) | sin xG en validación | +0,0000 (2.326 partidos de 2026-27) | **0** hasta tener más muestra |

**Error de proceso corregido.** Mi primera decisión sobre el descanso miraba una ablación que incluía el holdout. La rehice solo con validación y salió lo mismo.

**Por qué el descanso no funciona, probablemente.** Solo hay partidos de liga. El descanso calculado ignora copas y competiciones europeas, así que mide mal la carga real de partidos.

**Estado (2026-12-18):** el usuario acepta todas las desviaciones y mantener el offset de faltas en tarjetas tal como está. Se revisará como *challenger* en la Fase 5.
