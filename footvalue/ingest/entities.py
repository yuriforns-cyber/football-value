"""Resolución de entidades: (fuente, nombre externo) -> id interno vía entity_map.

Ningún parser corrige nombres a mano: todo pasa por aquí. Métodos, en orden:
  1. entity_map ya resuelto (auto/confirmed). Pendiente o rechazado = sin id.
  2. exact:    nombre normalizado idéntico a un nombre conocido.
  3. fixtures: (solo equipos/árbitros de fuentes secundarias) el mismo partido en
               football-data, con fecha ± tolerancia y rival ya resuelto, vota.
  4. fuzzy:    rapidfuzz >= auto_accept_score -> auto; >= review_min_score -> cola.
  5. created:  solo fuentes "creadoras" (football-data para equipos y árbitros;
               cualquier fuente para jugadores sin candidato parecido).
"""

from __future__ import annotations

import logging
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta

from rapidfuzz import fuzz

from footvalue.ingest.clock import Clock, iso, utc_now
from footvalue.schemas.config import EntityMatchingConfig

log = logging.getLogger(__name__)

RESOLVED = ("auto", "confirmed")


def normalize_name(name: str, strip_tokens: Iterable[str] = ()) -> str:
    text = unicodedata.normalize("NFKD", name)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    stripped = [t for t in text.split() if t not in set(strip_tokens)]
    return " ".join(stripped) or text


def external_key(*, external_id: str | int | None = None, context: str = "",
                 name: str = "") -> str:
    if external_id is not None and str(external_id) != "":
        return f"id:{external_id}"
    return f"name:{context}|{name}"


@dataclass(frozen=True)
class FixtureRef:
    """Un partido visto en una fuente secundaria, con sus claves de equipo."""

    match_date: date
    home_key: str
    home_name: str
    away_key: str
    away_name: str


