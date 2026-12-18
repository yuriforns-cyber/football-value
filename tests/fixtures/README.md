# Fixtures de test: procedencia

| Fichero | Tipo | Procedencia |
|---|---|---|
| `football_data/E0_2023-2024.trim.csv` | **REAL**, recortado | football-data.co.uk/mmz4281/2324/E0.csv, descargado el 2026-12-18. Cabecera completa y los 30 primeros partidos. |
| `football_data/E0_2016-2017.trim.csv` | **REAL**, recortado | …/1617/E0.csv. 10 partidos; formato antiguo con árbitro y estadísticas. |
| `football_data/SP2_2016-2017.trim.csv` | **REAL**, recortado | …/1617/SP2.csv. Formato antiguo: fecha dd/mm/yy, sin hora, sin estadísticas, agregados Betbrain. |
| `football_data/SP1_2026-2027.trim.csv` | **REAL**, recortado | …/2627/SP1.csv. Temporada en curso: con xG (HxG/AxG), sin Pinnacle, con Betfair Exchange. |
| `football_data/G1_2025-2026.trim.csv` | **REAL**, recortado | …/2526/G1.csv. 5 partidos con Pinnacle y 5 sin él (Pinnacle desaparece a mitad de temporada). Faltas = "free kicks conceded". |
| `football_data/G1_2026-2027_corrupt_row.trim.csv` | **REAL**, recortado | …/2627/G1.csv, líneas 97-98. La segunda fila viene corrupta en la fuente (HST=14 > HS=1, HxG=10, HR=6.25). |
| `understat/maintenance_REAL.html` | **REAL**, recortado | Respuesta HTTP 200 de understat.com el 2026-12-18 (página de mantenimiento). Se ha quitado el SVG. |
| `understat/league_E0_2023_MOCK.json` | **MOCK** | Estructura de `/getLeagueData` según `soccerdata`. Partidos y fechas copiados del fixture real E0; nombres en estilo Understat; xG e ids inventados. |
| `understat/match_22009_MOCK.json` | **MOCK** | Estructura de `/getMatchData`. Jugadores y disparos inventados. |
| `api_football/*_MOCK.json` | **MOCK** | Estructura según la documentación de API-Football v3. Sin clave no hay respuesta real. Ids, árbitros y jugadores inventados. |

Los MOCK llevan la clave `_mock` dentro del propio JSON. Ningún dato MOCK debe
usarse fuera de los tests. Cuando haya respuestas reales de Understat o
API-Football, sustitúyelos por recortes reales.
