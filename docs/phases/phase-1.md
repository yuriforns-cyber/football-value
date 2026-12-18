# Fase 1 — Ingesta

## Qué incluye

| Pieza | Ubicación |
|---|---|
| Migración de ingesta (crudo, consumo de API, IDs externos, cuotas `pre_closing`) | `footvalue/db/migrations/0002_ingest.sql` |
| Almacén de crudo inmutable con `.meta.json` | `footvalue/ingest/raw_store.py` |
| Cola reanudable (`ingest_jobs`) con reintentos | `footvalue/ingest/jobs.py` |
| Límite de peticiones, backoff exponencial, cortacircuitos y presupuesto diario | `footvalue/ingest/http.py`, `footvalue/ingest/fetch.py` |
| Resolución de entidades (`entity_map`) y cola de revisión | `footvalue/ingest/entities.py`, `footvalue/ingest/review.py` |
| Escritura idempotente validada con pydantic | `footvalue/ingest/writer.py` |
| Parsers sin red, uno por fuente, más el CSV manual | `footvalue/ingest/parsers/` |
| Planificación y validación de respuestas | `footvalue/ingest/sources.py` |
| Orquestación con fallback manual | `footvalue/ingest/pipeline.py` |
| Informe de cobertura (validación de nulos) | `footvalue/ingest/coverage.py` → `reports/ingest_coverage.csv` |
| Tests | `tests/test_ingest_*.py`, `tests/test_parser_football_data.py` (120 tests en total) |

## Cómo ejecutarlo

```bash
make ingest
```

Para cargar solo una parte:

```bash
make ingest ARGS="--leagues E0,SP1 --seasons 2025-2026"
```

```bash
make review
```

```bash
make test
```

Otros comandos: `make ingest-reparse`, `make coverage` y `make api-football-leagues`. `make help` los lista todos.

## Aceptación: resultado de la ejecución real (2026-12-18)

| Prueba | Resultado |
|---|---|
| Carga de 16 ligas × 11 temporadas (2016-17 a 2026-27) | **176/176 ficheros, 0 errores. 57.804 partidos, 1.569.320 cuotas, 459 equipos, 146 árbitros, 0 entidades pendientes.** |
| Corte con Ctrl+C (SIGINT) a mitad de la descarga | 18 trabajos hechos, 1 en `running`, 0 ficheros a medias, 0 filas sueltas. La siguiente ejecución lo reanuda. |
| Corte brusco (SIGKILL: se reinició el proceso) a mitad de la descarga | Base íntegra (`integrity_check = ok`). 138 trabajos hechos y 1 en `running`, con 138 crudos registrados = 138 en disco. Reanudado sin incidencias. |
| Reejecución completa | 0 descargas (temporadas cerradas), 0 partidos nuevos, 0 cuotas nuevas. Conteos idénticos. |
| Reparseo de todo el crudo | Conteos idénticos (idempotencia por clave natural). |
| Tamaño en disco | Base SQLite: 400 MB (el 95 % son cuotas). Crudo: 24 MB. |

La temporada en curso (2026-27) se vuelve a descargar cuando han pasado más de 24 h (`refresh_after_hours`). Si el contenido no ha cambiado, no se escribe un fichero nuevo.

## Operación (añadido al cierre de la fase, a petición tuya)

| Comando | Qué hace |
|---|---|
| `make backup` | Copia en caliente de la base y del crudo. Después comprueba la integridad, escribe un manifiesto (sha256 y conteos) y hace una **restauración de prueba** en un fichero temporal comparando los conteos. Conserva las últimas `backup.keep_last` copias. |
| `make restore` | Restaura la última copia (o `FILE=...`). Verifica sha256 e integridad y aparta la base actual sin borrarla. El crudo solo se restaura si falta. |
| `make health` | Error si una fuente activa lleva N días sin contenido nuevo (solo en temporada), si una liga en curso lleva N días sin partidos, o si hay crudo con error. Avisa de trabajos fallidos y entidades pendientes. Sale con código 1 si hay errores. También se ejecuta al final de `make ingest`. |

Prueba real del 2026-12-18: copia de 1.698.568 filas con restauración de prueba correcta; `make restore` sobre la base del proyecto dejó una base idéntica y apartó la anterior. Hoy `make health` falla, como debe: Understat y API-Football nunca han aportado datos.

Levantar el sistema en otra máquina: [docs/recovery.md](../recovery.md).

## Estado real de cada fuente

