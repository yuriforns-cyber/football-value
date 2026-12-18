# footvalue

Motor local de detección de valor en apuestas de fútbol. Dado un partido introducido a mano, calcula cuotas justas por mercado, las compara con la cuota de la casa, calcula EV y propone un stake (Kelly fraccional). La decisión final es siempre manual. Todo queda registrado para medir CLV y rendimiento.

**Estado: Fase 0 (esqueleto).** Todavía no hay lógica de negocio.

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

Después rellena `.env` (creado desde `.env.example`). `make help` lista todos los comandos.

## Estructura

```
config.yaml                 # todos los parámetros
.env.example                # secretos esperados (sin valores)
footvalue/
  settings.py               # carga de config y secretos, config_version
  cli.py                    # python -m footvalue <comando>
  schemas/                  # pydantic: config, filas canónicas, enumerados
  db/migrations/            # SQL versionado (0001_initial.sql)
  ingest/parsers/           # Fase 1
  models/ calibration/      # Fase 2
  valuation/                # Fase 3
  ui/                       # Fase 4
  evaluation/               # Fase 5
data/raw/<fuente>/<fecha>/  # crudo inmutable + .meta.json (Fase 1)
data/manual/                # fallback manual por CSV
docs/phases/                # README y supuestos de cada fase
tests/
```

## Fases

| Fase | Contenido | Estado |
|---|---|---|
| 0 | Esqueleto | ✅ [docs/phases/phase-0.md](docs/phases/phase-0.md) |
| 1 | Ingesta | Pendiente |
| 2 | Modelo y calibración | Pendiente |
| 3 | Valor y stake | Pendiente |
| 4 | Interfaz | Pendiente |
| 5 | Evaluación | Pendiente |

## Convenciones

- Identificadores y ficheros en inglés; UI, logs y mensajes en español.
- Ningún valor hardcodeado: todo en `config.yaml`. Secretos solo en `.env`.
- Tablas de crudo con `source` y `fetched_at`; derivados solo en vistas (`v_*`).
- `odds_snapshots` es de solo inserción (lo impone la base de datos).
- Validación siempre temporal; nunca aleatoria.
