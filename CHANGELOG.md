# Changelog

Formato basado en [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/).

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
