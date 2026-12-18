# Fase 0 — Esqueleto

## Qué incluye

| Pieza | Ubicación |
|---|---|
| Configuración única | `config.yaml`, validada por `footvalue/schemas/config.py` |
| Esquemas pydantic de fila (1:1 con tablas) | `footvalue/schemas/canonical.py` |
| Vocabularios cerrados (mercados, selecciones, fuentes…) | `footvalue/schemas/enums.py` |
| Esquema SQL inicial + vistas | `footvalue/db/migrations/0001_initial.sql` |
| Runner de migraciones idempotente | `footvalue/db/migrate.py` |
| Carga de config y secretos, `config_version` | `footvalue/settings.py` |
| CLI (`check-config`, `init-db`) | `footvalue/cli.py` |
| Paquetes vacíos de fases posteriores | `ingest/`, `models/`, `calibration/`, `valuation/`, `evaluation/`, `ui/` |
| Tests | `tests/` (62 tests) |

No hay lógica de negocio: ni ingesta, ni modelo, ni EV, ni stake.

## Cómo ejecutarlo

```bash
make setup
```

Si tu `python3` es anterior a 3.11:

```bash
make setup PYTHON=python3.11
```

```bash
make test
```

**Criterio de aceptación:** `make setup` crea `.venv`, instala dependencias fijadas, crea `.env` desde `.env.example`, valida `config.yaml` y crea `data/footvalue.sqlite` vacía. Reejecutarlo no rompe nada ni reaplica migraciones. Verificado con Python 3.11.18.

## Decisiones de diseño que conviene que revises

1. **`estadísticas_jugador_90` es una vista (`v_player_stats_90`), no una tabla.** Normalizar por 90 minutos es un derivado, y la especificación prohíbe derivados en tablas de crudo. El crudo es `player_match_stats` (por partido, con minutos).
2. **Tablas añadidas al esquema mínimo**, todas necesarias para no romper otras reglas:
   - `competitions`: los partidos necesitan liga con ID interno.
   - `match_referees`: el árbitro puede venir de una fuente distinta a la del partido. Así cada fila conserva su `source`.
   - `shots`: Understat da xG **por disparo**. Agregarlo en el parser sería calcular dentro del crudo. El xG de partido es la vista `v_match_xg`.
   - `lineups`: alineaciones de API-Football. No estaban en la lista mínima, pero sí entre las fuentes.
   - `schema_migrations`: control de versiones del esquema.
3. **`results` = liquidación de apuestas** (win/loss/void/half), no resultados de partidos, que ya están en `match_stats`. El P&L, el ROI y el CLV no se guardan: serán vistas en la Fase 5.
4. **FTR no se almacena:** se deriva de FTHG/FTAG. El CSV original sigue intacto en `data/raw`.
5. **`odds_snapshots` es de solo inserción a nivel de base de datos.** Dos triggers abortan cualquier `UPDATE` o `DELETE`. Una clave natural única evita duplicados, también cuando la línea es NULL en 1X2.
6. **`decisions` apunta a `snapshot_id`**: cada decisión queda ligada a la cuota exacta que viste.
7. **`match_stats` tiene una fila por (partido, fuente).** Si dos fuentes discrepan, se conservan ambas; la vista de consolidación se define en la Fase 1.
8. **SQLite con migraciones SQL versionadas.** Portabilidad a Postgres: `INTEGER PRIMARY KEY` pasa a `GENERATED ... AS IDENTITY` y los triggers a funciones plpgsql. Los índices por expresión (`COALESCE`) y parciales funcionan igual.

## Supuestos asumidos (corrígelos)

| # | Supuesto | Dónde |
|---|---|---|
| S1 | "Otras europeas" = Eredivisie (N1), Primeira Liga (P1), Jupiler Pro League (B1), Süper Lig (T1), Super League griega (G1) y Premiership escocesa (SC0). | `leagues` |
| S2 | Temporadas 2016-2017 a 2026-2027: 10 completas más la actual. | `seasons` |
| S3 | Exposición diaria máxima: 10 % del bankroll (500 €). | `staking.max_daily_exposure_pct` |
| S4 | Stake redondeado a 0,50 € y mínimo de 1 €. Falta verificar el mínimo real de Winamax. | `staking` |
| S5 | Umbrales de EV provisionales: 3 % en 1X2 y goles, 5 % en tarjetas y córners. Se calibran en la Fase 3. | `markets[].ev_threshold` |
| S6 | Líneas de tarjetas 3.5/4.5/5.5 y de córners 8.5/9.5/10.5. Solo líneas x.5 en el MVP (sin asiáticas ni push). | `markets[].lines` |
| S7 | **Conteo de tarjetas: amarilla = 1, roja = 1.** Hay que verificarlo en el reglamento de Winamax: cambia el mercado por completo. | `cards_counting` |
| S8 | De-vig: Shin en 1X2; multiplicativo en el resto como punto de partida (la Fase 2 compara métodos). | `markets[].devig_method` |
| S9 | Límite de API-Football: 100 peticiones/día (plan gratuito, según mi conocimiento). Ajústalo a tu plan. | `sources.api_football.daily_request_limit` |
| S10 | Fuzzy matching: ≥ 92 se asigna automáticamente; 75–92 va a revisión manual; < 75 se trata como entidad nueva. | `entity_matching` |
| S11 | Semáforo: verde con ≥ 30 partidos del equipo y desviación frente al sharp ≤ 3 pp; ámbar con ≥ 15 y ≤ 6 pp. | `confidence` |
| S12 | `xg_min_matches: 10` es provisional (Fase 2). | `model` |
| S13 | `api_football_id` en `null`: se resolverá en la Fase 1 con el endpoint de ligas, no de memoria. | `leagues` |

## Riesgos detectados para fases posteriores

- **Winamax no tiene histórico en football-data.** El backtest de valor se hará contra Pinnacle y Max/Avg. El rendimiento real con Winamax solo se medirá con tus apuestas registradas, y no habrá conclusiones hasta acumular unas 500 por mercado.
- **Tarjetas y córners no tienen cuotas en football-data.** No hay línea sharp histórica para estos mercados. En la Fase 2, `w` no podrá calibrarse contra el sharp con el histórico. Opciones: usar `w = 1` con el benchmark contra el mercado registrado en vivo, o empezar a capturar esas líneas ya. Lo decidimos en la Fase 2, con datos.
- **Cuotas de cierre de Pinnacle (PSC*)**: según mi conocimiento no están en todas las temporadas antiguas. Se verificará columna a columna en la Fase 1. Esto afecta al CLV histórico.
- **Árbitro en football-data**: según mi conocimiento solo viene en ligas inglesas. Para el resto, depende de API-Football y de su cuota diaria.
- **Understat** es scraping de un HTML no documentado. El fallback manual por CSV es obligatorio desde el primer día de la Fase 1.
