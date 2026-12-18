# ADR 0004 — w = 0 en 1X2 y O/U 2.5

**Resultado.** w final = 0,00 en los dos mercados (IC 95 %: 0,00–0,00). En la validación anidada, w también sale 0 en casi todas las temporadas (1X2: 0,10 en 2020-21 y 0 después). En holdout, el modelo es peor que Pinnacle pre-cierre: +0,0203 [+0,0183, +0,0223] en 1X2 y +0,0073 [+0,0060, +0,0086] en O/U 2.5.

**Consecuencia para las Fases 3-4.** p_final = p_sharp. El EV contra Winamax solo saldrá de que **Winamax pague más que el mercado sharp sin margen**, es decir, de comparar precios, no de que el modelo sepa algo que el mercado no sabe. Es una fuente de valor legítima, a menudo la más realista, pero conviene tenerlo claro: el modelo no aporta información en estos mercados.

**Alternativa evaluada y descartada.** Ninguna mezcla lineal con w > 0 mejora a Pinnacle solo; la curva de log-loss según w es monótona creciente desde w = 0.

**Lo que no se ha probado.** Mezcla en escala logit (*logarithmic pooling*). La especificación pide mezcla lineal. Queda como *challenger*.
