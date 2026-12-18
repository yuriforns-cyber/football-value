"""Liquidación de tarjetas con la regla de Winamax y medición de la doble amarilla.

Eventos MOCK con la estructura de API-Football /fixtures/events (type 'Card')."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from footvalue.models.counts import card_points
from footvalue.valuation.settlement import (
    CardEvent,
    parse_card_events,
    red_breakdown,
    settle_cards,
)


def ev(detail, team=1, player_id=10, player="Jugador"):
    return CardEvent(team, player_id, player, detail, 30, None)


@pytest.mark.parametrize("events,expected", [
    ([ev("Yellow Card")], 1),                                      # amarilla
    ([ev("Red Card")], 2),                                         # roja directa
    ([ev("Yellow Card"), ev("Red Card")], 3),                      # amarilla + roja directa
    ([ev("Yellow Card"), ev("Second Yellow card")], 3),            # doble amarilla = 3
    ([ev("Yellow Card", player_id=None, player=None)], 0),         # técnico / sin jugador
])
def test_winamax_rule(events, expected):
    assert settle_cards(events) == expected


def test_settle_by_team_and_unknown_detail():
    events = [ev("Yellow Card", team=1), ev("Yellow Card", team=2), ev("Red Card", team=2)]
    assert settle_cards(events, team_id=2) == 3 and settle_cards(events) == 4
    with pytest.raises(ValueError):
        settle_cards([ev("Tarjeta rara")])


def test_parse_card_events_mock_payload():
    payload = {"errors": [], "response": [
        {"time": {"elapsed": 23, "extra": None}, "team": {"id": 33}, "player": {"id": 7, "name": "A"},
         "type": "Card", "detail": "Yellow Card", "comments": "Foul"},
        {"time": {"elapsed": 60, "extra": None}, "team": {"id": 33}, "player": {"id": 7, "name": "A"},
         "type": "Card", "detail": "Second Yellow card", "comments": None},
        {"time": {"elapsed": 70, "extra": None}, "team": {"id": 40}, "player": {"id": 9, "name": "B"},
         "type": "Goal", "detail": "Normal Goal"}]}
    events = parse_card_events(json.dumps(payload).encode())
    assert len(events) == 2 and settle_cards(events) == 3
    assert red_breakdown(events).second_yellow == 1 and red_breakdown(events).direct == 0
    with pytest.raises(ValueError):
        parse_card_events(b'{"errors": {"plan": "x"}, "response": []}')


def test_card_points_rule_and_uk_correction(config):
    y, r = pd.Series([2.0, 2.0]), pd.Series([1.0, 1.0])
    leagues = pd.Series(["SP1", "E0"])
    base = card_points(y, r, leagues, config)                     # sin corrección medida
    assert list(base) == [4.0, 4.0]
    cc = config.cards_counting.model_copy(update={"uk_second_yellow_share": 0.5})
    cfg = config.model_copy(update={"cards_counting": cc})
    corrected = card_points(y, r, leagues, cfg)
    assert list(np.asarray(corrected)) == [4.0, 4.5]               # solo Inglaterra/Escocia
