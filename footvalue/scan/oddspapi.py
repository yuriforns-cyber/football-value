"""Lectura de cuotas de Winamax España a través de OddsPapi (API v4, solo GET).

Winamax no ofrece una API pública, así que sus cuotas llegan por este intermediario.
Escrito a partir de la documentación (https://oddspapi-v4.mintlify.site, leída el
2026-12-25) y SIN una respuesta real delante: `make scan-setup` comprueba con tu clave
que lo que llega coincide. Ante un formato inesperado se lanza ParseError; nunca se adivina.

La clave viaja en la URL porque el proveedor no admite otra forma. Por eso ningún mensaje
de este módulo incluye la URL ni el texto original de un error de red.
"""

from __future__ import annotations

import gzip
import json
import logging
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlencode

import requests

from footvalue.ingest.clock import Clock, iso, parse_iso, utc_now
from footvalue.ingest.http import FetchError, HttpClient, RateLimiter
from footvalue.ingest.parsers.base import ParseError
from footvalue.models import derived
from footvalue.schemas.config import OddsPapiConfig

log = logging.getLogger(__name__)

SOURCE = "oddspapi"
SOCCER = 10
FREE_ENDPOINTS = frozenset({"account"})  # no gastan cuota, según su documentación
OUTCOMES = {"1": "home", "x": "draw", "2": "away", "over": "over", "under": "under"}
EXTRA_OUTCOMES = OUTCOMES | {"yes": "yes", "no": "no", "1x": "home_draw", "x1": "home_draw",
                             "12": "home_away", "2x": "draw_away", "x2": "draw_away"}


class QuotaExceeded(RuntimeError):
    """No quedan peticiones este mes."""


@dataclass(frozen=True)
class Price:
    odds: float
    changed_at: str | None


@dataclass(frozen=True)
class ProviderFixture:
    fixture_id: str
    tournament_id: int
    home_ref: str  # id del equipo en el proveedor
    away_ref: str
    home: str
    away: str
    start: datetime
    status: int
    prices: dict[tuple[str, float | None], dict[str, Price]]  # (mercado, línea) -> selección


class MonthlyBudget:
    """Peticiones gastadas en el mes natural (UTC), contadas en api_usage."""

    def __init__(self, conn: sqlite3.Connection, limit: int, clock: Clock = utc_now) -> None:
        self.conn, self.limit, self.clock = conn, limit, clock

    def used(self) -> int:
        month = f"{self.clock():%Y-%m}"
        return self.conn.execute("SELECT COALESCE(SUM(requests), 0) FROM api_usage WHERE source = ? "
                                 "AND substr(day, 1, 7) = ?", (SOURCE, month)).fetchone()[0]

    def left(self) -> int:
        return max(self.limit - self.used(), 0)

    def consume(self) -> None:
        self.conn.execute("INSERT INTO api_usage (source, day, requests) VALUES (?, ?, 1) "
                          "ON CONFLICT (source, day) DO UPDATE SET requests = requests + 1",
                          (SOURCE, f"{self.clock():%Y-%m-%d}"))


