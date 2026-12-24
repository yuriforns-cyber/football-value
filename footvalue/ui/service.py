"""Lógica de la ficha de decisión, sin Streamlit (testable de punta a punta).

Flujo: partido (liga, local, visitante, fecha) + cuotas de tu casa + cuotas de
referencia (ADR 0003) -> candidatas con p_modelo, p_sharp, p_final, cuota justa,
EV con y sin encogimiento, stake, semáforo y top variables -> aceptar / rechazar
con motivo -> se escriben odds_snapshots, model_outputs y decisions en UNA
transacción. Con dry_run=True se recorre todo igual y se deshace al final.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, time

import pandas as pd

from footvalue.calibration.devig import devig
from footvalue.calibration.recalibrate import load_recalibration
from footvalue.ingest import writer
from footvalue.ingest.clock import iso
from footvalue.models.production import LeagueModels, SelectionPrice, price_match
from footvalue.schemas.canonical import Decision, Match, ModelOutput, OddsSnapshot
from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import MarketId
from footvalue.settings import config_version
from footvalue.valuation import calibration as cal
from footvalue.valuation.engine import Assessment, Candidate, assess

log = logging.getLogger(__name__)

SELECTIONS = {MarketId.MATCH_ODDS_1X2.value: ("home", "draw", "away"),
              MarketId.TOTAL_GOALS.value: ("over", "under"),
              MarketId.TOTAL_CARDS.value: ("over", "under"),
              MarketId.TOTAL_CORNERS.value: ("over", "under")}
SHARP_MARKETS = (MarketId.MATCH_ODDS_1X2.value, MarketId.TOTAL_GOALS.value)


@dataclass(frozen=True)
class MatchInput:
    league: str
    home_id: int
    away_id: int
    match_date: date
    kickoff_local: time | None = None
    referee_id: int | None = None


@dataclass
class OddsInput:
    """Cuotas de UNA línea de mercado: casa (las que tengas) y referencia (todas o ninguna)."""

    market: str
    line: float | None
    house: dict[str, float]
    reference: dict[str, float] = field(default_factory=dict)


@dataclass
class CandidateView:
    market: str
    selection: str
    line: float | None
    house_odds: float
    p_model: float
    p_sharp: float | None
    p_final: float
    w: float
    semaphore: str              # verde / ámbar / rojo
    semaphore_reasons: list[str]
    sample_size: int
    sharp_deviation: float | None
    contributions: list[tuple[str, float]]
    assessment: Assessment
    reference: dict[str, float]
    p_raw: float | None = None  # p del modelo antes de recalibrar (ADR 0009)

    @property
    def ev(self) -> float:
        return self.assessment.ev

    @property
    def ev_shrunk(self) -> float:
        return self.assessment.ev_shrunk

    @property
    def stake(self) -> float:
        return self.assessment.stake.stake if self.assessment.stake else 0.0

    def row(self) -> dict:
        return {"mercado": self.market, "selección": self.selection,
                "línea": self.line, "cuota casa": self.house_odds,
                "cuota justa": round(1 / self.p_final, 3), "p_modelo": round(self.p_model, 4),
                "p_sharp": None if self.p_sharp is None else round(self.p_sharp, 4),
                "p_final": round(self.p_final, 4), "w": self.w,
                "EV": round(self.ev, 4), "EV encogido": round(self.ev_shrunk, 4),
                "umbral": round(self.assessment.threshold, 4), "stake €": self.stake,
                "semáforo": self.semaphore, "señal": "APOSTAR" if self.assessment.signal else "no"}


def blend_weights(config: AppConfig) -> dict[str, float]:
    path = config.paths.models_dir / "blend_weights.json"
    if not path.exists():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    return {m: (v or {}).get("w") for m, v in doc.get("weights", {}).items() if (v or {}).get("w") is not None}


def semaphore(config: AppConfig, sample: int, deviation: float | None,
               market: str) -> tuple[str, list[str]]:
    """Verde / ámbar / rojo según tamaño de muestra y discrepancia con la referencia sharp."""
    c = config.confidence
    level, reasons = 0, []  # 0 verde, 1 ámbar, 2 rojo

    def flag(new_level: int, why: str) -> None:
        nonlocal level
        level = max(level, new_level)
        reasons.append(why)

    if sample < c.min_team_matches_amber:
        flag(2, f"muestra escasa: {sample} partidos del equipo con menos datos")
    elif sample < c.min_team_matches_green:
        flag(1, f"muestra media: {sample} partidos")
    if deviation is None:
        if market in SHARP_MARKETS:
            flag(2, "sin cuotas de referencia: precio solo del modelo (peor que el mercado en el backtest)")
        else:
            flag(1, "mercado sin referencia sharp (no calibrable, ADR 0005)")
    elif deviation > c.max_sharp_deviation_amber:
        flag(2, f"modelo y mercado discrepan {deviation:.1%}")
    elif deviation > c.max_sharp_deviation_green:
        flag(1, f"discrepancia modelo-mercado {deviation:.1%}")
    return ("verde", "ámbar", "rojo")[level], reasons


def build_candidates(models: LeagueModels, match: MatchInput, odds: list[OddsInput],
                     config: AppConfig, conn: sqlite3.Connection, now: datetime,
                     bookmaker: str, calibration: dict | None = None,
                     match_id: int | None = None) -> list[CandidateView]:
    """Candidatas ordenadas por EV encogido (de mayor a menor). No escribe nada."""
    prices = {(p.market, p.selection, p.line): p
              for p in price_match(models, match.home_id, match.away_id, config, match.referee_id,
                                   recalibration=load_recalibration(config))}
    weights = blend_weights(config)
    from footvalue.evaluation.clv import recent_clv

    clv_recent = recent_clv(conn, config)  # alimenta el stop por CLV ("modelo roto")
    sample = min(models.team_matches.get(match.home_id, 0), models.team_matches.get(match.away_id, 0))
    out: list[CandidateView] = []
    for o in odds:
        sels = SELECTIONS[o.market]
        p_ref: dict[str, float] = {}
        if o.reference:
            if set(o.reference) != set(sels):
                raise ValueError(f"{o.market}: las cuotas de referencia deben cubrir {list(sels)}")
            probs = devig([o.reference[s] for s in sels],
                          config.market(MarketId(o.market)).devig_method.value)
            p_ref = dict(zip(sels, map(float, probs)))
        for sel, house in o.house.items():
            if sel not in sels:
                raise ValueError(f"selección '{sel}' no válida en {o.market}")
            price: SelectionPrice = prices.get((o.market, sel, o.line))
            if price is None:
                raise ValueError(f"el modelo no tiene precio para {o.market} {sel} {o.line}")
            p_sharp = p_ref.get(sel)
            w = weights.get(o.market, 1.0) if p_sharp is not None else 1.0
            p_final = w * price.p_model + (1 - w) * p_sharp if p_sharp is not None else price.p_model
            deviation = abs(price.p_model - p_sharp) if p_sharp is not None else None
            sem, reasons = semaphore(config, sample, deviation, o.market)
            cand = Candidate(market=o.market, selection=sel, odds=house, bookmaker=bookmaker,
                             p_final=p_final, league=match.league, home_team_id=match.home_id,
                             away_team_id=match.away_id, match_key=match_id, line=o.line,
                             p_model=price.p_model, p_sharp=p_sharp)
            a = assess(cand, config, conn, now, calibration=calibration, recent_clv=clv_recent,
                       record=False)
            out.append(CandidateView(o.market, sel, o.line, house, price.p_model, p_sharp, p_final,
                                     w, sem, reasons, sample, deviation, price.contributions, a,
                                     dict(o.reference), price.p_raw))
    return sorted(out, key=lambda c: -c.ev_shrunk)


def ensure_match(conn: sqlite3.Connection, config: AppConfig, match: MatchInput,
                 now: datetime) -> int:
    """Partido por clave natural; si no existe se crea (source='ui'). Cuando football-data
    publique el resultado con la misma fecha, la ingesta reutilizará este partido."""
    from zoneinfo import ZoneInfo

    comp = conn.execute("SELECT competition_id FROM competitions WHERE code = ?",
                        (match.league,)).fetchone()
    if comp is None:
        raise ValueError(f"liga {match.league} no cargada")
    start = match.match_date.year if match.match_date.month >= 7 else match.match_date.year - 1
    kickoff = (datetime.combine(match.match_date, match.kickoff_local,
                                ZoneInfo(config.risk.timezone)) if match.kickoff_local else None)
    match_id, _ = writer.upsert_match(conn, Match(
        competition_id=comp["competition_id"], season=f"{start}-{start + 1}",
        match_date=match.match_date, kickoff_utc=kickoff, home_team_id=match.home_id,
        away_team_id=match.away_id, source="ui", fetched_at=now))
    return match_id


@dataclass
class RecordResult:
    decision_id: int | None
    output_id: int | None
    snapshot_id: int | None
    dry_run: bool
    message: str


def record_decision(conn: sqlite3.Connection, config: AppConfig, models: LeagueModels,
                    match: MatchInput, cv: CandidateView, *, action: str, now: datetime,
                    bookmaker: str, reject_template: str | None = None,
                    reject_text: str | None = None, stake_real: float | None = None,
                    dry_run: bool = False, run_id: str | None = None,
                    calibration: dict | None = None) -> RecordResult:
    """Escribe la cuota de la casa (y la de referencia), la salida del modelo y la
    decisión, en una transacción. Revalúa el riesgo en el momento de decidir."""
    if action not in ("accepted", "rejected"):
        raise ValueError("acción: accepted o rejected")
    reason = None
    if action == "rejected":
        if not reject_template:
            raise ValueError("un rechazo necesita motivo (plantilla)")
        reason = f"[{reject_template}] {reject_text or ''}".strip()
    conn.execute("BEGIN")
    try:
        match_id = ensure_match(conn, config, match, now)
        # revaluación con el partido ya identificado (tope por partido) y registro de stops
        cand = Candidate(market=cv.market, selection=cv.selection, odds=cv.house_odds,
                         bookmaker=bookmaker, p_final=cv.p_final, league=match.league,
                         home_team_id=match.home_id, away_team_id=match.away_id,
                         match_key=match_id, line=cv.line, p_model=cv.p_model, p_sharp=cv.p_sharp)
        from footvalue.evaluation.clv import recent_clv

        a = assess(cand, config, conn, now, calibration=calibration, record=not dry_run,
                   run_id=run_id, recent_clv=recent_clv(conn, config))
        if action == "accepted" and not a.signal:
            log.warning("Apuesta aceptada SIN señal del sistema: %s", "; ".join(
                [b.reason for b in a.blocks] + a.filters) or "stake 0")
        snaps = [OddsSnapshot(match_id=match_id, bookmaker=bookmaker, market=cv.market,
                              selection=cv.selection, line=cv.line, odds=cv.house_odds,
                              captured_at=now, snapshot_kind="manual", source="ui", fetched_at=now)]
        for sel, odd in cv.reference.items():
            snaps.append(OddsSnapshot(match_id=match_id, bookmaker=config.ui.reference_bookmaker,
                                      market=cv.market, selection=sel, line=cv.line, odds=odd,
                                      captured_at=now, snapshot_kind="manual", source="ui",
                                      fetched_at=now))
        writer.insert_odds(conn, snaps)
        snapshot_id = conn.execute(
            "SELECT snapshot_id FROM odds_snapshots WHERE match_id = ? AND bookmaker = ? AND market = ? "
            "AND selection = ? AND COALESCE(line, -1) = COALESCE(?, -1) AND captured_at = ? "
            "AND snapshot_kind = 'manual'", (match_id, bookmaker, cv.market, cv.selection, cv.line,
                                             iso(now))).fetchone()["snapshot_id"]
        cfg_v = config_version(config)
        out = writer.to_db(ModelOutput(
            match_id=match_id, market=cv.market, selection=cv.selection, line=cv.line,
            p_model=cv.p_model, p_sharp=cv.p_sharp, p_final=cv.p_final, blend_weight=cv.w,
            fair_odds=1 / cv.p_final, sample_size=cv.sample_size, sharp_deviation=cv.sharp_deviation,
            top_features_json=json.dumps(cv.contributions, ensure_ascii=False),
            model_version=config.model.version, config_version=cfg_v, created_at=now,
            dataset_hash=models.dataset_hash))
        output_id = conn.execute(f"INSERT INTO model_outputs ({', '.join(out)}) VALUES "
                                 f"({', '.join('?' * len(out))})", tuple(out.values())).lastrowid
        dec = writer.to_db(Decision(
            output_id=output_id, snapshot_id=snapshot_id, bookmaker=bookmaker,
            odds_offered=cv.house_odds, ev=a.ev, ev_shrunk=a.ev_shrunk,
            stake_suggested=a.stake.stake if a.stake else 0.0,
            stake_real=stake_real if action == "accepted" else None, action=action,
            reject_reason=reason, decided_at=now, model_version=config.model.version,
            config_version=cfg_v))
        decision_id = conn.execute(f"INSERT INTO decisions ({', '.join(dec)}) VALUES "
                                   f"({', '.join('?' * len(dec))})", tuple(dec.values())).lastrowid
        if dry_run:
            conn.execute("ROLLBACK")
            return RecordResult(None, None, None, True,
                                f"DRY-RUN: se habría registrado la decisión ({action}); no se ha escrito nada")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    log.info("Decisión %d registrada: %s %s %s @ %.2f (%s)", decision_id, cv.market, cv.selection,
             cv.line or "", cv.house_odds, action)
    return RecordResult(decision_id, output_id, snapshot_id, False,
                        f"Decisión {decision_id} registrada ({'aceptada' if action == 'accepted' else 'rechazada'})")


def set_stake_real(conn: sqlite3.Connection, decision_id: int, stake: float) -> None:
    if stake < 0:
        raise ValueError("el stake real no puede ser negativo")
    row = conn.execute("SELECT action FROM decisions WHERE decision_id = ?", (decision_id,)).fetchone()
    if row is None or row["action"] != "accepted":
        raise ValueError("solo se registra stake real en decisiones aceptadas")
    conn.execute("UPDATE decisions SET stake_real = ? WHERE decision_id = ?", (stake, decision_id))


def settle(conn: sqlite3.Connection, decision_id: int, outcome: str, now: datetime) -> None:
    """Liquidación manual (la automática desde resultados llega en la Fase 5)."""
    from footvalue.schemas.canonical import BetResult

    row = writer.to_db(BetResult(decision_id=decision_id, outcome=outcome, settled_at=now,
                                settlement_source="manual"))
    conn.execute(f"INSERT INTO results ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                 tuple(row.values()))


def history(conn: sqlite3.Connection) -> pd.DataFrame:
    """Historial navegable de decisiones (la columna de CLV se añade en la Fase 5)."""
    return pd.read_sql_query(
        """SELECT d.decision_id AS id, d.decided_at AS fecha, c.code AS liga,
                  th.canonical_name AS local, ta.canonical_name AS visitante, m.match_date AS partido,
                  mo.market AS mercado, mo.selection AS selección, mo.line AS línea,
                  d.bookmaker AS casa, d.odds_offered AS cuota, ROUND(1.0 / mo.p_final, 3) AS cuota_justa,
                  ROUND(d.ev, 4) AS ev, ROUND(d.ev_shrunk, 4) AS ev_encogido,
                  d.stake_suggested AS stake_sugerido, d.stake_real, d.action AS acción,
                  d.reject_reason AS motivo, r.outcome AS resultado, d.model_version, d.config_version
           FROM decisions d JOIN model_outputs mo USING (output_id)
           JOIN matches m ON m.match_id = mo.match_id
           JOIN competitions c ON c.competition_id = m.competition_id
           JOIN teams th ON th.team_id = m.home_team_id JOIN teams ta ON ta.team_id = m.away_team_id
           LEFT JOIN results r ON r.decision_id = d.decision_id
           ORDER BY d.decided_at DESC, d.decision_id DESC""", conn)


def sheet_frame(candidates: list[CandidateView]) -> pd.DataFrame:
    """Ficha de decisión como tabla (exportable a CSV)."""
    return pd.DataFrame([c.row() for c in candidates])


def threshold_info(config: AppConfig, calibration: dict | None, market: str) -> str:
    return cal.threshold_for(calibration, market, config)[1]
