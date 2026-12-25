"""Une cada partido del proveedor con el partido esperado (el del Radar).

Un partido solo se acepta si coinciden liga, hora y los DOS equipos. Como un equipo no puede
jugar dos partidos a la vez, basta un nombre muy claro y otro parecido, o que los dos sean el
nuestro con apellido («Derby» y «Derby County»). Si no, los nombres van a la cola de
`make review` y el partido no se valora: mejor perderlo que confundirlo.
"""

from __future__ import annotations

from datetime import timedelta

from rapidfuzz import fuzz

from footvalue.ingest.entities import RESOLVED, EntityResolver, external_key
from footvalue.scan.oddspapi import SOURCE, ProviderFixture
from footvalue.schemas.config import AppConfig
from footvalue.ui.radar import RadarMatch

# Letras mínimas para fiarse del comienzo de un nombre.
MIN_PREFIX = 5


def same_time(fx: ProviderFixture, match: RadarMatch, config: AppConfig) -> bool:
    if match.kickoff is None:
        return fx.start.date() == match.fixture.match_date
    return abs(fx.start - match.kickoff) <= timedelta(minutes=config.scanner.kickoff_tolerance_minutes)


def find(fx: ProviderFixture, expected: list[RadarMatch], resolver: EntityResolver,
         config: AppConfig) -> RadarMatch | None:
    """`expected`: partidos de la misma liga a la misma hora."""
    cfg = config.entity_matching
    teams = ((fx.home_ref, fx.home), (fx.away_ref, fx.away))
    known = [resolver.lookup(SOURCE, "team", external_key(external_id=ref)) for ref, _ in teams]
    if any(k is not None and k["status"] == "rejected" for k in known):
        return None
    ids = [k["internal_id"] if k is not None and k["status"] in RESOLVED else None for k in known]
    scored = []
    for m in expected:
        if m.home_id is None or m.away_id is None:
            continue
        pair = [100.0 if found == team else 0.0 if found is not None else _score(resolver, name, team)
                for found, (_, name), team in zip(ids, teams, (m.home_id, m.away_id))]
        scored.append((min(pair), max(pair), m, pair))
    if not scored:
        return None
    scored.sort(key=lambda s: (-s[0], -s[1]))
    low, high, best, pair = scored[0]
    clear = len(scored) == 1 or scored[1][0] < low
    surnames = all(found is not None or _extends(resolver, name, team) for found, (_, name), team
                   in zip(ids, teams, (best.home_id, best.away_id)))
    ok = clear and low >= cfg.review_min_score and (high >= cfg.auto_accept_score or surnames)
    for found, (ref, name), team, score in zip(ids, teams, (best.home_id, best.away_id), pair):
        if found is None and (ok or score < cfg.auto_accept_score):
            resolver.record(source=SOURCE, entity_type="team", key=external_key(external_id=ref),
                            name=name, external_id=ref, internal_id=team if ok else None,
                            status="auto" if ok else "pending_review", method="fixtures", score=score,
                            suggested_id=team if score >= cfg.review_min_score else None)
    return best if ok else None


def _names(resolver: EntityResolver, team_id: int) -> set[str]:
    return resolver._names_by_id("team", "?", (team_id,)).get(team_id, set())


def _extends(resolver: EntityResolver, name: str, team_id: int) -> bool:
    """El nombre del proveedor es el nuestro y algo más detrás."""
    return any(len(n) >= MIN_PREFIX and resolver.norm(name).startswith(n) for n in _names(resolver, team_id))


def _score(resolver: EntityResolver, name: str, team_id: int) -> float:
    return max((fuzz.WRatio(resolver.norm(name), n) for n in _names(resolver, team_id)), default=0.0)
