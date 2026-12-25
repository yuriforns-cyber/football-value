# Runbook de incidencias

## Tarea diaria

```bash
make daily
```

Hace: ingesta de football-data → liquidación automática e informe → salud → copia de seguridad. Cada paso se reintenta (`ops.daily_retries`) y un fallo no detiene los demás. Para programarla en tu ordenador (cron, a las 9:10 todos los días):

```bash
crontab -e
```

y añade (ajusta la ruta):

```
10 9 * * * cd /ruta/a/football-value && make daily >> logs/daily.log 2>&1
```

## Síntomas y qué hacer

| Síntoma (log o `make health`) | Causa probable | Qué hacer |
|---|---|---|
| `football_data: N días sin contenido nuevo` | La fuente no actualiza, o hay un parón de selecciones | Si es temporada y no hay parón: abre la URL del CSV en el navegador. Si no funciona, copia el CSV a `data/manual/football_data/<LIGA>_<AAAA-AAAA>.csv` (mismo formato). |
| `la respuesta no es un CSV de football-data` | La web devuelve una página de error | Espera y reintenta (`make ingest`); usa el CSV manual si persiste. |
| `Error al parsear ... faltan columnas obligatorias` | **Cambio de formato de la fuente** | 1) Compara la cabecera nueva con `tests/fixtures/football_data/`. 2) Si solo cambió el nombre de una columna, añade el alias en `STAT_COLUMNS` (`parsers/football_data.py`). 3) Añade un fixture real recortado con el formato nuevo y su test. 4) `make ingest-reparse ARGS="--source football_data"`. |
| `X/Y filas inválidas (> 5 %); se rechaza el fichero` | Fichero corrupto o cambio de formato | Igual que el anterior. El fichero rechazado no entra en la base (transacción revertida). |
| `bloque de estadísticas descartado` | Fila corrupta en la fuente (ya pasó 5 veces) | Nada: es esperado. Si se dispara en un fichero, revisa el formato. |
| Cuotas de una casa desaparecen (como Pinnacle en 2025-26) | La fuente deja de publicarla | Revisa `make coverage`. Para el CLV, la prioridad `evaluation.sharp_close_priority` cae a la siguiente casa. |
| `Understat devuelve su página de mantenimiento` | Fuente caída o bloqueo | Fallback manual: `data/manual/understat/matches*.csv`. |
| `clave de API-Football rechazada` / `account is suspended` | Cuenta bloqueada | `sources.api_football.enabled: false`. Al reactivar: `make ingest ARGS="--sources api_football --retry-permanent"`. |
| Entidades en la cola de revisión | Nombre nuevo que no se pudo emparejar | `make review`, y después `ARGS="confirm <id> <id_interno>"` o `"new <id>"`. |
| `Recalibración ignorada: es del modelo…` | `model.version` cambió después del último backtest | `make backtest`. Mientras tanto se usa el precio del modelo sin corregir. |
| Drift en el informe de evaluación | La temporada se aleja del histórico | No es un error. Precaución en ese mercado y liga; revisa si es real o cambio de fuente; reentrena (`make backtest`). |
| Decisión que nunca se liquida | Fecha del partido distinta de la de la fuente (duplicado) | Liquida a mano en Historial y anota la fecha correcta para la próxima vez. |
| Aviso «El escáner no ha podido terminar» con `HTTP 401` o `403` | Clave mal copiada o casa fuera de tu plan | `make scan-setup`. |
| `agotadas las … peticiones del mes` | Cuota mensual gastada | Espera al día 1 o alarga `scanner.interval_minutes`. |
| `nombres dudosos, no se valora` | El proveedor llama a un equipo de otra forma | `make review`: confirma el equipo y la próxima pasada ya lo valora. |
| `el torneo … es «…», y se esperaba «…»` | El número de la liga no es el correcto | `make scan-setup` enseña los del país; corrígelo en `sources.oddspapi.tournaments`. |
| Todo sale como «solo orientativo: falta medir el cálculo» | Falta `data/models/extra_markets.json` | `make validate-markets` (menos de un minuto). |
| `Ligas fuera de esta pasada` | Juegan más de 5 ligas en 48 h | Normal. Cambia el orden en `scanner.leagues`, o pon `max_groups_per_scan: 2` (gasta el doble). |
| `formato inesperado` en el escáner | El proveedor no responde como dice su documentación | No se valora nada. La respuesta de cuotas queda en `data/providers/oddspapi/raw`. |
| `No se puede validar: no hay ningún backtest completo` | Falta el backtest de todas las ligas | `make backtest` y después `make validate`. |
| Señales «sin resultado» en Validación | Partido aplazado o cancelado, o la fuente va con retraso | `make daily`. Si sigue igual, márcala en «Señales en papel». |
| Has olvidado la contraseña de la app | — | Borra `data/access.json` y crea otra. No se pierde ningún dato. |
| Stop o kill switch activo | Regla de riesgo | `make risk-status`. El kill switch solo se quita con `make unkill REASON="..."`. |

## Copias

`make backup` antes de cualquier cambio importante; `make restore` para volver atrás (la base actual se aparta, no se borra). Para levantar el sistema en otra máquina: `docs/recovery.md`.
