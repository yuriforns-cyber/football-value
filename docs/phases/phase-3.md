# Fase 3 — Valor y stake (CERRADA 2026-12-18)

Aceptada por el usuario. Los supuestos S26–S34 se dan por buenos de momento y se revisarán al final del proyecto.

## Revisión de cierre (stake y riesgo)

- **Invariantes del stake con 10.000 casos aleatorios:** nunca es negativo; nunca supera el 2 %, ningún tope ni el Kelly sin recortar; siempre es múltiplo de 0,50 €; si no es 0, es ≥ 1 €; con EV ≤ 0 es siempre 0. Todos se cumplen.
- **Fallo corregido 1:** desde `quote`, el tope por partido usaba una clave de texto y nunca encontraba las apuestas abiertas, que el libro identifica por `match_id`. Ahora `quote` busca el `match_id` en la base. Si el partido aún no está cargado (lo normal en partidos futuros), avisa de que ese tope no se puede aplicar; los topes por equipo y liga sí se aplican. En la Fase 4 las decisiones se registrarán siempre con `match_id`.
- **Fallo corregido 2:** el registro de stops "una vez al día" usaba el día UTC mientras los stops se miden en hora de Madrid. Ahora usa el día local (con test de la franja 00:00–01:00).
- **Comportamiento a conocer:** una apuesta anulada (void) corta la racha de pérdidas del enfriamiento.

## Qué incluye

| Pieza | Ubicación |
|---|---|
| EV (con comisión de exchange), cuota justa y encogimiento | `footvalue/valuation/ev.py` |
| Kelly fraccional con topes, explicable (qué tope manda) | `footvalue/valuation/stake.py` |
| Calibración del encogimiento y del umbral por mercado | `footvalue/valuation/calibration.py` |
| Libro: bankroll, P&L realizado y exposición abierta (todo derivado, nada almacenado) | `footvalue/valuation/ledger.py` |
| Bloqueos: kill switch, stops diario y semanal, drawdown, enfriamiento, stop por CLV, cuenta cerrada | `footvalue/valuation/risk.py` |
| Motor que une todo y genera la ficha de valoración | `footvalue/valuation/engine.py` |
| Migración `0003_risk` (eventos de riesgo, cuentas, snapshots de config, ejecuciones) | `footvalue/db/migrations/` |
| Log JSON con `run_id` y versiones; snapshot de config por ejecución | `footvalue/logging_setup.py`, `footvalue/ops/runs.py` |
| Tests | `tests/test_valuation.py` (40 tests; 184 en total) |

## Cómo ejecutarlo

```bash
make calibrate-value
```

```bash
make quote ARGS="--market match_odds_1x2 --selection home --odds 2.30 --league E0 --home Arsenal --away Chelsea --sharp-odds 2.10,3.50,3.70"
```

```bash
make risk-status
```

```bash
make kill REASON="motivo"
```

```bash
make unkill REASON="motivo"
```

```bash
make account ARGS="--bookmaker winamax --status limited --max-stake 15 --note 'límite aplicado'"
```

```bash
make test
```

`quote` es un **dry-run**: no escribe en la base. Con w = 0 (Fase 2), p_final = p_sharp, la de-vig de las cuotas de referencia que indiques (por ADR 0003, la media del mercado pre-cierre). Para tarjetas y córners hace falta el modelo de producción (Fase 4); mientras, `--p` permite indicar la probabilidad a mano.

## Criterio de aceptación

Tests unitarios de EV y de recorte del stake por topes y bankroll (`tests/test_valuation.py`):
- EV con y sin comisión, y rechazo de entradas inválidas.
- Kelly sin ventaja = 0.
- Recorte por cada tope por separado: % de bankroll, exposición diaria, partido, equipo, liga, mercado y límite de la cuenta.
- Cuando hay varios topes, manda el más restrictivo. El redondeo hacia abajo nunca supera un tope.
- Stake mínimo, bankroll 0 y escalado con el bankroll.

## Ejemplo real (Arsenal–Chelsea ficticio, cuotas de referencia 2,10 / 3,50 / 3,70)

```
match_odds_1x2 · home · winamax @ 2.30
  Cuota justa 2.153 (p_final 0.4644) · p_sharp 0.4644
  EV sin encoger +6.82% · EV encogido +5.88% [calibrado match_odds_1x2 cuota (2, 3] n=5668]
  Umbral 3.00% [suelo de config (3.0% ≥ calibrado 0.0%)]
  Stake sugerido 65.50 € — Kelly 0.25 = 65.54 €; redondeado a 65.50 €
  >>> SEÑAL: APOSTAR
```

Con la cuenta marcada como limitada a 15 €, el mismo caso propone 15 € ("recortado por 'límite_cuenta'"). Con el kill switch activo propone 0 € y muestra el bloqueo.

## Reglas de riesgo (config `risk`, `staking`)

| Regla | Valor | Efecto |
|---|---|---|
| Kelly | 0,25 sobre p_final | — |
| Tope por apuesta | 2 % del bankroll (100 €) | recorta |
| Exposición diaria | 10 % del bankroll | recorta |
| Exposición abierta por partido / equipo / liga / mercado | 3 % / 4 % / 6 % / 8 % | recorta (evita apuestas correlacionadas) |
| Límite de la cuenta | histórico en `bookmaker_accounts` | recorta |
| Cuota mínima y máxima | 1X2 1,3-8; O/U, tarjetas y córners 1,4-4 | filtra |
| Stake mínimo | 1 €, redondeo a 0,50 € | filtra |
| Stop diario / semanal | −5 % / −10 % de P&L realizado | bloquea |
| Drawdown | −20 % desde el máximo | bloquea |
| Enfriamiento | 8 pérdidas seguidas → 24 h | bloquea (se registra aparte) |
| Stop por CLV | CLV medio ≤ 0 en las últimas 100 | bloquea (se activa cuando la Fase 5 calcule el CLV) |
| Kill switch | manual | bloquea todo |

Cada stop automático se registra una vez al día en `risk_events`, que es de solo inserción.

## Decisiones y supuestos (corrígelos)

| # | Supuesto / decisión |
|---|---|
| S26 | **Córners no apostables** (`betting_enabled: false`): el modelo no bate a la línea base ingenua (ADR 0005). |
| S27 | Tarjetas apostables con umbral del 5 % y encogimiento por defecto b = 0,5, porque no hay datos para calibrarlo. |
| S28 | Topes de exposición por partido, equipo, liga y mercado: 3 / 4 / 6 / 8 %. |
| S29 | Stops: −5 % diario, −10 % semanal y −20 % de drawdown. Días y semanas en hora de Madrid. |
| S30 | Enfriamiento tras 8 pérdidas seguidas, durante 24 h. Con cuota ~2 y EV+, una racha así ocurre en torno al 0,4 % de las secuencias: no indica fallo del modelo. |
| S31 | Rangos de cuota apostable por mercado (tabla anterior). |
| S32 | Suelo de EV del 3 % en 1X2 y O/U, como margen de ejecución sobre el 0 % calibrado. |
| S33 | Stake con Kelly sobre p_final sin encoger (especificación). Alternativa: sobre la p encogida (ADR 0007). |
| S34 | La exposición cuenta el stake sugerido mientras no se registre el real (conservador). |

## Fuera de alcance (no adelantado)

- Registro de decisiones, el botón de aceptar/rechazar y el modo dry-run del flujo con escritura: Fase 4.
- Cálculo de CLV y alimentación del stop por CLV: Fase 5.
- Fuente en vivo de cuotas de referencia (ADR 0003): Fases 3-4. Hoy las indicas en `quote`.