class EntityResolver:
    def __init__(self, conn: sqlite3.Connection, cfg: EntityMatchingConfig,
                 clock: Clock = utc_now) -> None:
        self.conn = conn
        self.cfg = cfg
        self.clock = clock
        self.pending_seen = 0  # entidades sin resolver encontradas desde el último reset

    # ------------------------------------------------------------ entity_map
    def norm(self, name: str) -> str:
        return normalize_name(name, self.cfg.strip_tokens)

    def lookup(self, source: str, entity_type: str, key: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM entity_map WHERE source = ? AND entity_type = ? AND external_key = ?",
            (source, entity_type, key),
        ).fetchone()

    def _known(self, source: str, entity_type: str, key: str) -> tuple[bool, int | None]:
        """(existe_fila, id). Fila pendiente/rechazada -> (True, None)."""
        row = self.lookup(source, entity_type, key)
        if row is None:
            return False, None
        if row["status"] in RESOLVED:
            return True, row["internal_id"]
        self.pending_seen += 1
        return True, None

    def record(self, *, source: str, entity_type: str, key: str, name: str,
               external_id: str | int | None, internal_id: int | None, status: str,
               method: str | None, score: float | None, suggested_id: int | None = None) -> None:
        if status == "pending_review":
            self.pending_seen += 1
            log.warning("[%s] %s '%s' enviado a revisión manual (mejor candidato: %s, score %s)",
                        source, entity_type, name, suggested_id,
                        None if score is None else round(score, 1))
        self.conn.execute(
            "INSERT INTO entity_map (source, entity_type, external_key, external_name, external_id, "
            "internal_id, suggested_id, match_score, match_method, status, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT (source, entity_type, external_key) DO UPDATE SET "
            "internal_id = excluded.internal_id, suggested_id = excluded.suggested_id, "
            "match_score = excluded.match_score, match_method = excluded.match_method, "
            "status = excluded.status "
            "WHERE entity_map.status = 'pending_review' AND excluded.status IN ('auto','pending_review')",
            (source, entity_type, key, name, None if external_id is None else str(external_id),
             internal_id, suggested_id, score, method, status, iso(self.clock())),
        )

    # ------------------------------------------------------------ candidatos
    def _names_by_id(self, entity_type: str, ids_sql: str, params: tuple) -> dict[int, set[str]]:
        table, id_col = {"team": ("teams", "team_id"), "referee": ("referees", "referee_id"),
                         "player": ("players", "player_id")}[entity_type]
        names: dict[int, set[str]] = defaultdict(set)
        for r in self.conn.execute(
            f"SELECT {id_col} AS id, canonical_name FROM {table} WHERE {id_col} IN ({ids_sql})",
            params,
        ):
            names[r["id"]].add(self.norm(r["canonical_name"]))
        for r in self.conn.execute(
            f"SELECT internal_id AS id, external_name FROM entity_map WHERE entity_type = ? "
            f"AND status IN ('auto','confirmed') AND internal_id IN ({ids_sql})",
            (entity_type, *params),
        ):
            names[r["id"]].add(self.norm(r["external_name"]))
        return names

    def _team_candidates(self, country: str | None = None,
                         competition_id: int | None = None) -> dict[int, set[str]]:
        if competition_id is not None:
            ids_sql = ("SELECT home_team_id FROM matches WHERE competition_id = ? "
                       "UNION SELECT away_team_id FROM matches WHERE competition_id = ?")
            return self._names_by_id("team", ids_sql, (competition_id, competition_id))
        return self._names_by_id("team", "SELECT team_id FROM teams WHERE country IS ?",
                                 (country,))

    def _exact(self, name: str, candidates: dict[int, set[str]]) -> int | None:
        target = self.norm(name)
        hits = [i for i, names in candidates.items() if target in names]
        return hits[0] if len(hits) == 1 else None

    def _fuzzy(self, name: str, candidates: dict[int, set[str]],
               exclude: set[int] = frozenset()) -> tuple[int | None, float]:
        target = self.norm(name)
        best_id, best = None, 0.0
        for cid, names in candidates.items():
            if cid in exclude:
                continue
            score = max((fuzz.WRatio(target, n) for n in names), default=0.0)
            if score > best:
                best_id, best = cid, score
        return best_id, best

    # ------------------------------------------------------------ creación
    def _create(self, table: str, id_col: str, name: str, extra: dict) -> int:
        canonical = name
        exists = self.conn.execute(f"SELECT 1 FROM {table} WHERE canonical_name = ?", (canonical,))
        if table != "players" and exists.fetchone():
            suffix = extra.get("country") or "dup"
            canonical = f"{name} ({suffix})"
        cols = {"canonical_name": canonical, "created_at": iso(self.clock()), **extra}
        cur = self.conn.execute(
            f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
            tuple(cols.values()),
        )
        log.info("Nueva entidad en %s: '%s' (id %d)", table, canonical, cur.lastrowid)
        return cur.lastrowid

    # ------------------------------------------------------------ equipos
    def resolve_team_primary(self, source: str, name: str, country: str) -> int | None:
        """Fuente creadora de equipos (football-data o CSV manual en su formato).

        Solo coincidencia exacta o creación: con nombres abreviados ('Man City' /
        'Man United') el fuzzy confunde equipos distintos. Si el nuevo nombre se
        parece a uno existente se avisa de posible duplicado (revisable con
        `make review`), sin bloquear la carga.
        """
        key = external_key(context=country, name=name)
        exists, internal = self._known(source, "team", key)
        if exists:
            return internal
        candidates = self._team_candidates(country=country)
        found = self._exact(name, candidates)
        if found is not None:
            self.record(source=source, entity_type="team", key=key, name=name, external_id=None,
                        internal_id=found, status="auto", method="exact", score=100.0)
            return found
        best_id, score = self._fuzzy(name, candidates)
        team_id = self._create("teams", "team_id", name, {"country": country})
        if score >= self.cfg.auto_accept_score:
            log.warning("[%s] equipo '%s' creado, pero se parece a id %s (score %.0f): posible "
                        "duplicado", source, name, best_id, score)
        self.record(source=source, entity_type="team", key=key, name=name, external_id=None,
                    internal_id=team_id, status="auto", method="created", score=None,
                    suggested_id=best_id if score >= self.cfg.review_min_score else None)
        return team_id

    def resolve_teams_by_fixtures(self, source: str, competition_id: int,
                                  fixtures: list[FixtureRef]) -> dict[str, int | None]:
        """Fuente secundaria: resuelve equipos usando el calendario ya cargado."""
        names: dict[str, str] = {}
        for fx in fixtures:
            names.setdefault(fx.home_key, fx.home_name)
            names.setdefault(fx.away_key, fx.away_name)
        resolved: dict[str, int] = {}
        blocked: set[str] = set()
        for key in names:
            exists, internal = self._known(source, "team", key)
            if internal is not None:
                resolved[key] = internal
            elif exists:
                blocked.add(key)

        candidates = self._team_candidates(competition_id=competition_id)
        for key, name in names.items():
            if key in resolved or key in blocked:
                continue
            found = self._exact(name, candidates)
            if found is not None and found not in resolved.values():
                resolved[key] = found
                self.record(source=source, entity_type="team", key=key, name=name,
                            external_id=_id_of(key), internal_id=found, status="auto",
                            method="exact", score=100.0)

        # Voto por calendario. Para cada partido del nombre sin resolver, candidatos =
        # equipos que jugaron en el mismo lado (local/visitante) en fecha ± tolerancia;
        # si el rival ya está resuelto, solo el de ese partido concreto. El equipo
        # correcto aparece en (casi) todos sus partidos; otro equipo no.
        by_date = self._matches_by_date(competition_id)
        tol = self.cfg.fixture_date_tolerance_days
        changed = True
        while changed:
            changed = False
            claimed = set(resolved.values())
            for key in names:
                if key in resolved or key in blocked:
                    continue
                votes: Counter = Counter()
                n_fixtures = 0
                for fx in fixtures:
                    if key not in (fx.home_key, fx.away_key):
                        continue
                    side = "home" if key == fx.home_key else "away"
                    opp_id = resolved.get(fx.away_key if side == "home" else fx.home_key)
                    n_fixtures += 1
                    cands = set()
                    for delta in range(-tol, tol + 1):
                        for home_id, away_id in by_date.get(fx.match_date + timedelta(days=delta), []):
                            mine, theirs = (home_id, away_id) if side == "home" else (away_id, home_id)
                            if opp_id is None or theirs == opp_id:
                                cands.add(mine)
                    votes.update(cands - claimed)
                if not votes:
                    continue
                ranked = votes.most_common(2)
                top_id, top_n = ranked[0]
                runner_up = ranked[1][1] if len(ranked) > 1 else 0
                share = top_n / n_fixtures
                if (top_n >= min(self.cfg.fixture_min_votes, n_fixtures) and top_n > runner_up
                        and share >= self.cfg.fixture_min_share):
                    resolved[key] = top_id
                    claimed.add(top_id)
                    changed = True
                    self.record(source=source, entity_type="team", key=key, name=names[key],
                                external_id=_id_of(key), internal_id=top_id, status="auto",
                                method="fixtures", score=round(100 * share, 1))

        for key, name in names.items():
            if key in resolved or key in blocked:
                continue
            best_id, score = self._fuzzy(name, candidates, exclude=set(resolved.values()))
            if score >= self.cfg.auto_accept_score:
                resolved[key] = best_id
                self.record(source=source, entity_type="team", key=key, name=name,
                            external_id=_id_of(key), internal_id=best_id, status="auto",
                            method="fuzzy", score=score)
            else:
                self.record(source=source, entity_type="team", key=key, name=name,
                            external_id=_id_of(key), internal_id=None, status="pending_review",
                            method="fuzzy", score=score or None,
                            suggested_id=best_id if score >= self.cfg.review_min_score else None)
        return {key: resolved.get(key) for key in names}

    def resolve_team_secondary(self, source: str, name: str, key: str,
                               competition_id: int) -> int | None:
        """Equipo sin calendario (p. ej. lesiones manuales): exacto o fuzzy; nunca crea."""
        candidates = self._team_candidates(competition_id=competition_id)
        found = self._exact(name, candidates)
        if found is not None:
            self.record(source=source, entity_type="team", key=key, name=name, external_id=None,
                        internal_id=found, status="auto", method="exact", score=100.0)
            return found
        best_id, score = self._fuzzy(name, candidates)
        if score >= self.cfg.auto_accept_score:
            self.record(source=source, entity_type="team", key=key, name=name, external_id=None,
                        internal_id=best_id, status="auto", method="fuzzy", score=score)
            return best_id
        self.record(source=source, entity_type="team", key=key, name=name, external_id=None,
                    internal_id=None, status="pending_review", method="fuzzy", score=score or None,
                    suggested_id=best_id if score >= self.cfg.review_min_score else None)
        return None

    def _matches_by_date(self, competition_id: int) -> dict[date, list[tuple[int, int]]]:
        """fecha -> [(local, visitante)] de la competición."""
        out: dict[date, list[tuple[int, int]]] = defaultdict(list)
        for r in self.conn.execute(
            "SELECT match_date, home_team_id, away_team_id FROM matches WHERE competition_id = ?",
            (competition_id,),
        ):
            out[date.fromisoformat(r["match_date"])].append((r["home_team_id"], r["away_team_id"]))
        return out

    # ------------------------------------------------------------ árbitros
    def resolve_referee(self, source: str, name: str, *, creator: bool,
                        match_ids: Iterable[int] = ()) -> int | None:
        key = external_key(name=name)
        exists, internal = self._known(source, "referee", key)
        if exists:
            return internal
        candidates = self._names_by_id("referee", "SELECT referee_id FROM referees", ())
        found = self._exact(name, candidates)
        if found is not None:
            self.record(source=source, entity_type="referee", key=key, name=name,
                        external_id=None, internal_id=found, status="auto", method="exact",
                        score=100.0)
            return found
        ids = list(match_ids)
        votes: Counter = Counter()
        if ids:
            marks = ",".join("?" * len(ids))
            for r in self.conn.execute(
                f"SELECT referee_id FROM match_referees WHERE source <> ? AND match_id IN ({marks})",
                (source, *ids),
            ):
                votes[r["referee_id"]] += 1
        if votes:
            top_id, top_n = votes.most_common(1)[0]
            share = top_n / sum(votes.values())
            # Mínimo de votos acotado por los partidos de ese árbitro en el lote.
            needed = min(self.cfg.fixture_min_votes, len(ids))
            if top_n >= needed and share >= self.cfg.fixture_min_share:
                self.record(source=source, entity_type="referee", key=key, name=name,
                            external_id=None, internal_id=top_id, status="auto",
                            method="fixtures", score=round(100 * share, 1))
                return top_id
            self.record(source=source, entity_type="referee", key=key, name=name,
                        external_id=None, internal_id=None, status="pending_review",
                        method="fixtures", score=round(100 * share, 1), suggested_id=top_id)
            return None
        if not creator:
            self.record(source=source, entity_type="referee", key=key, name=name,
                        external_id=None, internal_id=None, status="pending_review",
                        method=None, score=None)
            return None
        referee_id = self._create("referees", "referee_id", name, {})
        self.record(source=source, entity_type="referee", key=key, name=name, external_id=None,
                    internal_id=referee_id, status="auto", method="created", score=None)
        return referee_id

    # ------------------------------------------------------------ jugadores
    def resolve_player(self, source: str, *, name: str, external_id: str | int | None,
                       team_id: int) -> int | None:
        key = external_key(external_id=external_id, context=str(team_id), name=name)
        exists, internal = self._known(source, "player", key)
        if exists:
            return internal
        ids_sql = ("SELECT player_id FROM player_match_stats WHERE team_id = ? "
                   "UNION SELECT player_id FROM shots WHERE team_id = ? AND player_id IS NOT NULL "
                   "UNION SELECT player_id FROM lineups WHERE team_id = ? "
                   "UNION SELECT player_id FROM injuries_suspensions WHERE team_id = ?")
        candidates = self._names_by_id("player", ids_sql, (team_id,) * 4)
        # Uno a uno dentro de una fuente: ids externos distintos = jugadores distintos.
        taken = {r["internal_id"] for r in self.conn.execute(
            "SELECT internal_id FROM entity_map WHERE source = ? AND entity_type = 'player' "
            "AND status IN ('auto','confirmed') AND internal_id IS NOT NULL", (source,))}
        candidates = {pid: names for pid, names in candidates.items() if pid not in taken}
        found = self._exact(name, candidates)
        if found is not None:
            self.record(source=source, entity_type="player", key=key, name=name,
                        external_id=external_id, internal_id=found, status="auto",
                        method="exact", score=100.0)
            return found
        best_id, score = self._fuzzy(name, candidates)
        if score >= self.cfg.auto_accept_score:
            self.record(source=source, entity_type="player", key=key, name=name,
                        external_id=external_id, internal_id=best_id, status="auto",
                        method="fuzzy", score=score)
            return best_id
        if score >= self.cfg.review_min_score:
            self.record(source=source, entity_type="player", key=key, name=name,
                        external_id=external_id, internal_id=None, status="pending_review",
                        method="fuzzy", score=score, suggested_id=best_id)
            return None
        player_id = self._create("players", "player_id", name, {})
        self.record(source=source, entity_type="player", key=key, name=name,
                    external_id=external_id, internal_id=player_id, status="auto",
                    method="created", score=None)
        return player_id


def _id_of(key: str) -> str | None:
    return key[3:] if key.startswith("id:") else None
