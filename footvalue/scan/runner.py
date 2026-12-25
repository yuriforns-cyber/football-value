"""Una pasada del escáner: próximos partidos -> cuotas -> emparejar -> valorar -> guardar -> avisar.

Valora con las MISMAS funciones que la ficha (service.build_candidates) y guarda las señales
donde siempre (paper.record_signals). Añade tres filtros propios de una lectura automática:
la referencia tiene que haberse leído a la vez, el precio tiene que traer hora, y un EV
demasiado bonito se trata como un error de datos. Nunca hace apuestas.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from calendar import monthrange
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from footvalue import alerts
from footvalue.evaluation import paper
from footvalue.ingest.clock import Clock, iso, parse_iso, utc_now
from footvalue.ingest.entities import EntityResolver
from footvalue.ingest.http import FetchError, HttpClient
from footvalue.ingest.parsers.base import ParseError
from footvalue.models.production import LeagueModels
from footvalue.scan import extra, matching
from footvalue.scan.oddspapi import SOURCE, OddsPapi, ProviderFixture, QuotaExceeded
from footvalue.schemas.config import AppConfig
from footvalue.ui import radar
from footvalue.ui import service as svc
from footvalue.validation import derived as measured
from footvalue.valuation.calibration import load_calibration

log = logging.getLogger(__name__)

REQUESTS_PER_GROUP = 2                    # Winamax y la referencia
STALE_RUN = timedelta(minutes=30)         # una pasada más vieja que esto se cortó a medias
NAMES = {"home": "gana el local", "draw": "empate", "away": "gana el visitante",
         "over": "más de", "under": "menos de"}


class ScanBusy(RuntimeError):
    """Ya hay otra pasada en marcha."""


@dataclass
class ScanReport:
    scan_id: int
    status: str = "ok"
    expected: int = 0
    priced: int = 0
    evaluations: int = 0
    signals: int = 0
    new_alerts: int = 0
    requests: int = 0
    permanent: bool = False  # repetir no lo arregla (p. ej. clave rechazada)
    issues: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # avisos que no son un problema

    def message(self) -> str:
        text = (f"{self.priced} de {self.expected} partidos con cuotas, {self.evaluations} cuotas "
                f"valoradas, {self.signals} señal(es), {self.requests} petición(es) gastada(s)")
        if self.priced and not self.signals:
            text += ". No hay oportunidades interesantes ahora mismo"
        return text + "".join(f". {x}" for x in self.issues + self.notes)


def run_scan(conn: sqlite3.Connection, config: AppConfig, *, provider: OddsPapi,
             fixtures_client: HttpClient, models_for: Callable[[str], LeagueModels],
             clock: Clock = utc_now, run_id: str | None = None,
             post: alerts.Post = alerts._post) -> ScanReport:
    """Lanza ScanBusy si hay otra en marcha. Los fallos de red o de formato quedan en el informe."""
    rep = ScanReport(_start(conn, clock(), run_id))
    try:
        _scan(conn, config, provider, fixtures_client, models_for, clock, run_id, rep)
        rep.status = "partial" if rep.issues else "ok"
    except (FetchError, ParseError, QuotaExceeded) as exc:
        rep.status = "error"
        rep.permanent = bool(getattr(exc, "permanent", False))
        rep.issues.append(str(exc))
        now = clock()
        alerts.create(conn, kind="problem", title="El escáner no ha podido terminar", body=str(exc),
                      dedupe_key=f"problem|{now:%Y-%m-%d}|{exc}", now=now)
    except BaseException as exc:
        rep.status = "error"
        rep.issues.append(f"error inesperado ({type(exc).__name__})")
        raise
    finally:
        rep.requests = provider.requests
        conn.execute(
            "UPDATE scan_runs SET finished_at = ?, status = ?, matches_expected = ?, matches_priced = ?, "
            "evaluations = ?, signals = ?, requests = ?, message = ? WHERE scan_id = ?",
            (iso(clock()), rep.status, rep.expected, rep.priced, rep.evaluations, rep.signals,
             rep.requests, "; ".join(rep.issues + rep.notes) or None, rep.scan_id))
    paper.settle_paper(conn, config, clock())
    alerts.send_pending(conn, config, clock(), post)
    log.info("Escáner %s: %s", rep.status, rep.message())
    return rep


def _start(conn: sqlite3.Connection, now: datetime, run_id: str | None) -> int:
    conn.execute("BEGIN IMMEDIATE")
    try:
        for row in conn.execute("SELECT scan_id, started_at FROM scan_runs WHERE status = 'running'").fetchall():
            if now - parse_iso(row["started_at"]) < STALE_RUN:
                raise ScanBusy("ya hay una pasada en marcha")
            conn.execute("UPDATE scan_runs SET status = 'error', finished_at = ?, message = ? WHERE "
                         "scan_id = ?", (iso(now), "interrumpida", row["scan_id"]))
        scan_id = conn.execute("INSERT INTO scan_runs (started_at, status, provider, run_id) "
                               "VALUES (?, 'running', ?, ?)", (iso(now), SOURCE, run_id)).lastrowid
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return scan_id


def _scan(conn, config, provider, fixtures_client, models_for, clock, run_id, rep) -> None:
    cfg = config.scanner
    now = clock()
    data = radar.fetch_fixtures(fixtures_client, config)
    limit = now + timedelta(hours=cfg.horizon_hours)
    expected = [m for m in radar.upcoming(data.fixtures, config, conn, now)
                if m.league in cfg.leagues
                and (m.kickoff <= limit if m.kickoff else m.fixture.match_date <= limit.date())]
    expected = _affordable(expected, config, rep)
    rep.expected = len(expected)
    if not expected:
        return  # sin partidos cerca no se gasta ninguna petición
    weights = svc.blend_weights(config)
    if missing := [m.value for m in cfg.markets if m.value not in weights]:
        # Sin el peso calibrado, la valoración usaría solo el modelo, que es peor que el mercado.
        raise ParseError(f"falta calibrar {', '.join(missing)}: ejecuta `make backtest`")
    tournaments, issues = provider.tournaments()
    leagues = {m.league for m in expected}
    rep.issues += [i for i in issues if i.split(":")[0] in leagues]
    ids = sorted(tournaments[lg] for lg in leagues if lg in tournaments)
    if not ids:
        return
    markets = provider.markets({(m.value, line): kind for m, kind in cfg.markets.items()
                                for line in (config.market(m).lines or [None])})
    if not markets:
        raise ParseError("el proveedor no describe ningún mercado como se esperaba")
    doc = None
    if cfg.extra_markets.enabled:
        x = cfg.extra_markets
        markets = provider.extra_markets(x.types, {m.value: k for m, k in x.informative.items()}) | markets
        doc = measured.load(config)
    size = provider.cfg.tournaments_per_request
    groups = [ids[i:i + size] for i in range(0, len(ids), size)]
    if provider.budget.left() < REQUESTS_PER_GROUP * len(groups):
        raise QuotaExceeded("no quedan peticiones este mes para una pasada completa")
    league_of = {t: lg for lg, t in tournaments.items()}
    resolver = EntityResolver(conn, config.entity_matching, clock)
    calibration = load_calibration(config.paths.models_dir)
    done: set[tuple] = set()
    for group in groups:
        house, bad = provider.odds(config.sources.oddspapi.bookmakers[cfg.bookmaker], group, markets)
        house_at = clock()
        sharp, bad_ref = provider.odds(config.sources.oddspapi.reference, group, markets)
        if clock() - house_at > timedelta(minutes=cfg.max_reference_gap_minutes):
            rep.issues.append("la referencia llegó demasiado tarde: cuotas descartadas")
            continue
        if bad or bad_ref:
            rep.issues.append(f"{bad + bad_ref} partido(s) del proveedor ilegibles")
        reference = {fx.fixture_id: fx for fx in sharp}
        for fx in house:
            league = league_of.get(fx.tournament_id)
            near = [m for m in expected if m.league == league and matching.same_time(fx, m, config)]
            if fx.status != 0 or fx.start <= clock() or not fx.prices or not near:
                continue
            match = matching.find(fx, near, resolver, config)
            if match is None:
                rep.issues.append(f"{fx.home} – {fx.away}: nombres dudosos, no se valora")
                continue
            key = (match.league, match.home_id, match.away_id)
            if key in done:
                raise ParseError(f"el proveedor da dos veces el partido {fx.home} – {fx.away}")
            done.add(key)
            _value(conn, config, fx, reference.get(fx.fixture_id), match, models_for, calibration, doc,
                   house_at, clock, run_id, rep)


def _affordable(expected: list, config: AppConfig, rep: ScanReport) -> list:
    """Partidos de las ligas que caben en la pasada: las primeras de la lista que juegan pronto."""
    cfg = config.scanner
    playing = {m.league for m in expected}
    order = [lg for lg in cfg.leagues if lg in playing]
    size = cfg.max_groups_per_scan * config.sources.oddspapi.tournaments_per_request
    if left_out := order[size:]:
        rep.notes.append(f"Ligas fuera de esta pasada para no gastar más peticiones: {', '.join(left_out)}")
    return [m for m in expected if m.league in order[:size]]


def _value(conn, config, fx: ProviderFixture, ref: ProviderFixture | None, match, models_for,
           calibration, doc, captured_at, clock, run_id, rep) -> None:
    odds, hours = [], {}
    for (market, line), prices in fx.prices.items():
        if market not in config.scanner.markets:
            continue  # derivado: lo valora scan.extra
        sharp = ref.prices.get((market, line), {}) if ref else {}
        if set(sharp) != set(svc.SELECTIONS[market]):
            continue  # sin referencia completa y simultánea no hay con qué comparar
        odds.append(svc.OddsInput(market, line, {s: p.odds for s, p in prices.items()},
                                  {s: p.odds for s, p in sharp.items()}))
        hours |= {(market, line, s): p.changed_at for s, p in prices.items()}
    if not odds and not (config.scanner.extra_markets.enabled and ref):
        return
    tz = ZoneInfo(config.risk.timezone)
    day = match.fixture.match_date
    mi = svc.MatchInput(match.league, match.home_id, match.away_id, day,
                        fx.start.astimezone(tz).time(), match.referee_id)
    models = models_for(match.league)
    cands = svc.build_candidates(models, mi, odds, config, conn, clock(), config.scanner.bookmaker,
                                 calibration)
    others = extra.quotes(fx, ref, models, mi, doc, config) if config.scanner.extra_markets.enabled else []
    if not cands and not others:
        return
    rep.priced += 1
    good = []
    for c in cands:
        changed = hours[c.market, c.line, c.selection]
        reason = _discard(c, changed, config)
        _store(conn, rep.scan_id, mi, fx, c, changed, captured_at, reason, config)
        rep.evaluations += 1
        if reason is None:
            good.append(c)
    chosen = extra.keep_one(others, paper.live_signals(conn, mi, config.scanner.bookmaker), bool(good))
    for q in others:
        _store_extra(conn, rep.scan_id, mi, fx, q, captured_at, config)
        rep.evaluations += 1
    now = clock()
    if fx.start <= now:
        return
    if chosen is not None:
        _signal_extra(conn, config, models, match, mi, fx, chosen, now, run_id, rep)
    if not good:
        return
    saved = paper.record_signals(conn, config, models, mi, good, bookmaker=config.scanner.bookmaker,
                                 now=now, run_id=run_id)
    if saved.skipped:
        rep.issues.append(f"{fx.home} – {fx.away}: {saved.skipped}")
        return
    rep.signals += len(good)
    for c in good:
        rep.new_alerts += _alert(conn, config, match, fx, c, now)


def _discard(c: svc.CandidateView, changed: str | None, config: AppConfig) -> str | None:
    if c.assessment.filters:
        return "; ".join(c.assessment.filters)
    if not changed:
        return "el precio llega sin hora"
    if c.ev > config.scanner.max_plausible_ev:
        return f"EV {c.ev:+.1%} sospechoso: probable error de datos"
    return None


def _store(conn, scan_id, mi, fx, c, changed, captured_at, reason, config) -> None:
    row = {"scan_id": scan_id, "match_date": mi.match_date.isoformat(), "kickoff_utc": iso(fx.start),
           "home_team_id": mi.home_id, "away_team_id": mi.away_id,
           "bookmaker": config.scanner.bookmaker, "market": c.market, "selection": c.selection,
           "line": c.line, "odds": c.house_odds, "price_changed_at": changed,
           "captured_at": iso(captured_at), "reference_json": json.dumps(c.reference),
           "p_model": c.p_model, "p_sharp": c.p_sharp, "p_final": c.p_final, "ev": c.ev,
           "ev_shrunk": c.ev_shrunk, "threshold": c.assessment.threshold, "semaphore": c.semaphore,
           "discard_reason": reason}
    _insert(conn, mi, row)


def _insert(conn, mi, row: dict) -> None:
    conn.execute(f"INSERT INTO scan_evaluations (competition_id, {', '.join(row)}) VALUES ((SELECT "
                 f"competition_id FROM competitions WHERE code = ?), {', '.join('?' * len(row))})",
                 (mi.league, *row.values()))


def _store_extra(conn, scan_id, mi, fx, q: extra.ExtraQuote, captured_at, config) -> None:
    _insert(conn, mi, {
        "scan_id": scan_id, "match_date": mi.match_date.isoformat(), "kickoff_utc": iso(fx.start),
        "home_team_id": mi.home_id, "away_team_id": mi.away_id, "bookmaker": config.scanner.bookmaker,
        "market": q.market, "selection": q.selection, "line": q.line, "odds": q.odds,
        "price_changed_at": q.changed_at, "captured_at": iso(captured_at),
        "reference_json": json.dumps(q.reference) if q.reference else None, "p_model": q.p_model,
        "p_sharp": q.p_sharp, "p_cross": q.p_cross, "p_final": q.p_final, "ev": q.ev,
        "ev_shrunk": q.ev_shrunk, "threshold": config.scanner.extra_markets.ev_threshold,
        "semaphore": "ámbar", "discard_reason": q.discard})


def _signal_extra(conn, config, models, match, mi, fx, q: extra.ExtraQuote, now, run_id, rep) -> None:
    saved = paper.record_extra(conn, config, models, mi, q, bookmaker=config.scanner.bookmaker, now=now,
                               run_id=run_id)
    if saved.skipped:
        rep.issues.append(f"{fx.home} – {fx.away}: {saved.skipped}")
        return
    rep.signals += 1
    start = fx.start.astimezone(ZoneInfo(config.risk.timezone))
    body = (f"{q.text} a {q.odds:.2f} en {config.scanner.bookmaker}. Empieza el {start:%d/%m a las %H:%M}. "
            f"Cuota justa {1 / q.p_final:.2f}; ventaja estimada {q.ev_shrunk:+.1%}. Mercado en prueba: solo "
            "en papel, sin importe. La ventaja no está demostrada.")
    key = f"signal|{mi.league}|{mi.match_date}|{mi.home_id}|{mi.away_id}|{q.market}|{q.selection}|{q.line}"
    rep.new_alerts += alerts.create(conn, kind="signal", title=f"{match.fixture.home} – {match.fixture.away}",
                                    body=body, dedupe_key=key, now=now, expires_at=fx.start)


def _alert(conn, config, match, fx, c, now) -> bool:
    fixture = match.fixture
    line = f" {c.line:g} goles".replace(".", ",") if c.line is not None else ""
    start = fx.start.astimezone(ZoneInfo(config.risk.timezone))
    lowest = radar.min_signal_odds(c.p_final, c.market, config, load_calibration(config.paths.models_dir))
    body = (f"{NAMES[c.selection]}{line} a {c.house_odds:.2f} en {config.scanner.bookmaker}. Empieza el "
            f"{start:%d/%m a las %H:%M}. Ventaja estimada {c.ev_shrunk:+.1%}. ")
    if lowest is not None:
        body += f"Si ahora paga menos de {lowest:.2f}, ya no hay valor. "
    if c.assessment.blocks:
        body += "La app la frena por riesgo: " + "; ".join(b.reason for b in c.assessment.blocks) + ". "
    body += "Señal en papel; la ventaja no está demostrada."
    key = f"signal|{match.league}|{fixture.match_date}|{match.home_id}|{match.away_id}|{c.market}|{c.selection}|{c.line}"
    return alerts.create(conn, kind="signal", title=f"{fixture.home} – {fixture.away}", body=body,
                         dedupe_key=key, now=now, expires_at=fx.start)


def next_wait(config: AppConfig, left: int, now: datetime) -> timedelta:
    """Espera hasta la próxima pasada: la configurada, o más si la cuota no llega a fin de mes."""
    size = config.sources.oddspapi.tournaments_per_request
    groups = min(-(-len(config.scanner.leagues) // size), config.scanner.max_groups_per_scan)
    cost = REQUESTS_PER_GROUP * groups
    end = now.replace(day=monthrange(now.year, now.month)[1], hour=23, minute=59, second=59)
    scans = left // cost if cost else 0
    if scans == 0:
        return end - now + timedelta(minutes=1)
    return max(timedelta(minutes=config.scanner.interval_minutes), (end - now) / scans)


def last_runs(conn: sqlite3.Connection, limit: int = 20) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM scan_runs ORDER BY scan_id DESC LIMIT ?", (limit,)).fetchall()


def evaluations(conn: sqlite3.Connection, scan_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT e.*, th.canonical_name AS home, ta.canonical_name AS away FROM scan_evaluations e "
        "JOIN teams th ON th.team_id = e.home_team_id JOIN teams ta ON ta.team_id = e.away_team_id "
        "WHERE e.scan_id = ? ORDER BY e.ev_shrunk DESC", (scan_id,)).fetchall()


def upcoming_evaluations(conn: sqlite3.Connection, now: datetime) -> list[sqlite3.Row]:
    """Las cuotas de la pasada más reciente de CADA partido que aún no ha empezado."""
    return conn.execute(
        "SELECT e.*, c.code AS league, th.canonical_name AS home, ta.canonical_name AS away FROM "
        "scan_evaluations e JOIN (SELECT MAX(scan_id) AS scan_id, competition_id, match_date, home_team_id, "
        "away_team_id FROM scan_evaluations WHERE kickoff_utc > ? GROUP BY 2, 3, 4, 5) USING (scan_id, "
        "competition_id, match_date, home_team_id, away_team_id) JOIN competitions c USING (competition_id) "
        "JOIN teams th ON th.team_id = e.home_team_id JOIN teams ta ON ta.team_id = e.away_team_id "
        "ORDER BY e.ev DESC", (iso(now),)).fetchall()
