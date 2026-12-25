# footvalue

Motor local de detección de valor en apuestas de fútbol. Dado un partido introducido a mano, calcula cuotas justas por mercado, las compara con la cuota de la casa, calcula EV y propone un stake (Kelly fraccional). La decisión final es siempre manual. Todo queda registrado para medir CLV y rendimiento.

**Estado: las 6 fases (0-5) construidas.** `make ui` para decidir, `make daily` para el día a día, `make evaluate` para medir. Fase 2: el modelo no bate a la línea sharp (w = 0). Detalle en [docs/phases/](docs/phases/) y [docs/runbook.md](docs/runbook.md).

Además, opcionales: escáner de cuotas de Winamax con avisos ([ADR 0011](docs/adr/0011-scanner-winamax.md) y [ADR 0014](docs/adr/0014-extra-markets.md)), cálculo en directo ([ADR 0010](docs/adr/0010-inplay-price.md)), tenis ([ADR 0012](docs/adr/0012-tennis.md)) y acceso con usuario. Ninguno apuesta.

Para saber si las señales funcionan: `make validate` y la página «Validación» ([ADR 0013](docs/adr/0013-validation.md)). Hoy ninguna combinación está demostrada como rentable.

## Requisitos

- Python ≥ 3.11
- GNU Make
- Sin servicios cloud de pago

## Puesta en marcha

```bash
make setup
```

```bash
make test
```

GitHub ejecuta estas mismas pruebas en Linux y Windows con cada cambio (`.github/workflows/tests.yml`), sin claves y sin descargar datos.

Después rellena `.env` (creado desde `.env.example`). `make help` lista todos los comandos.

## Ingesta

```bash
make ingest
```

Es reanudable: si la cortas, la siguiente ejecución sigue donde se quedó. Reejecutarla no duplica nada. La primera carga completa tarda unos 8 minutos (176 ficheros a 1 petición cada 2,5 s). Detalle, cobertura real y CSV manuales en [docs/phases/phase-1.md](docs/phases/phase-1.md).

## Estructura

```
config.yaml                 # todos los parámetros
.env.example                # secretos esperados (sin valores)
footvalue/
  settings.py               # carga de config y secretos, config_version
  cli.py                    # python -m footvalue <comando>
  schemas/                  # pydantic: config, filas canónicas, enumerados
  db/migrations/            # SQL versionado (0001_initial.sql)
  ingest/                   # Fase 1: crudo, cola, entidades, pipeline
  ingest/parsers/           # un parser por fuente, sin red
  models/                   # Fase 2: dataset, goles, tarjetas/córners, backtest
  calibration/              # Fase 2: de-vig, métricas, w, recalibración, informe
  valuation/                # Fase 3: EV, stake, libro, riesgo, motor
  ui/                       # Fase 4: service.py (lógica) + app.py (Streamlit)
  evaluation/               # Fase 5: liquidación, CLV, métricas, drift, challenger
  scan/                     # escáner: cuotas de Winamax por OddsPapi, emparejar, valorar
  validation/               # rentabilidad histórica por casa, evidencia y señales reales
  tennis/                   # tenis: lectura de ficheros y modelo de ganador
  alerts.py, access.py      # avisos (app y Telegram) y acceso con usuario
data/raw/<fuente>/<fecha>/  # crudo inmutable + .meta.json (Fase 1)
data/manual/<fuente>/       # fallback manual por CSV (mismo parser)
reports/                    # informes (ingest_coverage.csv)
docs/phases/                # README y supuestos de cada fase
docs/adr/                   # decisiones de diseño (ADR)
docs/glossary.md            # glosario de mercados, campos y métricas
tests/
```

## Fases

| Fase | Contenido | Estado |
|---|---|---|
| 0 | Esqueleto | ✅ [docs/phases/phase-0.md](docs/phases/phase-0.md) |
| 1 | Ingesta | ✅ [docs/phases/phase-1.md](docs/phases/phase-1.md) |
| 2 | Modelo y calibración | ✅ [docs/phases/phase-2.md](docs/phases/phase-2.md) |
| 3 | Valor y stake | ✅ [docs/phases/phase-3.md](docs/phases/phase-3.md) |
| 4 | Interfaz | ✅ [docs/phases/phase-4.md](docs/phases/phase-4.md) |
| 5 | Evaluación | ✅ [docs/phases/phase-5.md](docs/phases/phase-5.md) |

## Convenciones

- Identificadores y ficheros en inglés; UI, logs y mensajes en español.
- Ningún valor hardcodeado: todo en `config.yaml`. Secretos solo en `.env`.
- Tablas de crudo con `source` y `fetched_at`; derivados solo en vistas (`v_*`).
- `odds_snapshots` es de solo inserción (lo impone la base de datos).
- Validación siempre temporal; nunca aleatoria.
