"""Apuestas en papel: cada señal de valor de la ficha se guarda sola, sin dinero.

Qué se guarda: toda candidata que pasa los filtros de VALOR (EV sobre el umbral, cuota
en rango, mercado activo). También las que la app frena por riesgo (bloqueos, topes
agotados, stake mínimo): esas razones hablan de tu bankroll, no de si el detector acierta,
y descartarlas sesgaría la medida. El motivo queda en `held_back`.

Se mide a 1 unidad por señal. Reglas para no engañarse:
  * solo antes del partido;
  * manda la primera detección: recalcular con otra cuota no la cambia;
  * lo guardado no se edita ni se borra; un error se ANULA con motivo y queda contado.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pandas as pd

from footvalue.evaluation.clv import clv_for
from footvalue.evaluation.metrics import summarize
from footvalue.evaluation.settle import SettleReport, is_manual, outcome_for
from footvalue.ingest.clock import iso
from footvalue.schemas.config import AppConfig
from footvalue.settings import config_version

if TYPE_CHECKING:
    from footvalue.models.production import LeagueModels
    from footvalue.scan.extra import ExtraQuote
    from footvalue.ui.service import CandidateView, MatchInput

log = logging.getLogger(__name__)

TRIAL = "mercado en prueba: solo papel, sin importe"

# Partido ya jugado que corresponde a la señal: mismos equipos y liga, con la fecha exacta o
# la más cercana dentro de la tolerancia (aplazamientos de horas, fecha mal puesta por un día).
_FRAME_SQL = """
SELECT p.*, c.code AS league, th.canonical_name AS home, ta.canonical_name AS away, m.match_id,
       ABS(julianday(m.match_date) - julianday(p.match_date)) AS days_off
FROM paper_bets p JOIN competitions c ON c.competition_id = p.competition_id
JOIN teams th ON th.team_id = p.home_team_id JOIN teams ta ON ta.team_id = p.away_team_id
LEFT JOIN matches m ON m.competition_id = p.competition_id AND m.home_team_id = p.home_team_id
     AND m.away_team_id = p.away_team_id
     AND ABS(julianday(m.match_date) - julianday(p.match_date)) <= :tolerance
     AND EXISTS (SELECT 1 FROM match_stats s WHERE s.match_id = m.match_id
                 AND s.home_goals_ft IS NOT NULL)
ORDER BY p.detected_at DESC, p.paper_id DESC, days_off
"""

# El mismo partido, jugado más tarde en la misma temporada: se aplazó.
_REPLAY_SQL = """
SELECT MIN(m.match_date) FROM matches m JOIN match_stats s USING (match_id)
WHERE m.competition_id = ? AND m.home_team_id = ? AND m.away_team_id = ? AND m.season = ?
  AND julianday(m.match_date) - julianday(?) > ? AND s.home_goals_ft IS NOT NULL
"""

# ¿Hay ya resultados de esa liga posteriores al partido? Si no, falta descargar, no el partido.
_LATER_SQL = """
SELECT 1 FROM matches m JOIN match_stats s USING (match_id)
WHERE m.competition_id = ? AND m.match_date > ? AND s.home_goals_ft IS NOT NULL LIMIT 1
"""

# Tipos de nula. La fuente de resultados no dice por qué falta un partido: «cancelada» solo
# se pone a mano; «aplazada» también sola, cuando el partido aparece jugado en otra fecha.
VOID_KINDS = {"void": "other", "postponed": "postponed", "cancelled": "cancelled"}
STATUS = {"win": "ganada", "loss": "perdida", "postponed": "aplazada", "cancelled": "cancelada",
          "other": "nula"}

_STATS_SQL = """
SELECT home_goals_ft AS hg, away_goals_ft AS ag, home_yellow AS hy, away_yellow AS ay,
       home_red AS hr, away_red AS ar, home_corners AS hc, away_corners AS ac
