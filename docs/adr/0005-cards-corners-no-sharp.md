# ADR 0005 — Tarjetas y córners sin w calibrable

**Problema.** football-data no publica cuotas de tarjetas ni de córners. No hay línea sharp histórica con la que comparar ni con la que calibrar w.

**Decisión.** Benchmark contra un modelo ingenuo (frecuencia de la liga en los 365 días previos). w se marca como "no calibrable" en `blend_weights.json`.

**Evidencia (holdout).**
- Tarjetas: el modelo bate al ingenuo, −0,0041 [−0,0062, −0,0021].
- Córners: **no lo bate**, −0,0016 [−0,0033, +0,0002].

**Consecuencia para la Fase 3.** En estos mercados no hay prueba de que el modelo supere al mercado, porque no hay mercado con el que compararlo. Recomendación: no apostar córners con este modelo y, en tarjetas, exigir un umbral de EV alto o empezar a registrar cuotas de Winamax para poder calibrar más adelante. Lo decides en la Fase 3.

**Además** sigue pendiente el S7: cómo cuenta Winamax las tarjetas.