class OddsPapi:
    def __init__(self, conn: sqlite3.Connection, cfg: OddsPapiConfig, key: str, client: HttpClient,
                 data_dir: Path, *, timeout: float, clock: Clock = utc_now,
                 limiter: RateLimiter | None = None) -> None:
        self.cfg, self._key, self.client, self.clock = cfg, key, client, clock
        self.cache_dir = data_dir / "providers" / SOURCE
        self.budget = MonthlyBudget(conn, cfg.monthly_request_limit, clock)
        self.limiter = limiter or RateLimiter(cfg.rate_limit_seconds)
        self.timeout = timeout
        self.requests = 0
        # En nivel DEBUG, urllib3 escribiría en el log la dirección completa, con la clave.
        logging.getLogger("urllib3").setLevel(logging.INFO)

    # -------------------------------------------------------------- red
    def _get(self, endpoint: str, **params):
        """JSON de un endpoint. Un fallo no se reintenta: también gasta cuota."""
        free = endpoint in FREE_ENDPOINTS
        if not free and not self.budget.left():
            raise QuotaExceeded(f"agotadas las {self.cfg.monthly_request_limit} peticiones del mes")
        self.limiter.wait()
        if not free:
            self.budget.consume()
            self.requests += 1
        url = f"{self.cfg.base_url}/{endpoint}?{urlencode({**params, 'apiKey': self._key})}"
        try:
            resp = self.client.get(url, headers=None, timeout=self.timeout)
        except (FetchError, requests.RequestException):
            # `from None`: el error original de red lleva la URL completa, con la clave.
            raise FetchError(f"OddsPapi ({endpoint}): no se ha podido conectar",
                             permanent=False) from None
        try:
            doc = json.loads(resp.content)
        except ValueError:
            doc = None
        if not 200 <= resp.status < 300:
            error = doc.get("error") if isinstance(doc, dict) else None
            code = error.get("code") if isinstance(error, dict) else None
            detail = f" {code}" if isinstance(code, str) and code.replace("_", "").isalnum() else ""
            if code == "REQUEST_LIMIT_EXCEEDED":
                raise QuotaExceeded("el proveedor dice que se ha agotado la cuota del mes")
            raise FetchError(f"OddsPapi ({endpoint}): HTTP {resp.status}{detail}",
                             permanent=resp.status in (400, 401, 403, 404), http_status=resp.status)
        if doc is None:
            raise ParseError(f"OddsPapi ({endpoint}): la respuesta no es JSON")
        return doc

    # -------------------------------------------------------------- catálogos
    def _cached(self, endpoint: str, kind: type, **params):
        """Los catálogos cambian poco: se guardan en disco para no gastar cuota."""
        path = self.cache_dir / f"{endpoint}.json"
        if path.exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            if self.clock() - parse_iso(saved["fetched_at"]) < timedelta(days=self.cfg.catalog_ttl_days):
                return saved["data"]
        data = _need(self._get(endpoint, **params), kind, endpoint)  # lo inesperado no se guarda
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"fetched_at": iso(self.clock()), "data": data}, ensure_ascii=False),
                        encoding="utf-8")
        return data

    def account(self) -> dict:
        return _need(self._get("account"), dict, "account")

    def tournaments(self) -> tuple[dict[str, int], list[str]]:
        """(liga -> id comprobado, problemas). El id de config solo se usa si el proveedor
        dice que tiene el nombre y el país esperados."""
        rows = {r.get("tournamentId"): r for r in
                self._cached("tournaments", list, sportId=SOCCER)
                if isinstance(r, dict)}
        good, issues = {}, []
        for league, want in self.cfg.tournaments.items():
            row = rows.get(want.id)
            if row is None:
                issues.append(f"{league}: el proveedor no tiene el torneo {want.id}")
            elif (row.get("categorySlug"), row.get("tournamentName")) != (want.category, want.name):
                issues.append(f"{league}: el torneo {want.id} es «{row.get('tournamentName')}» "
                              f"({row.get('categorySlug')}), y se esperaba «{want.name}» ({want.category})")
            else:
                good[league] = want.id
        return good, issues

    def candidates(self, category: str) -> list[tuple[int, str]]:
        """Torneos de un país, para completar la config."""
        return [(r["tournamentId"], str(r.get("tournamentName")))
                for r in self._cached("tournaments", list, sportId=SOCCER) if r.get("categorySlug") == category]

    def markets(self, wanted: dict[tuple[str, float | None], str]) -> dict[str, tuple]:
        """id de mercado -> (mercado, línea, {id de resultado: selección}).
        `wanted`: (mercado nuestro, línea) -> marketType del proveedor."""
        rows = self._cached("markets", list)
        out: dict[str, tuple] = {}
        for (market, line), kind in wanted.items():
            sels = {"home", "draw", "away"} if line is None else {"over", "under"}
            hits = []
            for r in rows:
                if (r.get("sportId") != SOCCER or r.get("marketType") != kind or r.get("playerProp")
                        or r.get("period") != "fulltime" or float(r.get("handicap") or 0) != (line or 0.0)):
                    continue
                outcomes = {str(o["outcomeId"]): OUTCOMES.get(str(o["outcomeName"]).strip().lower())
                            for o in r.get("outcomes", [])}
                if set(outcomes.values()) == sels and len(outcomes) == len(sels):
                    hits.append((str(r["marketId"]), outcomes))
            if len(hits) > 1:  # dos mercados con la misma descripción: no se elige a ciegas
                raise ParseError(f"OddsPapi: {len(hits)} mercados posibles para {market} {line}")
            for market_id, outcomes in hits:
                out[market_id] = (market, line, outcomes)
        return out

    def extra_markets(self, types: dict[str, str], informative: dict[str, str]) -> dict[str, tuple]:
        """Como `markets`, para los mercados derivados: todas sus líneas enteras y medias."""
        wanted = types | informative
        found: dict[tuple, list] = {}
        for r in self._cached("markets", list):
            if r.get("sportId") != SOCCER or r.get("playerProp") or r.get("period") != "fulltime":
                continue
            for market, kind in wanted.items():
                if r.get("marketType") != kind:
                    continue
                spec = derived.MARKETS.get(market)
                sels = spec.selections if spec else ("over", "under")
                line = float(r.get("handicap") or 0) if spec is None or spec.lined else None
                if line is not None and (not derived.valid_line(line)
                                         or (market, line) == ("goals_lines", 2.5)):
                    continue  # el más/menos de 2,5 es del escáner principal
                outcomes = {str(o["outcomeId"]): EXTRA_OUTCOMES.get(str(o["outcomeName"]).strip().lower())
                            for o in r.get("outcomes", [])}
                if set(outcomes.values()) == set(sels) and len(outcomes) == len(sels):
                    found.setdefault((market, line), []).append((str(r["marketId"]), outcomes))
        # Dos mercados con la misma descripción: no se elige a ciegas, se deja fuera.
        return {hits[0][0]: (*key, hits[0][1]) for key, hits in found.items() if len(hits) == 1}

    # -------------------------------------------------------------- cuotas
    def odds(self, slug: str, tournament_ids: list[int], markets: dict[str, tuple]
             ) -> tuple[list[ProviderFixture], int]:
        """(partidos con las cuotas utilizables de una casa, partidos ilegibles). 1 petición."""
        if len(tournament_ids) > self.cfg.tournaments_per_request:
            raise ValueError("demasiados torneos en una petición")
        doc = self._get("odds-by-tournaments", bookmaker=slug,
                        tournamentIds=",".join(map(str, tournament_ids)))
        self._keep_raw(slug, doc)
        names = self._cached("participants", dict, sportId=SOCCER)
        good, bad = [], 0
        for fx in _fixtures(doc):
            try:
                good.append(parse_fixture(fx, slug, markets, names))
            except ParseError as exc:
                bad += 1
                log.warning("%s", exc)
        if bad and not good:
            raise ParseError("OddsPapi (odds-by-tournaments): ningún partido se puede leer")
        return good, bad

    def _keep_raw(self, slug: str, doc) -> None:
        """La respuesta original, comprimida, por si hay que volver a leerla."""
        now = self.clock()
        folder = self.cache_dir / "raw" / f"{now:%Y-%m-%d}"
        folder.mkdir(parents=True, exist_ok=True)
        name = f"{now:%H%M%S}_{self.requests:03d}_{''.join(c if c.isalnum() else '-' for c in slug)}"
        (folder / f"{name}.json.gz").write_bytes(gzip.compress(json.dumps(doc).encode("utf-8")))


