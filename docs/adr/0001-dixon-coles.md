# ADR 0001 — Poisson con corrección Dixon-Coles

**Decisión.** Dos Poisson condicionalmente independientes con la corrección τ de Dixon-Coles en los marcadores 0-0, 1-0, 0-1 y 1-1. Ataque y defensa llevan un prior normal (regularización bayesiana), y se aplica decaimiento temporal.

**Alternativa descartada.** Poisson bivariado completo (Karlis-Ntzoufras), con un término de covarianza λ₃ común a ambos equipos.

**Motivo.**
1. La dependencia que importa para 1X2 y O/U 2.5 está en los marcadores bajos, y eso lo corrige Dixon-Coles.
2. Según la literatura, λ₃ suele salir próximo a 0 en ligas de fútbol (sin verificar aquí).
3. Con gradiente analítico, el ajuste tarda unos 8 ms, lo que permite unos 5.000 reajustes en el backtest.

**Lo que no se ha hecho.** No he comparado el bivariado completo fuera de muestra. Queda como *challenger* para la Fase 5: según tu regla, solo entraría si bate al actual en log-loss fuera de muestra.

**Desviación.** Tu especificación pide un "Poisson bivariado con corrección Dixon-Coles". Lo implementado es Dixon-Coles, que es bivariado en la distribución conjunta, pero no el bivariado con λ₃.
