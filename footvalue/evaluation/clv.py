"""CLV (closing line value) por decisión.

  clv_sharp  = cuota tomada × p_cierre_sharp − 1
               p_cierre_sharp = cierre sin margen (de-vig del mercado) de la primera
               casa disponible en sharp_close_priority (ADR 0003: Betfair Exchange;
               después Pinnacle; después la media del mercado).
               Es el EV de tu apuesta medido contra la mejor estimación al cierre.
  clv_close  = cuota tomada / cuota media de cierre del mercado − 1   ("contra cierre")
  clv_book   = cuota tomada / cuota de cierre de TU casa − 1 (si la registras a mano)
Tarjetas y córners: la fuente no publica cuotas de cierre -> solo clv_book si lo registras.
"""

from __future__ import annotations

import sqlite3

import numpy as np
import pandas as pd

from footvalue.calibration.devig import devig
from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import MarketId

SELS = {"match_odds_1x2": ("home", "draw", "away"), "total_goals": ("over", "under"),
        "total_cards": ("over", "under"), "total_corners": ("over", "under")}


def clv_table(conn: sqlite3.Connection, config: AppConfig) -> pd.DataFrame:
    dec = pd.read_sql_query(
        "SELECT d.decision_id, d.bookmaker, d.odds_offered, d.decided_at, mo.match_id, mo.market, "
        "mo.selection, mo.line FROM decisions d JOIN model_outputs mo USING (output_id)", conn)
    return clv_for(conn, config, dec)


def clv_for(conn: sqlite3.Connection, config: AppConfig, dec: pd.DataFrame) -> pd.DataFrame:
    """CLV de cualquier lista de apuestas (columnas decision_id, bookmaker, odds_offered,
    match_id, market, selection, line)."""
    if dec.empty:
        return pd.DataFrame(columns=["decision_id", "clv_sharp", "clv_close", "clv_book",
                                     "sharp_source"])
    close = pd.read_sql_query(
        "SELECT match_id, bookmaker, market, selection, line, odds, captured_at FROM odds_snapshots "
        "WHERE snapshot_kind = 'closing' AND match_id IN "
        f"({','.join(str(int(m)) for m in dec['match_id'].unique())})", conn)
    close["line_key"] = close["line"].fillna(-1)
    groups = {k: g for k, g in close.groupby(["match_id", "market", "line_key", "bookmaker"])}
    priority = config.evaluation.sharp_close_priority
    rows = []
    for d in dec.itertuples(index=False):
        lk = -1 if pd.isna(d.line) else d.line
        sels = SELS.get(d.market)
        if sels is None:  # mercado derivado: no se guarda su cierre
            rows.append((d.decision_id, np.nan, np.nan, np.nan, None))
            continue
        clv_sharp, source = np.nan, None
        for book in priority:
            g = groups.get((d.match_id, d.market, lk, book))
            if g is None:
                continue
            last = g.sort_values("captured_at").groupby("selection")["odds"].last()
            if set(sels) <= set(last.index):
                probs = devig([last[s] for s in sels], config.market(MarketId(d.market)).devig_method.value)
                clv_sharp = d.odds_offered * float(probs[sels.index(d.selection)]) - 1
                source = book
                break
        avg = groups.get((d.match_id, d.market, lk, "market_avg"))
        clv_close = np.nan
        if avg is not None and d.selection in set(avg["selection"]):
            ref = avg[avg["selection"] == d.selection].sort_values("captured_at")["odds"].iloc[-1]
            clv_close = d.odds_offered / ref - 1
        own = groups.get((d.match_id, d.market, lk, d.bookmaker))
        clv_book = np.nan
        if own is not None and d.selection in set(own["selection"]):
            ref = own[own["selection"] == d.selection].sort_values("captured_at")["odds"].iloc[-1]
            clv_book = d.odds_offered / ref - 1
        rows.append((d.decision_id, clv_sharp, clv_close, clv_book, source))
    return pd.DataFrame(rows, columns=["decision_id", "clv_sharp", "clv_close", "clv_book",
                                       "sharp_source"])


def recent_clv(conn: sqlite3.Connection, config: AppConfig) -> list[float]:
    """CLV sharp de las apuestas ACEPTADAS, de la más reciente a la más antigua (stop CLV)."""
    t = clv_table(conn, config)
    if t.empty:
        return []
    acc = pd.read_sql_query("SELECT decision_id, decided_at FROM decisions WHERE action = 'accepted'",
                            conn)
    t = t.merge(acc, on="decision_id").dropna(subset=["clv_sharp"])
    return t.sort_values("decided_at", ascending=False)["clv_sharp"].tolist()


def record_book_closing(conn: sqlite3.Connection, decision_id: int, closing_odds: float,
                        captured_at) -> None:
    """Registra a mano la cuota de cierre de tu casa para esa selección (clv_book)."""
    from footvalue.ingest import writer
    from footvalue.schemas.canonical import OddsSnapshot

    d = conn.execute("SELECT d.bookmaker, mo.match_id, mo.market, mo.selection, mo.line FROM decisions d "
                     "JOIN model_outputs mo USING (output_id) WHERE d.decision_id = ?",
                     (decision_id,)).fetchone()
    if d is None:
        raise ValueError(f"no existe la decisión {decision_id}")
    writer.insert_odds(conn, [OddsSnapshot(
        match_id=d["match_id"], bookmaker=d["bookmaker"], market=d["market"],
        selection=d["selection"], line=d["line"], odds=closing_odds, captured_at=captured_at,
        snapshot_kind="closing", source="ui", fetched_at=captured_at)])
