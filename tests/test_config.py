from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import MarketId
from footvalue.settings import ConfigError, config_version, get_secret, load_config

from .conftest import CONFIG_FILE


def test_repo_config_is_valid():
    config = load_config(CONFIG_FILE)
    assert config.bankroll.initial == 5000.0
    assert [b.id for b in config.bookmakers.operating] == ["winamax"]
    assert config.bookmakers.sharp.football_data_prefix == "PS"
    assert config.model.time_decay_half_life_days == 365  # ajustada en validación (Fase 2)
    assert config.staking.kelly_fraction == 0.25
    assert config.staking.max_stake_pct == 0.02
    assert config.http.default_rate_limit_seconds == 2.5


def test_mvp_markets_only(config: AppConfig):
    assert {m.id for m in config.markets} == set(MarketId)


def test_xg_only_for_top5(config: AppConfig):
    with_xg = {lg.code for lg in config.leagues if lg.has_xg}
    assert with_xg == {"E0", "SP1", "I1", "D1", "F1"}


def test_ten_full_seasons_plus_current(config: AppConfig):
    seasons = config.seasons.as_list()
    assert len(seasons) == 11
    assert seasons[0] == "2016-2017" and seasons[-1] == "2026-2027"


def test_config_version_is_stable(config: AppConfig, raw_config: dict):
    assert config_version(config) == config_version(AppConfig.model_validate(raw_config))
    other = copy.deepcopy(raw_config)
    other["bankroll"]["initial"] = 1000.0
    assert config_version(config) != config_version(AppConfig.model_validate(other))


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: c["staking"].update(max_stake_pct=0.5),            # tope absurdo
        lambda c: c["staking"].update(kelly_fraction=0),             # fuera de rango
        lambda c: c["backtest"].update(scheme="random"),             # validación aleatoria prohibida
        lambda c: c["seasons"].update(first="2016-2018"),            # temporada no consecutiva
        lambda c: c["markets"][0].update(lines=[2.5]),               # 1X2 sin líneas
        lambda c: c["markets"][1].update(lines=[2.0]),               # solo x.5 en MVP
        lambda c: c["markets"][1].update(selections=["home", "away"]),
        lambda c: c["leagues"].append(copy.deepcopy(c["leagues"][0])),  # liga duplicada
        lambda c: c["entity_matching"].update(review_min_score=95),
        lambda c: c["http"].update(user_agent_template="python-requests"),
        lambda c: c.update(unknown_key=1),                           # clave desconocida
        lambda c: c["bookmakers"].update(operating=[]),
    ],
)
def test_invalid_config_is_rejected(raw_config: dict, mutate):
    data = copy.deepcopy(raw_config)
    mutate(data)
    with pytest.raises(ValidationError):
        AppConfig.model_validate(data)


def test_missing_config_file(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "nope.yaml")


def test_get_secret(monkeypatch):
    monkeypatch.setenv("FOOTVALUE_TEST_SECRET", "abc")
    assert get_secret("FOOTVALUE_TEST_SECRET") == "abc"
    monkeypatch.delenv("FOOTVALUE_TEST_SECRET")
    assert get_secret("FOOTVALUE_TEST_SECRET", required=False) is None
    with pytest.raises(ConfigError):
        get_secret("FOOTVALUE_TEST_SECRET")


def test_amount_format_is_spanish():
    from footvalue.cli import format_amount

    assert format_amount(5000) == "5.000,00"
    assert format_amount(1234567.891) == "1.234.567,89"
