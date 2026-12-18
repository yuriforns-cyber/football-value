# ADR 0007 — EV encogido calibrado con datos y umbral por mercado

**Decisión.** EV encogido = a + b·EV, con a y b estimados por mercado y tramo de cuota. Para ello se hace una regresión del EV medido contra el **cierre** de Pinnacle sobre el EV que se veía en el **pre-cierre**, a la cuota máxima del mercado. La señal exige EV encogido ≥ umbral. Umbral efectivo = max(suelo de config, umbral calibrado).

**Alternativas descartadas.**
- Factor de encogimiento fijo (p. ej. ×0,5): arbitrario.
- p − z·σ: el ruido simétrico no explica la pérdida de EV. La pérdida viene del **sesgo de selección**: eliges justo donde el EV parece alto.

**Evidencia** (`make calibrate-value`, 2016-2025):

| Mercado | EV_cierre ≈ a + b·EV_pre | n |
|---|---|---|
| 1X2 | 0,0019 + **0,559**·EV_pre | 28.348 |
| O/U 2.5 | 0,0021 + **0,856**·EV_pre | 10.269 |

Por tramo de cuota en 1X2, b vale 0,86 (cuota ≤ 1,5), 1,00 (1,5-2), 0,82 (2-3), **0,53** (3-5) y 0,61 (> 5). En los outsiders, la mitad del EV aparente es ruido de selección.

**Umbral calibrado = 0 %**: con la cuota máxima del mercado, cualquier EV encogido positivo conservó EV positivo al cierre con significación. Manda el suelo de config (3 % en 1X2 y O/U), que es un margen de seguridad por ejecución (SUPUESTO).

**Limitaciones.**
1. Está medido con la mejor cuota del mercado (Max), no con Winamax.
2. Usa la línea del viernes. Si decides más cerca del partido, el encogimiento real puede ser menor.
3. En tarjetas y córners no hay datos: se usa b = 0,5 por defecto (SUPUESTO).

Se recalibrará con tus apuestas registradas (Fase 5).

**Stake.** Kelly 0,25 sobre p_final **sin encoger**, como pide la especificación. Alternativa no aplicada: Kelly sobre la p encogida, que con b = 0,56 reduciría el stake en 1X2 de forma notable. Decisión tuya.