FROM match_stats WHERE match_id = ? ORDER BY source <> 'football_data', source LIMIT 1
"""


@dataclass(frozen=True)
class RecordReport:
    saved: int = 0
    already: int = 0          # ya había una señal viva para esa selección
    held_back: int = 0        # de las guardadas, las que la app frena por riesgo
    skipped: str | None = None  # motivo por el que no se ha guardado ninguna

    def message(self) -> str:
        if self.skipped:
            return f"Papel: señales no guardadas ({self.skipped})."
        if not self.saved and not self.already:
            return "Papel: esta ficha no tiene señales de valor; no se guarda nada."
        parts = []
        if self.saved:
            parts.append(f"{self.saved} señal(es) guardada(s) automáticamente, sin dinero real")
        if self.held_back:
            parts.append(f"{self.held_back} de ellas frenada(s) por tus límites de riesgo")
        if self.already:
            parts.append(f"{self.already} ya estaba(n) guardada(s): se conserva la primera cuota")
        return "Papel: " + "; ".join(parts) + "."


def value_signals(candidates: list[CandidateView]) -> list[CandidateView]:
    return [c for c in candidates if not c.assessment.filters]


def features(cv: CandidateView) -> str:
    """Lo que se sabía al detectar: peso del modelo, muestra y qué movió su probabilidad."""
    return json.dumps({"peso_modelo": cv.w, "p_modelo_sin_recalibrar": cv.p_raw,
                       "partidos_del_equipo_con_menos_datos": cv.sample_size,
                       "distancia_modelo_mercado": cv.sharp_deviation,
                       "avisos": cv.semaphore_reasons,
                       "estadisticas": [[name, value] for name, value in cv.contributions]},
                      ensure_ascii=False)


def _open_match(conn: sqlite3.Connection, config: AppConfig, match: MatchInput, now: datetime
                ) -> tuple[int | None, datetime | None, str | None]:
    """(id de la competición, inicio, motivo para no guardar). Solo partidos sin empezar."""
    tz = ZoneInfo(config.risk.timezone)
    kickoff = (datetime.combine(match.match_date, match.kickoff_local, tz)
               if match.kickoff_local else None)
    if match.match_date < now.astimezone(tz).date() or (kickoff is not None and kickoff <= now):
        return None, kickoff, "el partido ya ha empezado o su fecha ha pasado"
    comp = conn.execute("SELECT competition_id FROM competitions WHERE code = ?",
                        (match.league,)).fetchone()
    if comp is None:
        raise ValueError(f"liga {match.league} no cargada")
    if conn.execute("SELECT 1 FROM matches m JOIN match_stats s USING (match_id) WHERE "
                    "m.competition_id = ? AND m.match_date = ? AND m.home_team_id = ? AND "
                    "m.away_team_id = ? AND s.home_goals_ft IS NOT NULL",
                    (comp["competition_id"], match.match_date.isoformat(), match.home_id,
                     match.away_id)).fetchone():
        return None, kickoff, "el partido ya tiene resultado"
    return comp["competition_id"], kickoff, None


def record_signals(conn: sqlite3.Connection, config: AppConfig, models: LeagueModels,
                   match: MatchInput, candidates: list[CandidateView], *, bookmaker: str,
                   now: datetime, run_id: str | None = None) -> RecordReport:
    """Guarda las señales de valor de una ficha, todas o ninguna."""
    signals = value_signals(candidates)
    if not signals:
        return RecordReport()
    comp_id, kickoff, skipped = _open_match(conn, config, match, now)
    if skipped:
        return RecordReport(skipped=skipped)

    saved = held = 0
    conn.execute("BEGIN")
    try:
        for cv in signals:
            a = cv.assessment
            reason = None if a.signal else ("; ".join(b.reason for b in a.blocks)
                                            or (a.stake.reason if a.stake else "sin stake"))
            row = {
                "competition_id": comp_id, "match_date": match.match_date.isoformat(),
                "kickoff_utc": iso(kickoff) if kickoff else None,
                "home_team_id": match.home_id, "away_team_id": match.away_id,
                "bookmaker": bookmaker, "market": cv.market, "selection": cv.selection,
                "line": cv.line, "odds": cv.house_odds,
                "reference_json": json.dumps(cv.reference) if cv.reference else None,
                "p_model": cv.p_model, "p_sharp": cv.p_sharp, "p_final": cv.p_final,
                "ev": a.ev, "ev_shrunk": a.ev_shrunk, "threshold": a.threshold,
                "semaphore": cv.semaphore, "stake_suggested": cv.stake, "held_back": reason,
                "detected_at": iso(now), "model_version": config.model.version,
                "config_version": config_version(config), "dataset_hash": models.dataset_hash,
                "run_id": run_id, "sport": "football", "fair_odds": 1 / cv.p_final,
                "sample_size": cv.sample_size, "features_json": features(cv)}
            new = _insert(conn, row)
            saved += new
            held += new if reason else 0
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    log.info("Papel: %d señales guardadas, %d ya existentes", saved, len(signals) - saved)
    return RecordReport(saved=saved, already=len(signals) - saved, held_back=held)


def _insert(conn: sqlite3.Connection, row: dict) -> int:
    return conn.execute(f"INSERT INTO paper_bets ({', '.join(row)}) VALUES "
                        f"({', '.join('?' * len(row))}) ON CONFLICT DO NOTHING",
                        tuple(row.values())).rowcount


def live_signals(conn: sqlite3.Connection, match: MatchInput, bookmaker: str) -> set[tuple]:
    """(mercado, selección, línea) de las señales no anuladas de un partido."""
    return {(r["market"], r["selection"], r["line"]) for r in conn.execute(
        "SELECT market, selection, line FROM paper_bets JOIN competitions USING (competition_id) WHERE "
        "code = ? AND match_date = ? AND home_team_id = ? AND away_team_id = ? AND bookmaker = ? AND "
        "(outcome IS NULL OR outcome <> 'void')", (match.league, match.match_date.isoformat(),
                                                   match.home_id, match.away_id, bookmaker))}


def record_extra(conn: sqlite3.Connection, config: AppConfig, models: LeagueModels, match: MatchInput,
                 q: ExtraQuote, *, bookmaker: str, now: datetime, run_id: str | None = None) -> RecordReport:
    """Guarda la señal de un mercado derivado: siempre sin importe, porque está en prueba."""
    comp_id, kickoff, skipped = _open_match(conn, config, match, now)
    if skipped:
        return RecordReport(skipped=skipped)
    sample = min(models.team_matches.get(match.home_id, 0), models.team_matches.get(match.away_id, 0))
    saved = _insert(conn, {
        "competition_id": comp_id, "match_date": match.match_date.isoformat(),
        "kickoff_utc": iso(kickoff) if kickoff else None, "home_team_id": match.home_id,
        "away_team_id": match.away_id, "bookmaker": bookmaker, "market": q.market,
        "selection": q.selection, "line": q.line, "odds": q.odds,
        "reference_json": json.dumps(q.reference) if q.reference else None, "p_model": q.p_model,
        "p_sharp": q.p_sharp, "p_final": q.p_final, "ev": q.ev, "ev_shrunk": q.ev_shrunk,
        "threshold": config.scanner.extra_markets.ev_threshold, "semaphore": "ámbar",
        "stake_suggested": 0.0, "held_back": TRIAL, "detected_at": iso(now),
        "model_version": config.model.version, "config_version": config_version(config),
        "dataset_hash": models.dataset_hash, "run_id": run_id, "sport": "football",
        "fair_odds": 1 / q.p_final, "sample_size": sample,
        "features_json": json.dumps({"p_cruzada": q.p_cross, "p_modelo": q.p_model}, ensure_ascii=False)})
    return RecordReport(saved=saved, already=1 - saved, held_back=saved)


def _bets(conn: sqlite3.Connection, config: AppConfig) -> pd.DataFrame:
    df = pd.read_sql_query(_FRAME_SQL, conn,
                           params={"tolerance": config.entity_matching.fixture_date_tolerance_days})
    return df.drop_duplicates("paper_id").drop(columns="days_off").reset_index(drop=True)


def paper_frame(conn: sqlite3.Connection, config: AppConfig) -> pd.DataFrame:
    """Todas las señales, de la más reciente a la más antigua, con su CLV."""
    df = _bets(conn, config)
    if df.empty:
        return df
    known = df.dropna(subset=["match_id"]).rename(
        columns={"paper_id": "decision_id", "odds": "odds_offered"})
    clv = clv_for(conn, config, known).rename(columns={"decision_id": "paper_id"}).astype(
        {"paper_id": "int64", "clv_sharp": float, "clv_close": float, "clv_book": float})
    return df.merge(clv, on="paper_id", how="left")


def _close(conn: sqlite3.Connection, paper_id: int, outcome: str, source: str, note: str | None,
           now: datetime, void_kind: str | None = None) -> int:
    return conn.execute(
        "UPDATE paper_bets SET outcome = ?, settled_at = ?, settlement_source = ?, note = ?, "
        "void_kind = ? WHERE paper_id = ? AND outcome IS NULL",
        (outcome, iso(now), source, note, void_kind, paper_id)).rowcount


def status(bet, today: date, config: AppConfig) -> str:
    """Estado en palabras: ganada, perdida, nula, aplazada, cancelada, pendiente o sin resultado."""
    if bet["outcome"] == "void":
        return STATUS[bet["void_kind"] or "other"]
    if isinstance(bet["outcome"], str):
        return STATUS[bet["outcome"]]
    due = date.fromisoformat(bet["match_date"]) + timedelta(days=config.validation.overdue_days)
    return "sin resultado" if today > due else "pendiente"


def _season(day: str) -> str:
    year, month = int(day[:4]), int(day[5:7])
    start = year if month >= 7 else year - 1
    return f"{start}-{start + 1}"


def settle_paper(conn: sqlite3.Connection, config: AppConfig, now: datetime) -> SettleReport:
    """Liquida las señales pendientes con los resultados descargados (mismas reglas que las reales)."""
    rep = SettleReport()
    df = _bets(conn, config)
    for bet in df[df["outcome"].isna()].itertuples(index=False):
        if pd.isna(bet.match_id):
            played = conn.execute(_REPLAY_SQL, (
                bet.competition_id, bet.home_team_id, bet.away_team_id, _season(bet.match_date),
                bet.match_date, config.entity_matching.fixture_date_tolerance_days)).fetchone()[0]
            if played:
                # SUPUESTO: la casa anula lo apostado para la fecha original. Comprueba sus reglas.
                rep.postponed += _close(conn, bet.paper_id, "void", "auto",
                                        f"aplazado: se jugó el {played}", now, "postponed")
                continue
            rep.pending_no_data += 1
            due = date.fromisoformat(bet.match_date) + timedelta(days=config.validation.overdue_days)
            if now.date() > due and conn.execute(_LATER_SQL, (bet.competition_id,
                                                              bet.match_date)).fetchone():
                rep.overdue += 1
            continue
        stats = conn.execute(_STATS_SQL, (int(bet.match_id),)).fetchone()
        row = pd.Series({k: float("nan") if v is None else v for k, v in dict(stats).items()}
                        | {"market": bet.market, "selection": bet.selection, "line": bet.line,
                           "league": bet.league})
        outcome, why = outcome_for(row, config)
        if outcome is not None:
            push = outcome == "void"  # hándicap o línea entera que cae justa: se devuelve
            rep.settled += _close(conn, bet.paper_id, outcome, "auto", why if push else None, now,
                                  "other" if push else None)
        elif is_manual(why):
            rep.manual_needed += 1
        else:
            rep.pending_no_data += 1
    log.info("Papel: %d liquidadas, %d aplazadas, %d sin resultado aún (%d ya deberían tenerlo), "
             "%d para revisión manual", rep.settled, rep.postponed, rep.pending_no_data, rep.overdue,
             rep.manual_needed)
    return rep


def settle_manual(conn: sqlite3.Connection, paper_id: int, outcome: str, now: datetime,
                  note: str | None = None) -> None:
    """Liquidación a mano. 'void' anula la señal y exige un motivo; 'postponed' (aplazada) y
    'cancelled' (cancelada) también la anulan, y el motivo es opcional."""
    if outcome not in ("win", "loss", *VOID_KINDS):
        raise ValueError("resultado: win, loss, void, postponed o cancelled")
    note = (note or "").strip() or None
    if outcome == "void" and note is None:
        raise ValueError("para anular una señal hace falta un motivo")
    kind = VOID_KINDS.get(outcome)
    if kind:
        note = note or STATUS[kind]
        outcome = "void"
    if not _close(conn, paper_id, outcome, "manual", note, now, kind):
        raise ValueError(f"la señal {paper_id} no existe o ya está liquidada")


def paper_performance(df: pd.DataFrame, config: AppConfig) -> dict[str, pd.DataFrame]:
    """Tablas a 1 unidad por señal: total, por mercado y por semáforo (sin anuladas)."""
    if df.empty:
        return {}
    commission = {b.id: b.exchange_commission for b in config.bookmakers.operating}
    live = df[df["outcome"].isna() | (df["outcome"] != "void")].assign(
        unit=1.0, odds_offered=lambda d: d["odds"],
        commission=lambda d: d["bookmaker"].map(commission).fillna(0.0))
    if live.empty:
        return {}

    def row(group: pd.DataFrame, label: str) -> dict:
        s = summarize(group, label, "unit", config).as_row()
        settled = group[group["outcome"].notna()]
        return {"grupo": label, "señales": s["apuestas"], "liquidadas": s["liquidadas"],
                "EV previsto": round(settled["ev"].mean(), 4) if len(settled) else None,
                "EV encogido previsto": round(settled["ev_shrunk"].mean(), 4) if len(settled) else None,
                "yield real": s["yield"], "yield IC": s["yield IC"], "ganancia (unidades)": s["P&L €"],
                "acierto": s["acierto"], "CLV sharp": s["CLV sharp"], "CLV IC": s["CLV IC"],
                "n CLV": s["n CLV"], "concluyente (≥ mín.)": s["concluyente (≥ mín.)"]}

    return {"global": pd.DataFrame([row(live, "todas las señales")]),
            "por_mercado": pd.DataFrame([row(g, m) for m, g in live.groupby("market")]),
            "por_semaforo": pd.DataFrame([row(g, s) for s, g in live.groupby("semaphore")])}