def _need(doc, kind: type, what: str):
    if not isinstance(doc, kind):
        raise ParseError(f"OddsPapi ({what}): formato inesperado")
    return doc


def _fixtures(doc) -> Iterator[dict]:
    """La documentación no deja claro si llega una lista, un objeto con «fixtures» o un solo
    partido. Se admiten las tres formas; cualquier otra es un error."""
    if isinstance(doc, dict) and "fixtureId" in doc:
        doc = [doc]
    elif isinstance(doc, dict) and "fixtures" in doc:
        doc = doc["fixtures"]
    if isinstance(doc, dict):
        doc = list(doc.values())
    if not isinstance(doc, list) or any(not isinstance(f, dict) or "fixtureId" not in f for f in doc):
        raise ParseError("OddsPapi (odds-by-tournaments): formato inesperado")
    yield from doc


def parse_fixture(fx: dict, slug: str, markets: dict[str, tuple], names: dict) -> ProviderFixture:
    try:
        refs = [str(fx[k]) for k in ("participant1Id", "participant2Id")]
        home, away = (names[r] for r in refs)
        start = datetime.fromisoformat(str(fx["startTime"]).replace("Z", "+00:00"))
        if start.tzinfo is None:
            raise ValueError("hora sin zona")
        book = (fx.get("bookmakerOdds") or {}).get(slug) or {}
        prices: dict = {}
        if book.get("bookmakerIsActive") is True and not book.get("suspended"):
            for market_id, raw in (book.get("markets") or {}).items():
                known = markets.get(str(market_id))
                if known is None or raw.get("marketActive") is not True:
                    continue
                market, line, outcomes = known
                found = {}
                for outcome_id, selection in outcomes.items():
                    p = raw.get("outcomes", {}).get(outcome_id, {}).get("players", {}).get("0", {})
                    if p.get("active") is True and float(p.get("price") or 0) > 1:
                        found[selection] = Price(float(p["price"]),
                                                 p.get("bookmakerChangedAt") or p.get("changedAt"))
                if found:
                    prices[market, line] = found
        return ProviderFixture(str(fx["fixtureId"]), int(fx["tournamentId"]), *refs, str(home),
                               str(away), start, int(fx["statusId"]), prices)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ParseError(f"OddsPapi: partido con formato inesperado ({type(exc).__name__}: {exc})") from exc


