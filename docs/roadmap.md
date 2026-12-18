# Roadmap

Plan de mejoras propuesto por el usuario (2026-12-18), asignado a fases. Estado: ✅ hecho · 🔜 en la fase indicada · 🔁 cambiado respecto a la propuesta (el motivo está en la tabla).

## Integridad y anti-fuga (Fase 2, crítico)

| Punto | Fase | Estado / nota |
|---|---|---|
| Test explícito de fuga temporal: ninguna variable usa información posterior al inicio del partido | 2 | ✅ Test de mutación: se alteran todos los datos del partido y posteriores, y las features y predicciones no deben cambiar. |
| Auditoría de columnas: marcar los campos post-partido y verificar que el modelo no los toca | 2 | ✅ Registro de columnas por instante (pre-partido / post-partido / solo benchmark). |
| Versionado del dataset: hash del conjunto de entrenamiento junto a cada modelo | 2 | ✅ |
| Seeds fijas y determinismo en todo lo que entrene | 2 | ✅ Verificado: idéntico con 1 y con 4 procesos. |
| Fugas detectadas en lo ya construido | 2 | ✅ (1) La mediana de imputación por competición y temporada usa partidos futuros: tiene que calcularse solo con datos anteriores. (2) El cierre de Pinnacle no puede usarse como `p_sharp` en la mezcla del backtest (en vivo decides antes del cierre): la mezcla usa `pre_closing` y el cierre queda para CLV y benchmark. Nota: la imputación por mediana no ha hecho falta en la Fase 2; los modelos ignoran los nulos. Si se imputa más adelante, será con datos anteriores. |

## Registro y trazabilidad (Fases 3-5)

| Punto | Fase | Estado / nota |
|---|---|---|
| Log estructurado en JSON con `run_id` y versiones de modelo y config en cada línea | 3 | ✅ `logs/footvalue.jsonl` |
| Tabla de auditoría de cambios de config | 3 | ✅🔁 Snapshot de la config por ejecución, indexado por `config_version`, más el historial de git. Una tabla propia duplicaría a git para un único usuario. |
| Snapshots de config por ejecución | 3 | ✅ Tablas `config_snapshots` y `runs`. |
| Registro de la casa usada y de si la cuenta tiene límite | 3-4 | ✅ `bookmaker_accounts` (histórico); el límite recorta el stake. Como histórico con fechas: el límite cambia el stake real y sesga los datos. |

## Gestión de riesgo (Fase 3)

| Punto | Fase | Estado / nota |
|---|---|---|
| Stop-loss diario y semanal con bloqueo automático | 3 | ✅ Se añade un stop por drawdown y un stop por "modelo roto": CLV medio negativo en las últimas N apuestas. |
| Límite de exposición por liga, mercado y equipo (apuestas correlacionadas) | 3 | ✅ Incluye el límite por partido. |
| Cuota mínima y máxima por mercado; stake mínimo por liquidez | 3 | ✅ |
| Enfriamiento tras X apuestas perdedoras seguidas | 3 | ✅🔁 Se registra aparte para medir su coste: con EV+ las rachas largas son normales y no indican fallo del modelo. |
| Kill switch manual de un comando | 3 | ✅ `make kill` / `make unkill` |

## Operación (Fases 1 y 5)

| Punto | Fase | Estado / nota |
|---|---|---|
| `make backup` / `make restore` con prueba de restauración real | 1 | ✅ |
| Migraciones de esquema versionadas | 0-1 | ✅ `footvalue/db/migrations/` |
| Modo `dry-run` de todo el flujo sin escribir en base | 3-4 | ✅ `make quote` (Fase 3) e interruptor en la ficha (Fase 4). |
| Health check: aviso fuerte si una fuente lleva N días sin datos nuevos | 1 | ✅ `make health` (también al final de `make ingest`) |
| Scheduler con reintentos y cola de errores revisable | 5 | ✅ `make daily` (con reintentos; programable con cron, ver runbook) + `ingest_jobs`/`make review`. |
| Runbook: qué hacer si una fuente cambia de formato | 5 | ✅ `docs/runbook.md` |

## Calidad del modelo (Fases 2 y 5)

| Punto | Fase | Estado / nota |
|---|---|---|
| Calibración por segmentos (liga, rango de cuota, local/visitante) | 2 | ✅ |
| Test de regresión del modelo con ficheros dorados | 2 | ✅ |
| Intervalos de credibilidad en las probabilidades | 3 | 🔁 Sustituido por un encogimiento empírico del EV (ADR 0007): con w = 0, la incertidumbre relevante es la de la línea sharp, y se mide con datos. |
| Champion/challenger | 5 | ✅ `make challenger CONFIG=...` (primer uso: semivida 180 frente a 365 → se mantiene 365). |
| Detección de drift | 5 | ✅ En el informe de evaluación (11 avisos en 2026-27: tarjetas en Italia y Portugal, goles). |

## Producto (Fase 4)

✅ Ordenar candidatos por EV y filtrar por mercado, señal y cuota · ✅ plantillas de motivo de rechazo · ✅ historial navegable con CLV por apuesta (Fase 5) · ✅ exportación a CSV de la ficha y del historial.

## Documentación

| Punto | Estado / nota |
|---|---|
| ADRs (decisión, alternativa descartada y motivo) | ✅ `docs/adr/` (desde la Fase 2). Las decisiones de las Fases 0-1 ya constan en `docs/phases/`. |
| Glosario de mercados y campos | ✅ `docs/glossary.md` |
| README de recuperación (levantar el sistema desde cero) | ✅ `docs/recovery.md` |

## Datos extra (por utilidad/coste)

Cada uno entra solo si mejora el log-loss fuera de muestra (regla anti-overfitting).

| Dato | Utilidad | Coste | Fase |
|---|---|---|---|
| Descanso y densidad de calendario | ~~Alta~~ **Medida: empeora** | Nulo | ❌ Probado en la Fase 2: empeora el log-loss (solo hay partidos de liga). Revisar si se añaden copas. |
| Importancia del partido / clasificación | Media | Nulo (se calcula con los resultados) | Candidato tras la Fase 2 |
| Minutos de titulares ausentes | Alta | Alto (cuota de API-Football) | Tras tener clave |
| Valor de plantilla | Media | Alto (Transfermarkt: scraping frágil y condiciones de uso restrictivas) | Baja prioridad |
| Clima y césped | Baja | Medio | La última |
