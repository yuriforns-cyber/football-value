"""Lo que dicen los datos de un partido: forma, local/visitante, enfrentamientos, árbitro y descanso.

Es información para entender el precio, no otra probabilidad: el modelo ya usa los resultados,
los equipos, el árbitro (en tarjetas) y el descanso. Solo entran partidos ANTERIORES a la fecha.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

import pandas as pd

from footvalue.models.counts import card_points
from footvalue.schemas.config import AppConfig

LAST = 10
# Tablas previstas para datos que hoy no llegan de ninguna fuente activa.
OPTIONAL = {"injuries_suspensions": "lesiones y sanciones", "lineups": "alineaciones",
            "player_match_stats": "estadísticas de jugadores", "shots": "tiros con detalle"}

_SQL = """
SELECT m.match_date AS date, c.code AS league, m.home_team_id AS home_id, m.away_team_id AS away_id,
       th.canonical_name AS home, ta.canonical_name AS away, s.home_goals_ft AS hg, s.away_goals_ft AS ag,
       s.home_corners AS hc, s.away_corners AS ac, s.home_yellow AS hy, s.away_yellow AS ay,
       s.home_red AS hr, s.away_red AS ar
FROM matches m JOIN competitions c USING (competition_id)
JOIN teams th ON th.team_id = m.home_team_id JOIN teams ta ON ta.team_id = m.away_team_id
JOIN match_stats s ON s.match_id = m.match_id AND s.source = (
    SELECT s2.source FROM match_stats s2 WHERE s2.match_id = m.match_id
    ORDER BY s2.source <> 'football_data', s2.source LIMIT 1)
WHERE s.home_goals_ft IS NOT NULL AND s.away_goals_ft IS NOT NULL AND m.match_date < :day AND {where}
ORDER BY m.match_date DESC, m.match_id DESC LIMIT :n
"""


@dataclass
class MatchReport:
    form: pd.DataFrame       # una fila por equipo y tramo (todos, en casa, fuera)
    head_to_head: pd.DataFrame
    referee: dict | None     # None = árbitro desconocido o sin partidos
    rest: dict[str, int | None]
    missing: list[str]       # datos que la app no tiene


def _played(conn: sqlite3.Connection, where: str, day: date, n: int, config: AppConfig, **params) -> pd.DataFrame:
    df = pd.read_sql_query(_SQL.format(where=where), conn, params={"day": day.isoformat(), "n": n, **params})
    df["corners"] = df["hc"] + df["ac"]
    df["cards"] = card_points(df["hy"] + df["ay"], df["hr"] + df["ar"], df["league"], config) if len(df) else 0.0
    return df


def _row(df: pd.DataFrame, team: int, name: str, span: str) -> dict:
    at_home = df["home_id"] == team
    scored, against = df["hg"].where(at_home, df["ag"]), df["ag"].where(at_home, df["hg"])
    total = df["hg"] + df["ag"]
    return {"equipo": name, "tramo": span, "partidos": len(df),
            "ganados": int((scored > against).sum()), "empatados": int((scored == against).sum()),
            "perdidos": int((scored < against).sum()), "goles_favor": scored.mean(),
            "goles_contra": against.mean(), "mas_2_5": (total > 2.5).mean() if len(df) else None,
            "marcan_los_dos": ((df["hg"] > 0) & (df["ag"] > 0)).mean() if len(df) else None,
            "corners": df["corners"].mean(), "tarjetas": df["cards"].mean()}


def match_report(conn: sqlite3.Connection, config: AppConfig, home_id: int, away_id: int, day: date,
                 referee_id: int | None = None) -> MatchReport:
    names = dict(conn.execute("SELECT team_id, canonical_name FROM teams WHERE team_id IN (?, ?)",
                              (home_id, away_id)).fetchall())
    rows, rest = [], {}
    for team, own, span in ((home_id, "m.home_team_id", "en casa"), (away_id, "m.away_team_id", "fuera")):
        every = _played(conn, "(m.home_team_id = :t OR m.away_team_id = :t)", day, LAST, config, t=team)
        side = _played(conn, f"{own} = :t", day, LAST, config, t=team)
        rows += [_row(every, team, names[team], "todos"), _row(side, team, names[team], span)]
        rest[names[team]] = (day - date.fromisoformat(every["date"][0])).days if len(every) else None
    h2h = _played(conn, "((m.home_team_id = :a AND m.away_team_id = :b) OR (m.home_team_id = :b AND "
                        "m.away_team_id = :a))", day, LAST, config, a=home_id, b=away_id)
    referee = None
    if referee_id is not None:
        r = _played(conn, "m.match_id IN (SELECT match_id FROM match_referees WHERE referee_id = :r)", day,
                    1000, config, r=referee_id)
        name = conn.execute("SELECT canonical_name FROM referees WHERE referee_id = ?", (referee_id,)).fetchone()
        if len(r) and name:
            referee = {"nombre": name[0], "partidos": len(r), "tarjetas": r["cards"].mean()}
    missing = [text for table, text in OPTIONAL.items()
               if conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is None]
    return MatchReport(pd.DataFrame(rows), h2h, referee, rest, missing)
