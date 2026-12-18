# Fase 4 — Interfaz

## Qué incluye

| Pieza | Ubicación |
|---|---|
| Modelo de producción: ajuste con todos los datos hasta hoy y precio de partidos futuros, con las variables de más peso | `footvalue/models/production.py` |
| Lógica de la ficha (sin Streamlit, testada): candidatas, semáforo, registro, historial, CSV | `footvalue/ui/service.py` |
| Aplicación Streamlit: Ficha de partido · Historial · Riesgo | `footvalue/ui/app.py` |
| Migración `0004_ui`: hash del dataset en cada salida del modelo | `footvalue/db/migrations/` |
| Tests | `tests/test_ui.py` (8 tests, incluido el flujo completo dentro de la app; 194 en total) |

## Cómo ejecutarlo

```bash
make ui
```

Abre http://localhost:8501.

```bash
make test
```

## Flujo

1. **Ficha de partido.**
   - Eliges liga, casa, local, visitante, fecha, hora y árbitro (opcional; solo afecta a tarjetas).
   - En cada mercado tecleas **tus cuotas** y las **de referencia** (ADR 0003: media del mercado sin Pinnacle). Las de referencia, de todas las selecciones o de ninguna.
   - «Calcular ficha» muestra las candidatas **ordenadas por EV encogido**. Puedes filtrar por mercado, por «solo con señal» y por rango de cuota, y exportar la ficha a CSV.
2. Cada candidata muestra:
   - cuota justa, cuota de la casa, EV sin y con encogimiento, umbral y stake sugerido;
   - **semáforo** según muestra y discrepancia con la referencia, con sus motivos;
   - **las 5 variables de más peso**;
   - los bloqueos y filtros de riesgo que apliquen.
3. **Aceptar**, con el stake real (por defecto, el sugerido), o **Rechazar** con una plantilla de motivo y un detalle opcional. En una sola transacción se escriben:
   - `odds_snapshots`: tu cuota y las de referencia;
   - `model_outputs`: probabilidades, w, top variables, versiones y hash del dataset;
   - `decisions`.
4. **Dry-run** (interruptor arriba): recorre exactamente el mismo flujo y lo deshace al final. No escribe nada.
5. **Historial:** filtros por liga, mercado y acción; exportación a CSV; registro del stake real y liquidación manual. La liquidación automática y el CLV llegan en la Fase 5.
6. **Riesgo:** bankroll, P&L, bloqueos activos, kill switch y estado de la cuenta.

![Ficha real (Arsenal–Aston Villa, cuotas de ejemplo)](phase-4-ficha.png)

## Criterio de aceptación

«Flujo manual de punta a punta que escribe en `decisiones` y `odds_snapshots`»:
- `test_streamlit_manual_flow_end_to_end` lo recorre **dentro de la app**: teclea cuotas, pulsa «Calcular ficha», «Aceptar» y «Rechazar», y comprueba las filas escritas en la base.
- `test_end_to_end_accept_and_reject_write_decisions_and_odds` verifica cada columna escrita: el partido se crea una sola vez, la cuota de referencia no se duplica, y el stake real y la liquidación mueven el bankroll.

## Decisiones (corrígelas)

| # | Decisión |
|---|---|
| S35 | **El semáforo informa, no bloquea.** Un rojo con señal APOSTAR significa «el precio es correcto según el mercado, pero el modelo discrepa mucho: revisa bajas y alineaciones». La decisión es tuya. Alternativa: bloquear la señal con semáforo rojo (un parámetro de config). |
| S36 | **Sin cuotas de referencia** en 1X2 u O/U, p_final = p_modelo y el semáforo sale rojo, porque el modelo es peor que el mercado (Fase 2). Se muestra, pero conviene no apostar así. |
| S37 | Los partidos futuros se crean desde la interfaz con la clave (liga, fecha, local, visitante). Si la fecha que pones no coincide con la que publique football-data, quedarán dos partidos distintos. |
| S38 | Las variables de más peso se expresan como contribución al log de los goles, tarjetas o córners esperados. Con w = 0 explican la opinión del modelo, no el precio final (lo indica la ficha). |
| S39 | Aceptar una apuesta **sin** señal del sistema está permitido (lo decides tú), pero queda registrado en el log como aviso. |
| S40 | Si aceptas el mismo mercado del mismo partido dos veces en el mismo segundo, se reutiliza la misma cuota guardada. |

## Corregido durante la fase

- La app guardaba la configuración en caché para siempre: editar `config.yaml` no tenía efecto hasta reiniciar. Ahora la caché se renueva cuando cambia el fichero.
- Tras un `make ingest` con datos nuevos, la app seguía usando el modelo anterior hasta el día siguiente. Ahora se reajusta.

## Fuera de alcance (no adelantado)

CLV por apuesta, liquidación automática, informes de ROI y yield, comparativa con y sin vetos, y dashboard: Fase 5.

## Integración de lo pendiente del usuario (2026-12-18)

- **Tarjetas: regla de Winamax aplicada** (ADR 0008). El modelo sigue batiendo a la línea base en holdout.
- **API-Football:**
  - Clave guardada solo en `.env`.
  - 16 `api_football_id` verificados contra `/leagues`. LaLiga Hypermotion = 141; el emparejamiento automático por nombre se equivocaba.
  - **No ofrece cuotas de Winamax**: 33 casas, ninguna es Winamax. Sí incluye Pinnacle (no comprobado con un partido real).
  - **El plan gratuito solo da las temporadas 2022-2024.** La actual devuelve error, así que no sirve para árbitros, alineaciones ni bajas de la jornada en curso. Las temporadas permitidas están en `allowed_seasons` para no gastar peticiones en errores.
  - **Cuenta suspendida** tras 4 peticiones: "Your account is suspended". El sistema se detuvo a la primera petición fallida. Revisa el panel. Cuando esté activa: `make ingest ARGS="--sources api_football --leagues E0,SC0 --seasons 2024-2025 --retry-permanent"` mide la corrección británica de tarjetas (~85 partidos con roja).
- Alineaciones históricas desactivadas (`lineups_days_back: 0`) para no agotar el cupo de 100 peticiones diarias.
