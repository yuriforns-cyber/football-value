# Changelog

Formato basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/).

## [Sin publicar]

### Añadido
- Página «Radar»: próximos partidos (`fixtures.csv` de football-data, media del mercado como referencia) y cuota mínima que debe pagar tu casa para que haya señal en 1X2, goles y tarjetas. No consulta la casa de apuestas ni escribe en la base.
- `sources.football_data.fixtures_url` en la config.
- Señales en papel: al calcular una ficha (con Dry-run apagado), sus señales de valor se guardan solas en `paper_bets`, aparte de las apuestas reales. Página «Señales en papel», liquidación en `make evaluate` y `make daily`, y sección en el informe con EV previsto, yield real y CLV a 1 unidad por señal.
- Migración `0006_paper`.
- Recalibración de tarjetas y córners con la frecuencia reciente de la liga (ADR 0009). Backtest `20261224T210133Z_50a4ae36`, holdout: recalibrado − modelo −0,0040 [−0,0050, −0,0031] en tarjetas y −0,0022 [−0,0030, −0,0014] en córners. No hay cuotas de estos mercados: no demuestra ventaja frente a la casa. Los córners siguen desactivados para apostar.
- Pruebas automáticas en GitHub (Linux y Windows) con cada cambio.
- Escáner (`make scan`, `scan-loop`, `scan-setup` y página «Escáner»): cuotas de Winamax por OddsPapi contra Pinnacle en la misma pasada, señales en papel y avisos. Nunca apuesta. No hace nada sin tu clave. Comprobado con cuotas reales el 2026-12-25 (ADR 0011).
- Avisos en la app y, si lo activas, en tu Telegram.
- Página «En directo» y `make inplay-backtest` (ADR 0010). Al descanso, 41.158 partidos: 0,8205 frente a 0,8623 de la frecuencia por marcador en 1X2. Informativa: no da señales.
- Página «Tenis» y `make tennis`, con los ficheros que descargues (ADR 0012). Sin medir aún con datos reales.
- Acceso con usuario y contraseña, opcional (página «Acceso»).
- Migración `0007_scan`: tablas `scan_runs`, `scan_evaluations` y `alerts`.
- Página «Validación» y `make validate` (ADR 0013): rentabilidad histórica por método, casa, mercado, liga y temporada, con márgenes por partido, CLV, caída máxima, bankroll simulado, ranking, alertas de calibración y nivel de evidencia. Las señales reales van aparte. Resultado: ninguna combinación demostrada como rentable; apostar solo con el modelo pierde.
- Cuotas históricas de siete casas (`house_odds`), leídas de los ficheros ya descargados.
- Las señales guardan deporte, cuota justa, muestra y estadísticas usadas, y se pueden cerrar como aplazadas (también solas) o canceladas.
- `make scan-loop` descarga resultados cuando hay señales pendientes de partidos ya jugados, y las liquida.
- Migración `0008_validation`.
- Página «Oportunidades»: las cuotas que pasan todos los filtros, o que no hay ninguna, y el análisis de cada partido (forma, casa/fuera, enfrentamientos, descanso y árbitro).
- El escáner valora también otras líneas de goles, goles por equipo, hándicap asiático, ambos marcan, doble oportunidad y empate no válido, y compara córners y tarjetas a título informativo (ADR 0014). Señales solo en papel y sin importe.
- `make validate-markets`: comprueba esos cálculos con partidos pasados. Sin aprobar, un mercado no da señales.
- El escáner cubre las 16 ligas: en cada pasada, las 5 primeras de la lista con partidos cerca, por las mismas 2 peticiones.
- Migración `0009_extra_markets`.
- El escáner reconoce un partido cuando los dos nombres son el nuestro con apellido («Derby» y «Derby County»), con la misma liga y hora. Los apodos siguen yendo a `make review`.

### Cambiado
- `model.version` pasa a 0.2.0. El modelo de conteo y su fichero dorado no cambian.

