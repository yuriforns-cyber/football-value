# Registro de decisiones de arquitectura (ADR)

Cada ADR recoge la decisión, la alternativa descartada, el motivo y la evidencia. Las decisiones de las Fases 0 y 1 están en `docs/phases/phase-0.md` y `phase-1.md`.

| ADR | Decisión | Estado |
|---|---|---|
| [0001](0001-dixon-coles.md) | Poisson con corrección Dixon-Coles en lugar del Poisson bivariado completo | Aceptada |
| [0002](0002-sharp-line-and-leakage.md) | La mezcla usa Pinnacle **pre-cierre**; el cierre solo sirve de benchmark | Aceptada |
| [0003](0003-pinnacle-replacement.md) | Sustituto de Pinnacle: media del mercado pre-cierre para decidir y Betfair Exchange cierre para el CLV | Aceptada (2026-12-18) |
| [0004](0004-blend-weight.md) | w = 0 en 1X2 y O/U: el modelo no aporta frente al mercado | Aceptada (resultado) |
| [0005](0005-cards-corners-no-sharp.md) | Tarjetas y córners: sin w calibrable | Aceptada |
| [0006](0006-hyperparameters-and-ablations.md) | Hiperparámetros y variables decididos solo en validación (semivida 365, sin descanso, sin ritmo en córners) | Aceptada por el usuario (2026-12-18) |
| [0007](0007-ev-shrinkage-and-threshold.md) | EV encogido calibrado con datos (1X2 b = 0,56; O/U b = 0,86) y umbral = max(suelo, calibrado) | Aceptada (2026-12-18) |
| [0008](0008-cards-winamax-rule.md) | Tarjetas con la regla de Winamax (roja = 2, doble amarilla = 3) y corrección británica pendiente de medir | Aceptada |
| [0009](0009-cards-corners-recalibration.md) | Tarjetas y córners recalibrados con la frecuencia reciente de la liga | Aceptada (2026-12-24); confirmar con partidos nuevos |
| [0010](0010-inplay-price.md) | Directo: cálculo informativo desde las cuotas previas, medido solo al descanso, sin señales | Aceptada (2026-12-25) |
| [0011](0011-scanner-winamax.md) | Escáner con cuotas de Winamax por OddsPapi y Pinnacle simultánea; nunca apuesta | Aceptada; comprobada con cuotas reales (2026-12-25) |
| [0012](0012-tennis.md) | Tenis: Elo por superficie, que solo entra en el precio si mejora al mercado | Aceptada (2026-12-25); sin medir con datos reales |
| [0013](0013-validation.md) | Validación: rentabilidad por casa sin fuga temporal, niveles de evidencia, histórico y real por separado | Aceptada (2026-12-25) |
| [0014](0014-extra-markets.md) | Mercados derivados del marcador y 16 ligas en el escáner: doble cálculo, examen histórico previo, solo en papel | Aceptada (2026-12-25); rentabilidad sin demostrar |
