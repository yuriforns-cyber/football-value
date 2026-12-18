"""Liquidación de tarjetas con la regla de Winamax España (Fútbol > Tarjetas):

  * amarilla a jugador en el campo                -> +1
  * roja directa                                  -> +2
  * roja por segunda amarilla                     -> +2 (la 2.ª amarilla se ignora;
                                                     con la 1.ª ya contada = 3)
  * tarjetas a suplentes, sustituidos, técnicos   -> 0
  * tarjetas tras el pitido final                 ->  0 (las del descanso SÍ cuentan)

Fuente de eventos: API-Football /fixtures/events (type 'Card'; detail 'Yellow Card',
'Red Card' o 'Second Yellow card'). LIMITACIÓN: la API no marca siempre si el
amonestado estaba en el campo (banquillo, técnico) ni distingue tarjetas posteriores
al pitido final; Winamax liquida con datos de Opta. Puede haber diferencias puntuales.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

YELLOW = "Yellow Card"
RED = "Red Card"
SECOND_YELLOW = "Second Yellow card"


@dataclass(frozen=True)
class CardEvent:
    team_id: int | None
    player_id: int | None
    player: str | None
    detail: str
    elapsed: int | None
    extra: int | None
    comments: str | None = None


def parse_card_events(content: bytes) -> list[CardEvent]:
    payload = json.loads(content)
    if payload.get("errors"):
        raise ValueError(f"API-Football devolvió errores: {payload['errors']}")
    out = []
    for e in payload.get("response") or []:
        if (e.get("type") or "").lower() != "card":
            continue
        out.append(CardEvent(team_id=(e.get("team") or {}).get("id"),
                             player_id=(e.get("player") or {}).get("id"),
                             player=(e.get("player") or {}).get("name"),
                             detail=e.get("detail") or "",
                             elapsed=(e.get("time") or {}).get("elapsed"),
                             extra=(e.get("time") or {}).get("extra"),
                             comments=e.get("comments")))
    return out


def _counts(event: CardEvent) -> bool:
    """Excluye lo que la fuente permite identificar como no computable."""
    if event.player_id is None and not event.player:
        return False  # sin jugador: técnico o cuerpo técnico
    return True


def settle_cards(events: list[CardEvent], team_id: int | None = None) -> int:
    """Puntos de tarjeta del partido (o de un equipo) según la regla de Winamax."""
    total = 0
    for e in events:
        if team_id is not None and e.team_id != team_id:
            continue
        if not _counts(e):
            continue
        if e.detail == YELLOW:
            total += 1
        elif e.detail in (RED, SECOND_YELLOW):
            total += 2
        else:
            raise ValueError(f"detalle de tarjeta desconocido: '{e.detail}'")
    return total


@dataclass(frozen=True)
class RedBreakdown:
    reds: int
    second_yellow: int
    direct: int


def red_breakdown(events: list[CardEvent]) -> RedBreakdown:
    sy = sum(1 for e in events if e.detail == SECOND_YELLOW and _counts(e))
    direct = sum(1 for e in events if e.detail == RED and _counts(e))
    return RedBreakdown(sy + direct, sy, direct)
