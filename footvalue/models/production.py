"""Modelos de producción: ajuste con TODOS los partidos anteriores a `as_of` y precio
de un partido futuro (probabilidades + contribuciones de cada variable).

Mismo código que el backtest (fit_goals, fit_count_model), sin fuga: solo entran
partidos con fecha < as_of. Cada ajuste lleva el hash del dataset.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from footvalue.calibration.recalibrate import Recalibration
from footvalue.models.counts import CountModel, card_points, fit_count_model, league_over_rates
from footvalue.models.dataset import dataset_hash
from footvalue.models.goals import GoalsModel, fit_goals
from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import MarketId


@dataclass
class LeagueModels:
    league: str
    as_of: pd.Timestamp
    goals: GoalsModel
    cards: CountModel | None
    corners: CountModel | None
    dataset_hash: str
    team_matches: dict[int, int]  # partidos recientes por equipo (semáforo de muestra)
    # frecuencia de cada over en la liga, por mercado y línea (entrada de la recalibración)
    league_rates: dict[str, dict[float, float]] = field(default_factory=dict)


@dataclass
class SelectionPrice:
    market: str
    selection: str
    line: float | None
    p_model: float
    contributions: list[tuple[str, float]] = field(default_factory=list)  # ordenadas por |valor|
    p_raw: float | None = None  # antes de recalibrar; None si no se ha recalibrado


def fit_league(df: pd.DataFrame, league: str, as_of: pd.Timestamp, config: AppConfig) -> LeagueModels:
    data = df[(df["league"] == league) & (df["match_date"] < as_of)]
    if data.empty:
        raise ValueError(f"no hay partidos de {league} anteriores a {as_of.date()}")
    goals = fit_goals(data, as_of, config.model)
    cards = fit_count_model("cards", data, as_of, goals, config)
    corners = fit_count_model("corners", data, as_of, goals, config)
    window = data[data["match_date"] >= as_of - pd.Timedelta(days=config.ui.sample_window_days)]
    counts = pd.concat([window["home_id"], window["away_id"]]).value_counts()
    points = card_points(data["hy"] + data["ay"], data["hr"] + data["ar"], data["league"], config)
    rates = {m.value: league_over_rates(data, total, list(config.market(m).lines), as_of)
             for m, total in ((MarketId.TOTAL_CARDS, points),
                              (MarketId.TOTAL_CORNERS, data["hc"] + data["ac"]))}
    return LeagueModels(league, as_of, goals, cards, corners, dataset_hash(data),
                        {int(k): int(v) for k, v in counts.items()}, rates)


def _ranked(components: dict[str, float], top: int) -> list[tuple[str, float]]:
    items = [(k, float(v)) for k, v in components.items() if k != "base"]
    return sorted(items, key=lambda kv: -abs(kv[1]))[:top]


def price_match(models: LeagueModels, home_id: int, away_id: int, config: AppConfig,
                referee_id: int | None = None, rest_home: float = np.nan,
                rest_away: float = np.nan,
                recalibration: dict[str, Recalibration] | None = None) -> list[SelectionPrice]:
    """Probabilidades del modelo para todas las selecciones del MVP y, para cada una,
    las variables que más contribuyen a su precio (en escala log de la tasa).
    `recalibration` (ver `load_recalibration`) corrige tarjetas y córners."""
    top = config.ui.top_features
    g = models.goals
    lh, la = g.rates(home_id, away_id, rest_home, rest_away)
    comp = g.components(home_id, away_id, rest_home, rest_away)
    # Contribución a log λ (goles esperados): positivo = más goles de ese equipo.
    goal_vars = {"localía → goles local": comp["localía"],
                 "ataque local → goles local": comp["ataque_local"],
                 "defensa visitante → goles local": -comp["defensa_visitante"],
                 "ataque visitante → goles visitante": comp["ataque_visitante"],
                 "defensa local → goles visitante": -comp["defensa_local"],
                 "descanso": comp["descanso"]}
    out: list[SelectionPrice] = []
    ou_lines = list(config.market(MarketId.TOTAL_GOALS).lines)
    probs = g.market_probs(lh, la, ou_lines)
    for sel in ("home", "draw", "away"):
        out.append(SelectionPrice(MarketId.MATCH_ODDS_1X2.value, sel, None, probs[sel],
                                  _ranked(goal_vars, top)))
    for line in ou_lines:
        p = probs[f"over_{line}"]
        out.append(SelectionPrice(MarketId.TOTAL_GOALS.value, "over", line, p, _ranked(goal_vars, top)))
        out.append(SelectionPrice(MarketId.TOTAL_GOALS.value, "under", line, 1 - p,
                                  _ranked(goal_vars, top)))
    for market, model in ((MarketId.TOTAL_CARDS, models.cards), (MarketId.TOTAL_CORNERS, models.corners)):
        if model is None:
            continue
        lines = list(config.market(market).lines)
        over = model.over_probs(home_id, away_id, lh, la, lines, referee_id)
        ch = model.side_components(home_id, away_id, True, la - lh, referee_id)
        ca = model.side_components(away_id, home_id, False, lh - la, referee_id)
        merged = {f"{k} (local)": v for k, v in ch.items() if k != "base"}
        merged.update({f"{k} (visitante)": v for k, v in ca.items() if k != "base"})
        ranked = _ranked(merged, top)
        for line in lines:
            p, raw_over, raw_under = over[line], None, None
            r = (recalibration or {}).get(market.value)
            league_rate = models.league_rates.get(market.value, {}).get(line, np.nan)
            if r is not None and np.isfinite(league_rate):
                raw_over, raw_under = p, 1 - p
                p = float(r.apply(p, league_rate))
            out.append(SelectionPrice(market.value, "over", line, p, ranked, raw_over))
            out.append(SelectionPrice(market.value, "under", line, 1 - p, ranked, raw_under))
    return out