### Corregido
- El ajuste de calibración fallaba con probabilidades muy malas en vez de suspenderlas.
- «Concluyente» exige ahora, además de 500 apuestas, que el margen no incluya el cero.
- La base impide cambiar cualquier dato de una señal ya detectada; antes solo protegía parte.
- 13 pruebas dependían de `data/models`, que es local, y fallaban en un clon nuevo. Ahora usan una calibración fija en `tests/fixtures/models`.

## [0.6.0] — 2026-12-18 — Fase 5: evaluación (CERRADA)

Fase aceptada por el usuario. Proyecto completo (fases 0-5).

Código de evaluación completo y testado sobre resultados y cierres reales (212 tests). Tu base aún
no tiene decisiones: el informe sobre datos reales dirá «Sin datos» hasta que registres apuestas.

### Añadido
- Liquidación automática con la regla de Winamax en tarjetas. Los rechazos con señal se liquidan de forma hipotética para medir vetos.
- CLV contra el cierre sharp sin margen (Betfair Exchange → Pinnacle → media), contra el cierre medio y contra tu casa.
- Métricas con IC (yield, ROI, acierto, CLV, drawdown), aviso de no concluyente por debajo de 500 apuestas, y comparativa con y sin vetos y por motivo.
- Drift de la temporada frente al histórico; champion/challenger.
- Página «Evaluación» en la app; CLV en el historial.
- Stop por CLV conectado a datos reales.
- `make evaluate`, `challenger`, `book-closing` y `daily` (con reintentos). Runbook.
- Migración `0005_evaluation`.

### Cambiado
- API-Football desactivada en la config (cuenta bloqueada por el proveedor).

### Hallazgos
- Drift 2026-27: tarjetas mucho más bajas en Serie A (z = −5,5), Serie B y Portugal; más goles en varias ligas.
- Champion/challenger confirma en holdout la semivida de 365 días frente a 180.

## [0.5.1] — 2026-12-18 — Pendientes del usuario: tarjetas Winamax y API-Football

### Cambiado
- Tarjetas con la regla de Winamax: roja = 2, doble amarilla = 3 (ADR 0008). Backtest `20261218T133436Z_9b8f6666`: el modelo sigue batiendo a la línea base (−0,0030 [−0,0052, −0,0010]). Fichero dorado regenerado.
- Los 16 `api_football_id` verificados; `allowed_seasons` del plan gratuito (2022-2024); `lineups_days_back: 0`.

### Añadido
- `settle_cards`: liquidación de tarjetas por eventos con la regla de Winamax.
- Trabajos de eventos de tarjetas para las ligas británicas con roja, para medir la corrección por doble amarilla.
- `make ingest ARGS="--retry-permanent"`: reintento explícito de fallos permanentes (p. ej. cuenta reactivada).

### Hallazgos
- API-Football no ofrece cuotas de Winamax.
- El plan gratuito no cubre la temporada actual.
- La cuenta quedó suspendida tras 4 peticiones; la causa no se conoce.

## [0.5.0] — 2026-12-18 — Fase 4: interfaz

Aceptación: flujo manual de punta a punta que escribe en `decisions` y `odds_snapshots`, testado
dentro de la app (Streamlit AppTest) y en la capa de servicio. 194 tests en verde.

### Añadido
- Modelo de producción y precio de partidos futuros, con las variables de más peso.
- Ficha de decisión: candidatas ordenadas por EV encogido, filtros, semáforo de confianza, top 5 variables, EV con y sin encogimiento, stake, bloqueos y exportación a CSV.
- Aceptar con stake real y rechazar con plantilla de motivo, en una transacción (`odds_snapshots`, `model_outputs`, `decisions`).
- Modo dry-run.
- Historial con filtros, CSV, stake real y liquidación manual.
- Página de riesgo con kill switch y estado de la cuenta.
- `make ui`. Migración `0004_ui` (`dataset_hash` en `model_outputs`). Sección `ui` en la config.

### Corregido
- Caché de configuración y de modelos en la app que no se invalidaba.

## [0.4.1] — 2026-12-18 — Cierre de la Fase 3 (CERRADA)

### Corregido
- `quote`: el tope por partido no veía las apuestas abiertas (clave de texto frente a `match_id`).
- El registro diario de stops usaba el día UTC en lugar del día local de los stops.

