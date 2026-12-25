"""Valora los mercados derivados del marcador, y córners y tarjetas a título informativo (ADR 0014).

Cada cuota se compara con tres probabilidades:
  referencia  Pinnacle en ese mismo mercado, sin margen;
  cruzada     la que implican el 1X2 y el más de 2,5 de Pinnacle, corregida con partidos pasados;
  propia      el modelo de Footvalue. Se enseña y se guarda, pero no decide: acierta menos.
Hay señal solo si la referencia ve valor, la cruzada lo confirma y el cálculo de esa apuesta
aprobó el examen histórico. Como mucho una por partido, porque casi todas estas apuestas son
la misma con otro nombre. Siempre en papel y sin importe.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from footvalue.calibration.devig import devig
from footvalue.models import derived
from footvalue.models.production import LeagueModels
from footvalue.scan.oddspapi import Price, ProviderFixture
from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import MarketId
from footvalue.ui.service import MatchInput
from footvalue.validation import derived as measured
from footvalue.valuation.calibration import shrinkage_for

ONE_X_TWO, GOALS = MarketId.MATCH_ODDS_1X2.value, MarketId.TOTAL_GOALS.value
MAIN_LINE = 2.5
DUPLICATE = "ya hay otra señal en este partido y sería casi la misma apuesta"


@dataclass
class ExtraQuote:
    market: str
    selection: str
    line: float | None
    odds: float
    changed_at: str | None
    reference: dict[str, float]
    p_model: float
    p_sharp: float | None
    p_cross: float | None
    p_final: float
    ev: float
    ev_shrunk: float
    discard: str | None

    @property
    def text(self) -> str:
        return derived.describe(self.market, self.selection, self.line)


def _fair(ref: ProviderFixture, market: str, line: float | None, sels: tuple[str, ...],
          config: AppConfig) -> dict[str, float] | None:
    prices = ref.prices.get((market, line), {})
    if set(prices) != set(sels):
        return None
    probs = devig([prices[s].odds for s in sels], config.market(MarketId(market)).devig_method.value)
    return dict(zip(sels, map(float, probs)))


def quotes(fx: ProviderFixture, ref: ProviderFixture | None, models: LeagueModels, match: MatchInput,
           doc: dict | None, config: AppConfig) -> list[ExtraQuote]:
    """Todas las cuotas derivadas de un partido, de mayor a menor EV. No escribe nada."""
    if ref is None:
        return []
    p_1x2 = _fair(ref, ONE_X_TWO, None, ("home", "draw", "away"), config)
    goals = _fair(ref, GOALS, MAIN_LINE, ("over", "under"), config)
    if p_1x2 is None:
        return []  # sin el mercado principal de Pinnacle no hay con qué comprobar los demás
    cross = None
    if goals is not None:
        cross = derived.market_matrix(p_1x2["home"], p_1x2["draw"], p_1x2["away"], goals["over"])[0]
    lh, la = models.goals.rates(match.home_id, match.away_id)
    own = models.goals.score_matrix(lh, la)
    out = []
    for (market, line), prices in fx.prices.items():
        sharp = {s: p.odds for s, p in ref.prices.get((market, line), {}).items()}
        if market in derived.MARKETS:
            for selection, price in prices.items():
                out.append(_derived(market, selection, line, price, sharp, p_1x2, cross, own, doc, config))
        elif market in _informative(config) and line is not None:
            out += _counts(market, line, prices, sharp, models, match, (lh, la), config)
    return sorted((q for q in out if q is not None), key=lambda q: -q.ev)


def _informative(config: AppConfig) -> set[str]:
    return {m.value for m in config.scanner.extra_markets.informative}


def _derived(market: str, selection: str, line: float | None, price: Price, sharp: dict[str, float],
             p_1x2: dict[str, float], cross: np.ndarray | None, own: np.ndarray, doc: dict | None,
             config: AppConfig) -> ExtraQuote | None:
    combined = market in ("double_chance", "draw_no_bet")   # se calculan desde el 1X2
    full = set(sharp) == set(derived.MARKETS[market].selections)
    p_sharp = derived.reference(market, selection, sharp, p_1x2) if combined or full else None
    case, opposite = measured.find_case(doc, market, selection, line)
    p_cross = None
    if cross is not None:
        raw = float(derived.probability(cross, market, selection, line))
        if case is not None and "a" in case:
            p_cross = float(1 - measured.corrected(1 - raw, case["a"], case["b"]) if opposite
                            else measured.corrected(raw, case["a"], case["b"]))
        else:
            p_cross = raw
    p_final = p_sharp if p_sharp is not None else p_cross
    if p_final is None or not 0 < p_final < 1:
        return None
    q = _quote(market, selection, line, price, sharp,
               float(derived.probability(own, market, selection, line)), p_sharp, p_cross, p_final, config)
    x = config.scanner.extra_markets
    if p_sharp is None:
        q.discard = "solo orientativo: Pinnacle no publica esta apuesta"
    elif case is None:
        q.discard = ("solo orientativo: falta medir el cálculo (`make validate-markets`)" if doc is None
                     else "solo orientativo: línea sin comprobar con partidos pasados")
    elif not case["apta"]:
        q.discard = f"solo orientativo: en partidos pasados el cálculo {case['motivo']}"
    elif q.ev_shrunk < x.ev_threshold:
        q.discard = f"EV encogido {q.ev_shrunk:+.1%} por debajo del umbral {x.ev_threshold:.1%}"
    elif not x.min_odds <= price.odds <= x.max_odds:
        q.discard = f"cuota fuera de rango [{x.min_odds:g}, {x.max_odds:g}]"
    elif not price.changed_at:
        q.discard = "el precio llega sin hora"
    elif q.ev > config.scanner.max_plausible_ev:
        q.discard = f"EV {q.ev:+.1%} sospechoso: probable error de datos"
    elif p_cross is None or p_cross * price.odds - 1 <= 0:
        q.discard = "el cálculo cruzado no confirma el valor"
    return q


def _counts(market: str, line: float, prices: dict[str, Price], sharp: dict[str, float],
            models: LeagueModels, match: MatchInput, rates: tuple[float, float],
            config: AppConfig) -> list[ExtraQuote]:
    model = models.cards if market == MarketId.TOTAL_CARDS.value else models.corners
    if model is None or set(sharp) != {"over", "under"} or (line * 2) % 2 != 1:
        return []
    referee = match.referee_id if market == MarketId.TOTAL_CARDS.value else None
    over = model.over_probs(match.home_id, match.away_id, *rates, [line], referee)[line]
    fair = devig([sharp["over"], sharp["under"]], config.market(MarketId(market)).devig_method.value)
    p_sharp = dict(zip(("over", "under"), map(float, fair)))
    out = []
    for selection, price in prices.items():
        q = _quote(market, selection, line, price, sharp, over if selection == "over" else 1 - over,
                   p_sharp[selection], None, p_sharp[selection], config)
        q.discard = ("solo orientativo: no está comprobado que Pinnacle y Winamax cuenten igual"
                     if market == MarketId.TOTAL_CARDS.value
                     else "solo orientativo: sin un segundo cálculo que lo confirme")
        out.append(q)
    return out


def _quote(market, selection, line, price: Price, sharp, p_model, p_sharp, p_cross, p_final,
           config: AppConfig) -> ExtraQuote:
    ev = p_final * price.odds - 1
    # Sin calibración propia para estos mercados: encogimiento por defecto de config.value.
    shrunk = shrinkage_for(None, market, price.odds, config).apply(ev)
    return ExtraQuote(market, selection, line, price.odds, price.changed_at, sharp, float(p_model),
                      p_sharp, p_cross, p_final, ev, shrunk, None)


def keep_one(found: list[ExtraQuote], live: set[tuple], main_signal: bool) -> ExtraQuote | None:
    """La única señal del partido; las demás quedan descartadas con su motivo.
    `live`: (mercado, selección, línea) de las señales ya guardadas de este partido."""
    good = sorted((q for q in found if q.discard is None), key=lambda q: -q.ev_shrunk)
    if not good:
        return None
    saved = [q for q in good if (q.market, q.selection, q.line) in live]
    chosen = saved[0] if saved else None if live or main_signal else good[0]
    for q in good:
        if q is not chosen:
            q.discard = DUPLICATE
    return chosen
