"""Orquestación de `make ingest`.

Orden: football-data (crea equipos y partidos) -> Understat -> API-Football.
Para cada fuente: reanudar cola -> planificar -> descargar -> registrar CSV
manuales -> parsear crudo pendiente. Si una fuente automática cae, se registra
en el log y se sigue con su fallback manual (data/manual/<fuente>/).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from footvalue.ingest import sources, writer
from footvalue.ingest.clock import Clock, iso, parse_iso, utc_now
from footvalue.ingest.entities import EntityResolver
from footvalue.ingest.fetch import DailyBudget, FetchOutcome, SourceFetcher
from footvalue.ingest.http import FetchError, HttpClient, RateLimiter
from footvalue.ingest.jobs import JobQueue
from footvalue.ingest.parsers import dispatch
from footvalue.ingest.parsers.base import LoadContext, LoadStats, ParseError
from footvalue.ingest.raw_store import RawStore
from footvalue.schemas.config import AppConfig, LeagueConfig
from footvalue.settings import get_secret

log = logging.getLogger(__name__)

SOURCES = ("football_data", "understat", "api_football")
MANUAL_TARGETS = SOURCES


@dataclass
class SourceReport:
    source: str
    fetched: int = 0
    fetch_failed: int = 0
    down: bool = False
    skipped: str | None = None
    budget_exhausted: bool = False
    files_parsed: int = 0
    files_error: int = 0
    manual_files: int = 0
    stats: Counter = field(default_factory=Counter)


@dataclass
class IngestReport:
    sources: dict[str, SourceReport] = field(default_factory=dict)
    pending_review: int = 0
    table_counts: dict[str, int] = field(default_factory=dict)


class IngestPipeline:
    def __init__(self, config: AppConfig, conn: sqlite3.Connection, *,
                 client_factory: Callable[[str], HttpClient], base_dir: Path | None = None,
                 clock: Clock = utc_now, sleep: Callable[[float], None] = time.sleep,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self.config = config
        self.conn = conn
        self.client_factory = client_factory
        self.base = base_dir or Path.cwd()
        self.clock = clock
        self.sleep = sleep
        self.monotonic = monotonic
        raw_dir = config.paths.raw_dir
        self.store = RawStore(conn, raw_dir if raw_dir.is_absolute() else self.base / raw_dir, clock)
        self.queue = JobQueue(conn, clock)
        self.resolver = EntityResolver(conn, config.entity_matching, clock)
        self.competition_ids: dict[str, int] = {}

    # ------------------------------------------------------------ API pública
    def run(self, sources_: list[str] | None = None, leagues: list[str] | None = None,
            seasons: list[str] | None = None, retry_permanent: bool = False) -> IngestReport:
        selected_sources = sources_ or list(SOURCES)
        lgs = [lg for lg in self.config.enabled_leagues if not leagues or lg.code in leagues]
        sns = [s for s in self.config.seasons.as_list() if not seasons or s in seasons]
        self.competition_ids = writer.sync_competitions(self.conn, self.config.leagues)
        log.info("Ingesta: %d ligas, %d temporadas, fuentes %s", len(lgs), len(sns),
                 ", ".join(selected_sources))
        report = IngestReport()
        if retry_permanent:
            for name in selected_sources:
                self.queue.retry_permanent(name)
        steps = {"football_data": self._football_data, "understat": self._understat,
                 "api_football": self._api_football}
        for name in SOURCES:
            if name not in selected_sources:
                continue
            rep = SourceReport(name)
            report.sources[name] = rep
            src_cfg = getattr(self.config.sources, name)
            if not src_cfg.enabled:
                rep.skipped = "desactivada en config.yaml"
                log.info("[%s] Fuente desactivada en config.yaml", name)
            else:
                steps[name](rep, lgs, sns)
            if rep.down or rep.skipped:
                log.warning("[%s] Fuente automática no disponible (%s): se continúa con el "
                            "fallback manual en %s/%s/", name, rep.skipped or "caída",
                            self.config.paths.manual_dir, name)
            self._manual(rep, name)
        report.pending_review = self.conn.execute(
            "SELECT COUNT(*) FROM entity_map WHERE status = 'pending_review'").fetchone()[0]
        report.table_counts = table_counts(self.conn)
        self._log_summary(report)
        return report

    def reparse(self, source: str | None = None) -> int:
        sql = "UPDATE raw_files SET parse_status = 'pending'"
        params: tuple = ()
        if source:
            sql += " WHERE source = ? OR (source = 'manual' AND json_extract(context_json, '$.target') = ?)"
            params = (source, source)
        n = self.conn.execute(sql, params).rowcount
        log.info("%d ficheros de crudo marcados para volver a parsear", n)
        return n

    # ------------------------------------------------------------ fuentes
    def _fetcher(self, source: str, **kwargs) -> SourceFetcher:
        http = self.config.http
        src_cfg = getattr(self.config.sources, source)
        interval = src_cfg.rate_limit_seconds or http.default_rate_limit_seconds
        return SourceFetcher(
            source=source, client=self.client_factory(source),
            limiter=RateLimiter(interval, clock=self.monotonic, sleep=self.sleep),
            queue=self.queue, store=self.store, retry=http.retry,
            breaker_threshold=http.circuit_breaker_failures, timeout=http.timeout_seconds,
            sleep=self.sleep, **kwargs)

    def _enqueue(self, specs, refresh_hours: float) -> Counter:
        counts: Counter = Counter()
        for spec in specs:
            counts[self.queue.enqueue(spec, timedelta(hours=refresh_hours))] += 1
        return counts

    def _apply(self, rep: SourceReport, outcome: FetchOutcome) -> None:
        rep.fetched += outcome.done
        rep.fetch_failed += outcome.failed
        rep.down = rep.down or outcome.source_down
        rep.budget_exhausted = rep.budget_exhausted or outcome.budget_exhausted

    def _football_data(self, rep: SourceReport, leagues: list[LeagueConfig],
                       seasons: list[str]) -> None:
        cfg = self.config.sources.football_data
        self.queue.recover("football_data")
        planned = self._enqueue(sources.plan_football_data(self.config, leagues, seasons,
                                                           self.clock().date()),
                                cfg.refresh_after_hours)
        log.info("[football_data] Trabajos: %s", dict(planned))
        fetcher = self._fetcher("football_data", validate=sources.validate_football_data)
        self._apply(rep, fetcher.run(self.queue.pending("football_data")))
        self._parse(rep, "football_data")

    def _understat(self, rep: SourceReport, leagues: list[LeagueConfig],
                   seasons: list[str]) -> None:
        cfg = self.config.sources.understat
        if not any(lg.understat_code for lg in leagues):
            rep.skipped = "ninguna liga seleccionada tiene understat_code"
            return
        self.queue.recover("understat")
        fetcher = self._fetcher("understat", headers=cfg.request_headers,
                                validate=sources.make_understat_validator(cfg.unavailable_markers))
        if not self._understat_warmup(fetcher):
            rep.down = True
            return
        self._enqueue(sources.plan_understat_leagues(self.config, leagues, seasons,
                                                     self.clock().date()), cfg.cache_ttl_hours)
        self._apply(rep, fetcher.run(self.queue.pending("understat", key_prefix="league/")))
        self._parse(rep, "understat")
        if rep.down:
            return
        planned = self._enqueue(sources.plan_understat_matches(self.config, self.conn),
                                cfg.cache_ttl_hours)
        batch = self.queue.pending("understat", limit=cfg.max_match_pages_per_run,
                                   key_prefix="match/")
        log.info("[understat] Páginas de partido: %d nuevas en cola; esta ejecución descarga %d",
                 planned["new"], len(batch))
        self._apply(rep, fetcher.run(batch))
        self._parse(rep, "understat")

    def _understat_warmup(self, fetcher: SourceFetcher) -> bool:
        cfg = self.config.sources.understat
        url = cfg.base_url.rstrip("/") + cfg.warmup_path
        try:
            fetcher.limiter.wait()
            resp = fetcher.client.get(url, headers=None, timeout=self.config.http.timeout_seconds)
        except FetchError as exc:
            log.error("[understat] No responde (%s)", exc)
            return False
        if resp.status >= 400 or sources.understat_unavailable(resp.content,
                                                               cfg.unavailable_markers):
            log.error("[understat] Devuelve página de mantenimiento o error (HTTP %d)", resp.status)
            return False
        return True

    def _api_football(self, rep: SourceReport, leagues: list[LeagueConfig],
                      seasons: list[str]) -> None:
        cfg = self.config.sources.api_football
        key = get_secret(cfg.api_key_env, required=False)
        if key is None:
            rep.skipped = f"{cfg.api_key_env} no definida en .env"
            return
        with_id = [lg for lg in leagues if lg.api_football_id is not None]
        missing = [lg.code for lg in leagues if lg.api_football_id is None]
        if missing:
            log.warning("[api_football] Sin api_football_id en config.yaml: %s "
                        "(usa `make api-football-leagues`)", ", ".join(missing))
        if not with_id:
            rep.skipped = "ninguna liga tiene api_football_id"
            return
        self.queue.recover("api_football")
        today = self.clock().date()
        self._enqueue(sources.plan_api_football(self.config, with_id, seasons, today, self.conn),
                      cfg.refresh_after_hours)
        budget = DailyBudget(self.conn, "api_football", cfg.daily_request_limit, self.clock)
        log.info("[api_football] Consumo hoy: %d/%d peticiones", budget.used(),
                 cfg.daily_request_limit)
        fetcher = self._fetcher("api_football", headers={cfg.api_key_header: key},
                                validate=sources.validate_api_football, budget=budget)
        outcome = fetcher.run(self.queue.pending("api_football"))
        self._apply(rep, outcome)
        self._enqueue_extra_pages(outcome, cfg.refresh_after_hours)
        self._parse(rep, "api_football")
        if not (rep.down or rep.budget_exhausted) and cfg.card_events_per_run > 0:
            self._enqueue(sources.plan_api_football_card_events(self.config, self.conn, with_id), 0)
            batch = self.queue.pending("api_football", limit=cfg.card_events_per_run,
                                       key_prefix="events/")
            if batch:
                log.info("[api_football] Eventos de tarjetas (ligas británicas con roja): %d", len(batch))
                self._apply(rep, fetcher.run(batch))
                self._parse(rep, "api_football")
        if not (rep.down or rep.budget_exhausted):  # alineaciones de partidos recién enlazados
            self._enqueue(sources.plan_api_football_lineups(self.config, self.conn, today),
                          cfg.refresh_after_hours)
            self._apply(rep, fetcher.run(self.queue.pending("api_football",
                                                            key_prefix="lineups/")))
            self._parse(rep, "api_football")

    def _enqueue_extra_pages(self, outcome: FetchOutcome, refresh_hours: float) -> None:
        from footvalue.ingest.jobs import JobSpec

        for art in outcome.artifacts:
            row = self.conn.execute("SELECT context_json, url FROM raw_files WHERE raw_file_id = ?",
                                    (art.raw_file_id,)).fetchone()
            ctx = json.loads(row["context_json"])
            if ctx.get("kind") != "af_injuries" or ctx.get("page", 1) != 1:
                continue
            total = sources.api_football_extra_pages(self.store.read(art.path))
            for page in range(2, total + 1):
                self.queue.enqueue(JobSpec(
                    source="api_football",
                    job_key=f"injuries/{ctx['league']}/{ctx['season']}/p{page}",
                    url=f"{row['url']}&page={page}",
                    raw_name=f"injuries_{ctx['league']}_{ctx['season']}_p{page}", raw_ext="json",
                    context={**ctx, "page": page}), timedelta(hours=refresh_hours))

    # ------------------------------------------------------------ manual
    def _manual(self, rep: SourceReport, target: str) -> None:
        if not self.config.sources.manual.enabled:
            return
        manual_dir = self.config.paths.manual_dir
        folder = (manual_dir if manual_dir.is_absolute() else self.base / manual_dir) / target
        files = sorted(folder.glob("*.csv")) if folder.exists() else []
        for path in files:
            art = self.store.save(
                source="manual", name=f"{target}__{path.stem}", ext="csv",
                content=path.read_bytes(), url=path.resolve().as_uri(), http_status=None,
                content_type="text/csv", context={"kind": "manual", "target": target,
                                                  "stem": path.stem})
            rep.manual_files += int(art.is_new)
        if files:
            log.info("[%s] Fallback manual: %d CSV en %s (%d nuevos o modificados)", target,
                     len(files), folder, rep.manual_files)
        self._parse(rep, target, manual=True)

    # ------------------------------------------------------------ parseo
    def _parse(self, rep: SourceReport, source: str, *, manual: bool = False) -> None:
        if manual:
            rows = self.conn.execute(
                "SELECT * FROM raw_files WHERE source = 'manual' AND parse_status = 'pending' "
                "AND json_extract(context_json, '$.target') = ? ORDER BY fetched_at, raw_file_id",
                (source,)).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM raw_files WHERE source = ? AND parse_status = 'pending' "
                "ORDER BY fetched_at, raw_file_id", (source,)).fetchall()
        for row in rows:
            self._parse_file(rep, row)

    def _parse_file(self, rep: SourceReport, row: sqlite3.Row) -> None:
        context = json.loads(row["context_json"])
        label = "manual" if row["source"] == "manual" else row["source"]
        ctx = LoadContext(self.conn, self.config, self.resolver, label,
                          parse_iso(row["fetched_at"]), self.competition_ids)
        content = self.store.read(row["path"], row["sha256"])
        self.resolver.pending_seen = 0
        self.conn.execute("BEGIN")
        try:
            stats, version = dispatch(row["source"], context, content, ctx)
            self.conn.execute(
                "UPDATE raw_files SET parse_status = 'parsed', parser_version = ?, parsed_at = ?, "
                "parse_error = NULL, pending_entities = ? WHERE raw_file_id = ?",
                (version, iso(self.clock()), stats.counts["rows_pending_entity"], row["raw_file_id"]))
            self.conn.execute("COMMIT")
        except (ParseError, ValueError, KeyError, TypeError) as exc:
            self.conn.execute("ROLLBACK")
            self.conn.execute(
                "UPDATE raw_files SET parse_status = 'error', parse_error = ?, parsed_at = ? "
                "WHERE raw_file_id = ?", (f"{type(exc).__name__}: {exc}"[:2000],
                                          iso(self.clock()), row["raw_file_id"]))
            rep.files_error += 1
            log.error("Error al parsear %s: %s", row["path"], exc)
            return
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        rep.files_parsed += 1
        rep.stats.update(stats.counts)
        _log_file(row["path"], stats)

    # ------------------------------------------------------------ resumen
    def _log_summary(self, report: IngestReport) -> None:
        log.info("===== Resumen de ingesta =====")
        for rep in report.sources.values():
            state = ("CAÍDA" if rep.down else f"omitida ({rep.skipped})" if rep.skipped
                     else "límite diario" if rep.budget_exhausted else "ok")
            log.info("[%s] %s | descargados %d, fallidos %d | parseados %d, con error %d | "
                     "manuales nuevos %d | partidos nuevos %d, cuotas nuevas %d, pendientes de "
                     "entidad %d", rep.source, state, rep.fetched, rep.fetch_failed,
                     rep.files_parsed, rep.files_error, rep.manual_files,
                     rep.stats["matches_new"], rep.stats["odds_new"],
                     rep.stats["rows_pending_entity"])
        log.info("Tablas: %s", report.table_counts)
        if report.pending_review:
            log.warning("%d entidades en la cola de revisión manual (`make review`)",
                        report.pending_review)


def _log_file(path: str, stats: LoadStats) -> None:
    c = stats.counts
    log.info("Parseado %s: filas %d, partidos nuevos %d, cuotas nuevas %d, pendientes %d, "
             "incidencias %d", path, c["rows"], c["matches_new"], c["odds_new"],
             c["rows_pending_entity"], c["issues"])
    for issue in stats.issues[:3]:
        log.debug("  incidencia: %s", issue)


COUNTED_TABLES = ("competitions", "teams", "players", "referees", "matches", "match_stats",
                  "match_referees", "shots", "player_match_stats", "lineups",
                  "injuries_suspensions", "odds_snapshots", "entity_map", "raw_files",
                  "ingest_jobs")


def table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in COUNTED_TABLES}