| Fuente | Estado | Detalle |
|---|---|---|
| football-data | ✅ Operativa | Formato verificado en ficheros reales de todas las épocas. |
| Understat | ❌ **Caída desde este entorno** | Todas las rutas devuelven una página de mantenimiento con HTTP 200. El sistema la detecta, deja de pedir y sigue con `data/manual/understat/`. El parser implementa el formato actual (`getLeagueData`/`getMatchData`, según el cliente mantenido `soccerdata`) y el antiguo, pero **no está verificado contra una respuesta real**. |
| API-Football | ⏸ Sin clave | Sin `API_FOOTBALL_KEY` se omite y se registra en el log. El parser sigue la documentación v3, **sin verificar contra una respuesta real**. Faltan los `api_football_id` en la configuración (`make api-football-leagues` los sugiere). |
| CSV manual | ✅ Operativo | Pasa por el mismo parser y la misma validación que la fuente a la que sustituye. |

## Cobertura real de los datos (reports/ingest_coverage.csv)

| Temporada | Partidos | Cierre Pinnacle | Cierre Betfair Exchange | Córners/tarjetas | xG (football-data) | Hora de inicio |
|---|---|---|---|---|---|---|
| 2016-17 | 5.614 | 100 % | 0 % | **44 %** | 0 % | 0 % |
| 2017-18 a 2023-24 | ~5.500/temp. | 99-100 % | 0 % | 99-100 % | 0 % | desde 2019-20 |
| 2024-25 | 5.485 | 100 % | 100 % | 100 % | 0 % | 100 % |
| 2025-26 | 5.451 | **41 %** | 94 % | 100 % | 0 % | 100 % |
| 2026-27 (en curso) | 2.325 | **0 %** | 100 % | 100 % | **~100 %** | 100 % |

- **Árbitro:** solo Inglaterra (E0, E1) y Escocia (SC0), el 19 % de los partidos. El resto depende de API-Football o del CSV manual.
- **2016-17 sin estadísticas** en B1, D2, F2, G1, I2, N1, P1, SP2 y T1. Para tarjetas y córners, esas ligas tienen una temporada menos.
- **Calidad:** 5 filas de 57.804 (0,01 %) traen estadísticas incoherentes desde la fuente. Una de ellas es una fila corrupta de G1 2026-27 con 14 tiros a puerta frente a 1 tiro, xG = 10 y 6,25 rojas. El parser anula el bloque de estadísticas de esa fila y lo registra; no lo carga como dato válido.

## Decisiones de diseño que conviene que revises

1. **Las cuotas de football-data se guardan como `pre_closing`, no como apertura.** La fuente las captura los viernes y martes por la tarde (notes.txt). Como la fuente no publica el instante de captura, `captured_at` es la hora de inicio y `captured_at_exact = 0`. El CLV histórico de la Fase 5 debe tenerlo en cuenta.
2. **Casas que se cargan:** Pinnacle, Betfair Exchange, Max/Avg de mercado y Max/Avg de Betbrain (sustituyen a Max/Avg hasta 2018-19). Bet365 y el resto no se cargan; se añaden en `sources.football_data.odds_columns`. Winamax no existe en la fuente.
3. **Equipos:**
   - football-data crea equipos solo por coincidencia exacta o por alta nueva. **No se usa fuzzy**, porque con nombres abreviados confunde clubes distintos. En la carga real, el fuzzy habría fusionado "Sevilla B" con "Sevilla" y "Reggiana" con "Reggina". Se registran como aviso de "posible duplicado" y no bloquean la carga.
   - Understat y API-Football se emparejan por calendario: mismo día, mismo lado (local o visitante) y rival ya resuelto. Si no basta, se prueba fuzzy ≥ 92 y, por debajo, el nombre va a la cola de revisión. Estas fuentes nunca crean equipos.
4. **Uno a uno dentro de cada fuente:** dos IDs externos distintos de la misma fuente nunca se fusionan en una entidad interna.
5. **Fallos:** 404 y 4xx son permanentes y no se reintentan solos. 429, 5xx y errores de red se reintentan con backoff (2, 4, 8 y 16 s; 5 intentos). Con 3 trabajos fallidos seguidos, la fuente se da por caída en esa ejecución (cortacircuitos) y se pasa al manual.
6. **API-Football prioriza la temporada en curso:** primero partidos y lesiones de la temporada actual, después alineaciones de los últimos 14 días y por último el histórico. El presupuesto diario se guarda en `api_usage`; al agotarse, los trabajos quedan pendientes para el día siguiente.
7. **La imputación por mediana no se hace en la Fase 1.** Se mide la cobertura (informe de cobertura) y la imputación con flag irá en las vistas de features de la Fase 2. El crudo nunca se imputa.
8. **xG de football-data:** se guarda tal como viene (`home_xg`/`away_xg`, `source = football_data`). La fuente no dice de qué proveedor es; no conviene mezclarlo con el de Understat sin comprobar antes que son compatibles.

