"""Mercados que salen del marcador final: otras líneas de goles, goles por equipo, hándicap
asiático, ambos marcan, doble oportunidad y empate no válido (ADR 0014).

No hay ningún modelo nuevo: todo se lee de una matriz de probabilidades de marcadores que ya
existe. Hay dos matrices independientes entre sí:
  propia   la del modelo de goles (GoalsModel.score_matrix);
  cruzada  la que implican las cuotas principales de Pinnacle (1X2 y más/menos de 2,5).

`margin` es la única definición de cada apuesta: la usan el precio, la liquidación y la
validación histórica. Mayor que 0 gana, menor que 0 pierde, 0 se devuelve.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.stats import poisson

from footvalue.models.inplay import implied_rates


@dataclass(frozen=True)
class Spec:
    label: str
    selections: tuple[str, ...]
    lined: bool


MARKETS: dict[str, Spec] = {
    "goals_lines": Spec("Goles, otras líneas", ("over", "under"), True),
    "home_goals": Spec("Goles del local", ("over", "under"), True),
    "away_goals": Spec("Goles del visitante", ("over", "under"), True),
    "asian_handicap": Spec("Hándicap asiático", ("home", "away"), True),
    "both_teams_score": Spec("Ambos marcan", ("yes", "no"), False),
    "double_chance": Spec("Doble oportunidad", ("home_draw", "home_away", "draw_away"), False),
    "draw_no_bet": Spec("Empate no válido", ("home", "away"), False),
}
SEL_LABEL = {"home_draw": "Local o empate", "home_away": "Local o visitante",
             "draw_away": "Empate o visitante", "yes": "Sí", "no": "No"}
MAX_GOALS = 15


def valid_line(line: float | None) -> bool:
    """Enteras y medias. Las de cuarto (2,25) reparten la apuesta en dos: no se admiten."""
    return line is not None and float(line * 2).is_integer()


def margin(market: str, selection: str, line: float | None, hg, ag):
    """Distancia al umbral de la apuesta con el marcador (hg, ag). Admite números o matrices.
    En el hándicap, `line` es siempre la del local: +1,5 suma 1,5 goles al local."""
    spec = MARKETS[market]
    if selection not in spec.selections or spec.lined != (line is not None):
        raise ValueError(f"apuesta mal definida: {market} {selection} {line}")
    if spec.lined and not valid_line(line):
        raise ValueError(f"línea {line} no admitida en {market}")
    if market == "asian_handicap":
        d = hg - ag + line
        return d if selection == "home" else -d
    if market in ("goals_lines", "home_goals", "away_goals"):
        d = {"goals_lines": hg + ag, "home_goals": hg, "away_goals": ag}[market] - line
        return d if selection == "over" else -d
    if market == "both_teams_score":
        d = np.minimum(hg, ag) - 0.5
        return d if selection == "yes" else -d
    if market == "draw_no_bet":
        return hg - ag if selection == "home" else ag - hg
    return {"home_draw": hg - ag + 0.5, "home_away": np.abs(hg - ag) - 0.5,
            "draw_away": ag - hg + 0.5}[selection]


def probability(matrix: np.ndarray, market: str, selection: str, line: float | None) -> np.ndarray:
    """Probabilidad de ganar SI la apuesta no se devuelve. `matrix`: (..., goles local, visitante)."""
    hg, ag = np.indices(matrix.shape[-2:])
    d = margin(market, selection, line, hg, ag)
    win = (matrix * (d > 0)).sum(axis=(-2, -1))
    loss = (matrix * (d < 0)).sum(axis=(-2, -1))
    return win / (win + loss)


def poisson_matrix(lh, la) -> np.ndarray:
    """Marcadores con goles independientes, uno por partido: (n, goles, goles)."""
    g = np.arange(MAX_GOALS + 1)
    a, b = (poisson.pmf(g[None, :], np.atleast_1d(x)[:, None]) for x in (lh, la))
    m = a[:, :, None] * b[:, None, :]
    return m / m.sum(axis=(1, 2), keepdims=True)


def low_score_correction(m: np.ndarray, lh, la, rho) -> np.ndarray:
    """Corrección de Dixon-Coles en los marcadores 0-0, 1-0, 0-1 y 1-1, la misma del modelo."""
    lh, la, rho = (np.asarray(x, dtype=float) for x in (lh, la, rho))
    m = m.copy()
    m[:, 0, 0] *= 1 - lh * la * rho
    m[:, 0, 1] *= 1 + lh * rho
    m[:, 1, 0] *= 1 + la * rho
    m[:, 1, 1] *= 1 - rho
    m = np.clip(m, 0, None)
    return m / m.sum(axis=(1, 2), keepdims=True)


def market_matrix(p_home, p_draw, p_away, p_over25) -> np.ndarray:
    """Matriz cruzada: reproduce el 1X2 completo y el más de 2,5 sin margen de Pinnacle.

    Los goles esperados salen de la ventaja (local menos visitante) y del más de 2,5. La
    corrección de marcadores bajos no toca ninguna de las dos cosas, así que su fuerza se
    despeja directamente del empate que falta."""
    lh, la = implied_rates(p_home, p_away, p_over25)
    m = poisson_matrix(lh, la)
    missing = np.atleast_1d(np.asarray(p_draw, dtype=float)) - np.trace(m, axis1=1, axis2=2)
    return low_score_correction(m, lh, la, -missing / (2 * lh * la * np.exp(-(lh + la))))


def reference(market: str, selection: str, odds: dict[str, float], p_1x2: dict[str, float]) -> float:
    """Probabilidad de la casa de referencia sin su margen, si la apuesta no se devuelve.

    Doble oportunidad y empate no válido son combinaciones exactas del 1X2, que es el mercado
    más negociado: se calculan desde ahí y no desde sus propias cuotas."""
    h, d, a = (p_1x2[s] for s in ("home", "draw", "away"))
    if market == "double_chance":
        return {"home_draw": h + d, "home_away": h + a, "draw_away": d + a}[selection]
    if market == "draw_no_bet":
        return (h if selection == "home" else a) / (h + a)
    inverse = {s: 1 / o for s, o in odds.items()}
    return inverse[selection] / sum(inverse.values())


def describe(market: str, selection: str, line: float | None) -> str:
    """La apuesta en palabras."""
    n = "" if line is None else f"{abs(line):g}".replace(".", ",")
    if market in ("goals_lines", "home_goals", "away_goals"):
        who = {"goals_lines": "goles", "home_goals": "goles del local",
               "away_goals": "goles del visitante"}[market]
        return f"{'más' if selection == 'over' else 'menos'} de {n} {who}"
    if market == "asian_handicap":
        value = line if selection == "home" else -line
        sign = "+" if value > 0 else "−" if value < 0 else ""
        return f"hándicap {'local' if selection == 'home' else 'visitante'} {sign}{n}"
    if market == "both_teams_score":
        return "ambos marcan" if selection == "yes" else "no marcan los dos"
    if market == "draw_no_bet":
        return f"gana el {'local' if selection == 'home' else 'visitante'} (empate: se devuelve)"
    return SEL_LABEL[selection].lower()
