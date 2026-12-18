"""Dataset de modelado y auditoría de columnas por instante de conocimiento.

Cada columna se clasifica según CUÁNDO se conoce respecto al pitido inicial:
  PRE_MATCH  se conoce antes del partido: puede usarse para predecirlo.
  POST_MATCH solo se conoce al acabar: SOLO puede usarse de partidos anteriores.
  CLOSING    cuota de cierre: se conoce en el pitido inicial, después de que
             decidas. Solo sirve como benchmark y para CLV; nunca como input.
`pre_match_view` es lo único que ve el código de predicción del partido objetivo.
"""

from __future__ import annotations

import hashlib
import sqlite3
from enum import StrEnum

import numpy as np
import pandas as pd


class Timing(StrEnum):
    PRE_MATCH = "pre_match"
    POST_MATCH = "post_match"
    CLOSING = "closing"


ID_COLUMNS = {
    "match_id": Timing.PRE_MATCH, "league": Timing.PRE_MATCH, "season": Timing.PRE_MATCH,
    "match_date": Timing.PRE_MATCH, "home_id": Timing.PRE_MATCH, "away_id": Timing.PRE_MATCH,
    "referee_id": Timing.PRE_MATCH,  # se designa antes del partido
    # Derivadas pre-partido: días desde el partido anterior del equipo (cualquier
    # liga cargada). Solo usan fechas de partidos ya jugados.
    "rest_home": Timing.PRE_MATCH, "rest_away": Timing.PRE_MATCH,
}
STAT_COLUMNS = {
    "hg": "home_goals_ft", "ag": "away_goals_ft", "hs": "home_shots", "as_": "away_shots",
    "hst": "home_shots_on_target", "ast": "away_shots_on_target", "hc": "home_corners",
    "ac": "away_corners", "hf": "home_fouls", "af": "away_fouls", "hy": "home_yellow",
    "ay": "away_yellow", "hr": "home_red", "ar": "away_red", "hxg": "home_xg", "axg": "away_xg",
}
# Casas -> prefijo de columna. Mercados -> selecciones.
ODDS_BOOKS = {"pinnacle": "ps", "betfair_exchange": "bfe", "market_avg": "avg",
              "betbrain_avg": "bbavg"}
ODDS_MARKETS = {"match_odds_1x2": ("home", "draw", "away"), "total_goals": ("over", "under")}
ODDS_KINDS = {"pre_closing": "pre", "closing": "close"}


def odds_col(book: str, kind: str, selection: str) -> str:
    return f"{ODDS_BOOKS[book]}_{ODDS_KINDS[kind]}_{selection}"


def column_registry() -> dict[str, Timing]:
    reg = dict(ID_COLUMNS)
    reg.update({c: Timing.POST_MATCH for c in STAT_COLUMNS})
    for book in ODDS_BOOKS:
        for kind in ODDS_KINDS:
            for sels in ODDS_MARKETS.values():
                for sel in sels:
                    reg[odds_col(book, kind, sel)] = (Timing.PRE_MATCH if kind == "pre_closing"
                                                      else Timing.CLOSING)
    return reg


def pre_match_view(df: pd.DataFrame) -> pd.DataFrame:
    """Solo columnas conocidas antes del partido (lo que ve la predicción)."""
    reg = column_registry()
    return df[[c for c in df.columns if reg.get(c) == Timing.PRE_MATCH]].copy()


def load_dataset(conn: sqlite3.Connection, leagues: list[str] | None = None) -> pd.DataFrame:
    """Un partido por fila, ordenado por fecha. Estadísticas de football-data con
    respaldo del CSV manual; árbitro de cualquier fuente (preferencia football-data)."""
    where = ""
    params: list = []
    if leagues:
        where = f"WHERE c.code IN ({','.join('?' * len(leagues))})"
        params = list(leagues)
    stat_sel = ", ".join(f"s.{src} AS {dst}" for dst, src in STAT_COLUMNS.items())
    sql = f"""
        SELECT m.match_id, c.code AS league, m.season, m.match_date, m.home_team_id AS home_id,
               m.away_team_id AS away_id, {stat_sel},
               (SELECT r.referee_id FROM match_referees r WHERE r.match_id = m.match_id
                ORDER BY r.source <> 'football_data', r.source LIMIT 1) AS referee_id
        FROM matches m JOIN competitions c USING (competition_id)
        LEFT JOIN match_stats s ON s.match_id = m.match_id AND s.source = (
            SELECT s2.source FROM match_stats s2 WHERE s2.match_id = m.match_id
            ORDER BY s2.source <> 'football_data', s2.source <> 'manual', s2.source LIMIT 1)
        {where}
    """
    df = pd.read_sql_query(sql, conn, params=params)
    odds = pd.read_sql_query(
        f"""SELECT o.match_id, o.bookmaker, o.snapshot_kind, o.selection, o.odds
            FROM odds_snapshots o
            WHERE o.bookmaker IN ({','.join('?' * len(ODDS_BOOKS))})
              AND o.snapshot_kind IN ('pre_closing', 'closing')
              AND (o.market = 'match_odds_1x2' OR (o.market = 'total_goals' AND o.line = 2.5))""",
        conn, params=list(ODDS_BOOKS))
    if not odds.empty:
        odds["col"] = [odds_col(b, k, s) for b, k, s in
                       zip(odds.bookmaker, odds.snapshot_kind, odds.selection)]
        wide = odds.pivot_table(index="match_id", columns="col", values="odds", aggfunc="last")
        df = df.merge(wide, left_on="match_id", right_index=True, how="left")
    for col in column_registry():
        if col not in df.columns:
            df[col] = np.nan
    df["match_date"] = pd.to_datetime(df["match_date"])
    rest = rest_days(conn)
    df["rest_home"] = [rest.get((m, t), np.nan) for m, t in zip(df["match_id"], df["home_id"])]
    df["rest_away"] = [rest.get((m, t), np.nan) for m, t in zip(df["match_id"], df["away_id"])]
    df = df.sort_values(["match_date", "match_id"], kind="mergesort").reset_index(drop=True)
    return df[list(column_registry())]


def rest_days(conn: sqlite3.Connection) -> dict[tuple[int, int], float]:
    """(match_id, team_id) -> días desde el partido anterior de ese equipo.
    Limitación: solo hay partidos de liga (sin copas ni competiciones europeas)."""
    m = pd.read_sql_query("SELECT match_id, match_date, home_team_id, away_team_id FROM matches",
                          conn)
    long = pd.concat([m.rename(columns={"home_team_id": "team"})[["match_id", "match_date", "team"]],
                      m.rename(columns={"away_team_id": "team"})[["match_id", "match_date", "team"]]])
    long["match_date"] = pd.to_datetime(long["match_date"])
    long = long.sort_values(["team", "match_date", "match_id"], kind="mergesort")
    prev = long.groupby("team")["match_date"].shift(1)
    long["rest"] = (long["match_date"] - prev).dt.days
    return {(int(a), int(b)): float(r) for a, b, r in zip(long["match_id"], long["team"], long["rest"])}


def dataset_hash(df: pd.DataFrame) -> str:
    """Huella del dataset (contenido y orden canónico) para versionar modelos."""
    canon = df.sort_values("match_id", kind="mergesort")[sorted(df.columns)]
    payload = canon.to_csv(index=False, float_format="%.6g", date_format="%Y-%m-%d")
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