## CSV manuales (fallback)

Se colocan en `data/manual/<fuente>/` y se cargan en cada `make ingest`.

| Fichero | Columnas |
|---|---|
| `football_data/<LIGA>_<AAAA-AAAA>.csv` | Mismo formato que football-data (p. ej. `E0_2025-2026.csv`) |
| `understat/matches*.csv` | `league, date, home_team, away_team, home_goals, away_goals, home_xg, away_xg` |
| `understat/shots*.csv` | `league, date, home_team, away_team, side (h/a), player, minute, xg` (+ `result, situation, shot_type, shot_id` opcionales) |
| `api_football/referees*.csv` | `league, date, home_team, away_team, referee` |
| `api_football/injuries*.csv` | `league, team, player, kind (injury/suspension)` (+ `reason, start_date, expected_return`) |
| `api_football/lineups*.csv` | `league, date, home_team, away_team, team, player, is_starter` (+ `position`) |

Fechas en formato `AAAA-MM-DD` y `league` con el código de `config.yaml`. Los nombres de equipo pueden ir como quieras: se resuelven por `entity_map`.

## Supuestos (corrígelos)

| # | Supuesto | Dónde |
|---|---|---|
| S14 | Formato actual de Understat tomado de `soccerdata`; sin verificar contra una respuesta real. | `parsers/understat.py` |
| S15 | Estructura de API-Football v3 según la documentación; sin verificar (no hay clave). | `parsers/api_football.py` |
| S16 | Las palabras clave de sanción en API-Football son "Suspended", "Red Card" y "Yellow Cards". | `sources.api_football.suspension_keywords` |
| S17 | Understat: como mucho 500 páginas de partido por ejecución. El histórico completo (~20.000 páginas a 2,5 s) supone unas 14 h repartidas en varias ejecuciones. | `sources.understat.max_match_pages_per_run` |
| S18 | Emparejamiento por calendario: tolerancia de ±1 día, mínimo de 3 partidos coincidentes y 90 % de acuerdo. | `entity_matching.fixture_*` |
| S19 | Si una fila trae estadísticas incoherentes, se descarta el bloque entero (no solo la celda). Es conservador: con 5 filas afectadas, se pierde poco. | `parsers/football_data.py` |
| S20 | El User-Agent no lleva contacto mientras `FOOTVALUE_UA_CONTACT` esté vacío. Rellénalo si quieres ser contactable por las fuentes. | `.env` |

## Correcciones a la Fase 0

- S9 (límite de API-Football) y S13 (`api_football_id` vacíos) siguen pendientes de tu plan y de tu clave.
- **Zona horaria de football-data verificada:** es la del Reino Unido (`Europe/London`). LaLiga a las 21:00 CET aparece como 20:00.
- **Corrección:** en la Fase 0 dije que el cierre de Pinnacle quizá no estaba en las temporadas antiguas. Era al revés: está completo de 2016-17 a 2024-25 y desaparece a partir de 2025-26.
- **Árbitro:** verificado en Inglaterra y Escocia, no solo en Inglaterra.

## Riesgos para la Fase 2

- **Pinnacle no existe en la temporada en curso.** La línea sharp para decidir hoy tiene que ser otra. Betfair Exchange es la candidata natural: coincide con Pinnacle en 2024-25 y en parte de 2025-26 (7.764 partidos con ambos cierres 1X2), lo que basta para medir si sirve como sustituto. Es una decisión de la Fase 2, con datos.
- **Tarjetas:** el conteo cambia entre ligas (Inglaterra y Escocia no cuentan la primera amarilla de una doble amarilla) y está anotado en `leagues[].yellow_includes_second_yellow`. Sigue pendiente S7: cómo liquida Winamax.
- **Faltas:** en F2, B1 y G1 son "free kicks conceded" (`leagues[].fouls_metric`). No son comparables con las faltas del resto de ligas sin ajuste.
