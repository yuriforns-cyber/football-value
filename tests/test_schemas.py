from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from footvalue.schemas.canonical import Decision, EntityMapEntry, Match, OddsSnapshot

NOW = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)


def _odds(**kw):
    base = dict(
        match_id=1, bookmaker="winamax", market="match_odds_1x2", selection="home", odds=2.1,
        captured_at=NOW, snapshot_kind="manual", source="ui", fetched_at=NOW,
    )
    base.update(kw)
    return OddsSnapshot(**base)


def test_valid_odds_snapshot():
    assert _odds().odds == 2.1
    assert _odds(market="total_corners", selection="under", line=9.5).line == 9.5


@pytest.mark.parametrize(
    "kw",
    [
        {"odds": 1.0},
        {"selection": "over"},
        {"line": 2.5},
        {"market": "total_cards", "selection": "over"},
        {"captured_at": datetime(2026, 12, 18, 10, 0)},  # sin zona horaria
        {"source": "desconocida"},
    ],
)
def test_invalid_odds_snapshot(kw):
    with pytest.raises(ValidationError):
        _odds(**kw)


def test_match_rejects_same_team():
    with pytest.raises(ValidationError):
        Match(competition_id=1, season="2025-2026", match_date="2025-08-16", home_team_id=1,
              away_team_id=1, source="manual", fetched_at=NOW)


def test_decision_reject_requires_reason():
    base = dict(output_id=1, snapshot_id=1, bookmaker="winamax", odds_offered=2.1, ev=0.05,
                ev_shrunk=0.02, stake_suggested=20.0, decided_at=NOW, model_version="0.0.0",
                config_version="abc")
    assert Decision(action="accepted", **base)
    with pytest.raises(ValidationError):
        Decision(action="rejected", reject_reason="  ", **base)
    assert Decision(action="rejected", reject_reason="alineación dudosa", **base)


def test_entity_map_auto_requires_internal_id():
    with pytest.raises(ValidationError):
        EntityMapEntry(source="football_data", entity_type="team", external_name="Man United",
                       external_key="name:Inglaterra|Man United", status="auto", created_at=NOW)
    assert EntityMapEntry(source="football_data", entity_type="team", external_name="Man United",
                          external_key="name:Inglaterra|Man United", status="pending_review",
                          created_at=NOW)