### Añadido
- Test de invariantes del stake con 10.000 casos aleatorios.
- Test del registro de stops en la franja de medianoche.

Supuestos S26–S34 aceptados de momento por el usuario; se revisarán al final.

## [0.4.0] — 2026-12-18 — Fase 3: valor y stake

Aceptación: tests unitarios de EV y de recorte de stake por topes y bankroll (40 tests de la fase;
184 en total).

### Añadido
- EV con comisión, cuota justa y EV encogido calibrado con datos (1X2 b = 0,56; O/U b = 0,86, por tramo de cuota). Ver ADR 0007.
- Umbral por mercado = max(suelo de config, calibrado).
- Kelly fraccional 0,25 con topes: % por apuesta, exposición diaria, exposición abierta por partido, equipo, liga y mercado, y límite de la cuenta. Redondeo hacia abajo y stake mínimo.
- Bloqueos de riesgo: kill switch, stop diario y semanal, drawdown, enfriamiento por racha, stop por CLV (pendiente de datos de la Fase 5) y cuenta cerrada. Auditoría en `risk_events`, de solo inserción.
- Histórico de cuentas por casa (`bookmaker_accounts`).
- Log JSON con `run_id` y versiones; snapshot de config y registro de cada ejecución.
- Comandos `make calibrate-value`, `quote` (dry-run), `kill`, `unkill`, `account` y `risk-status`.
- Migración `0003_risk`.

### Cambiado
- `config.yaml`: secciones `risk` y `value`; topes de exposición; `betting_enabled`, `min_odds` y `max_odds` por mercado. Los córners quedan como no apostables.

### Corregido
- El P&L de las apuestas pendientes fallaba cuando el resultado llegaba como NaN desde pandas.

## [0.3.0] — 2026-12-18 — Fase 2: modelo y calibración (CERRADA)

Aceptada por el usuario: desviaciones de la especificación (ADR 0006), sustituto de Pinnacle
(ADR 0003) y offset de faltas en tarjetas tal como está.

Aceptación: informe de backtest con log-loss y Brier por mercado comparados con Pinnacle
(pre-cierre y cierre), y w calibrado y justificado. **Veredicto: el modelo no bate a la línea
sharp** (1X2 +0,0203 y O/U +0,0073 de log-loss en holdout); w = 0 en ambos mercados.
Run `20261218T021812Z_045b12ff`, dataset `9fe4f011…`. 140 tests en verde.

### Añadido
- Dataset de modelado con auditoría de columnas por instante (pre-partido, post-partido, cierre) y hash.
- Modelo de goles con Poisson y corrección Dixon-Coles, regularización bayesiana y decaimiento temporal, con gradiente analítico.
- Modelos de tarjetas y córners con binomial negativa penalizada: efectos de equipo y rival, árbitro y sesgo local del árbitro, estado de juego esperado y offset de faltas.
- De-vig por Shin, multiplicativo y potencia, con comparación empírica.
- Backtest walk-forward paralelo y determinista, con barreras anti-fuga.
- Calibración de w por mercado (anidada y final, con IC bootstrap), fiabilidad, segmentos, ablaciones y ajuste de hiperparámetros solo en validación.
- `make backtest`, ADRs, glosario e informe versionado en `docs/phases/phase-2-backtest/`.
- Tests: fuga por mutación, determinismo, fichero dorado, gradiente de la binomial negativa y recuperación de parámetros.

### Cambiado (desviaciones de la especificación, con evidencia en ADR 0006)
- Semivida de 180 a 365 días.
- Descanso desactivado en el modelo de goles.
- Ritmo desactivado en córners.
- `requirements.txt`: se añaden matplotlib 3.11.2 y threadpoolctl 3.8.0.

### Corregido
- Sobresuscripción de hilos BLAS en el backtest paralelo (era 4 veces más lento).
- El fichero dorado estaba vacío y el test pasaba sin comprobar nada.

 — 2026-12-18 — Cierre de la Fase 1 (CERRADA)

### Añadido
- `make backup` y `make restore`: copia verificada de la base y del crudo con restauración de prueba automática. Probado restaurando de verdad la base del proyecto.
- `make health`: aviso fuerte si una fuente o una liga dejan de aportar datos, o si hay crudo con error. Se ejecuta también al final de `make ingest`.
- `docs/roadmap.md` (plan de mejoras por fases) y `docs/recovery.md`.

## [0.2.0] — 2026-12-18 — Fase 1: ingesta

Aceptación verificada con datos reales: `make ingest` carga 16 ligas × 11 temporadas
(57.804 partidos, 1.569.320 cuotas), no duplica al reejecutar y se reanuda tras un
Ctrl+C y tras un SIGKILL a mitad de la descarga. 120 tests en verde.

### Añadido
- Migración `0002_ingest`: `raw_files`, `api_usage`, `match_external_ids`, xG en `match_stats`, tipo de cuota `pre_closing` y `captured_at_exact`, `external_key` en `entity_map` y la vista `v_review_queue`.
- Almacén de crudo inmutable (`data/raw/<fuente>/<fecha>/` + `.meta.json` con URL, timestamp, sha256, código HTTP y tamaño) con escritura atómica.
- Cola reanudable sobre `ingest_jobs`: reintentos con backoff exponencial, fallos permanentes, refresco de la temporada en curso y cortacircuitos por fuente.
- Límite de peticiones por fuente (2,5 s), User-Agent identificable y presupuesto diario de API-Football.
- Resolución de entidades por `entity_map`: coincidencia exacta, emparejamiento por calendario entre fuentes, fuzzy y cola de revisión (`make review`).
- Parsers sin red para football-data (verificado con ficheros reales), Understat y API-Football (sin verificar; mocks marcados) y CSV manuales con el mismo parser y la misma validación.
- Fallback manual automático cuando una fuente cae, registrado en el log.
- Validación de coherencia: se descarta el bloque de estadísticas de las filas corruptas de la fuente (5 de 57.804).
- Informe de cobertura `reports/ingest_coverage.csv`.
- Comandos `make ingest`, `ingest-reparse`, `coverage`, `review` y `api-football-leagues`.

### Cambiado
- `config.yaml`: URL de football-data sin `www`, zona horaria `Europe/London` (verificada), columnas de cuotas por casa, semántica de tarjetas y faltas por liga, parámetros de Understat, API-Football, emparejamiento e ingesta.

### Hallazgos que afectan a fases posteriores
- Pinnacle desaparece de football-data: cierre al 41 % en 2025-26 y 0 % en 2026-27. Betfair Exchange existe desde 2024-25.
- football-data publica xG desde 2026-27 en las 16 ligas.
- Understat devuelve una página de mantenimiento desde el entorno de desarrollo.

## [0.1.0] — 2026-12-18 — Fase 0: esqueleto (CERRADA)

Fase aceptada: `make setup` crea entorno y base vacía sin errores; 62 tests en verde
(Python 3.11.18 y 3.13.18). Supuestos S1–S13 vigentes (ver `docs/phases/phase-0.md`).

### Añadido
- Estructura de carpetas por fases y paquete `footvalue`.
- `config.yaml` con 16 ligas, temporadas 2016-2017 a 2026-2027, Winamax como casa operativa, Pinnacle como sharp, bankroll de 5.000 €, Kelly 0,25, topes, semivida de 180 días, umbrales de EV provisionales, rate limits y reintentos.
- Validación estricta de configuración con pydantic: rechaza claves desconocidas, rangos inválidos y validación no temporal.
- Esquemas pydantic de fila alineados 1:1 con las tablas (test de consistencia).
- Migración `0001_initial`: esquema canónico, `odds_snapshots` de solo inserción mediante triggers, claves naturales y las vistas `v_player_stats_90` y `v_match_xg`.
- Runner de migraciones idempotente y CLI (`check-config`, `init-db`).
- `Makefile` (`setup`, `test`, `init-db`, `check-config`, `clean`), `requirements.txt` con versiones fijadas y `.env.example`.
- 62 tests (configuración, base de datos, esquemas, higiene de secretos).
