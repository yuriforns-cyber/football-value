"""Valor esperado (EV) y encogimiento. Funciones puras.

EV por unidad apostada = p · cuota_efectiva − 1, donde
  cuota_efectiva = 1 + (cuota − 1)·(1 − comisión)   (comisión sobre ganancias: exchanges).
EV encogido = a + b·EV si EV > 0 (a, b calibrados: EV que sobrevive al cierre);
              EV si EV <= 0 (no se apuesta de todos modos).
"""

from __future__ import annotations

from dataclasses import dataclass


def effective_odds(odds: float, commission: float = 0.0) -> float:
    if odds <= 1.0:
        raise ValueError(f"cuota inválida: {odds}")
    if not 0.0 <= commission < 1.0:
        raise ValueError(f"comisión inválida: {commission}")
    return 1.0 + (odds - 1.0) * (1.0 - commission)


def expected_value(p: float, odds: float, commission: float = 0.0) -> float:
    if not 0.0 < p < 1.0:
        raise ValueError(f"probabilidad fuera de (0, 1): {p}")
    return p * effective_odds(odds, commission) - 1.0


def fair_odds(p: float) -> float:
    if not 0.0 < p < 1.0:
        raise ValueError(f"probabilidad fuera de (0, 1): {p}")
    return 1.0 / p


@dataclass(frozen=True)
class Shrinkage:
    """EV encogido = intercept + slope·EV para EV > 0."""

    intercept: float
    slope: float
    source: str  # p. ej. "calibrado 1X2 (2.0, 3.0]" o "por defecto (sin datos)"

    def apply(self, ev: float) -> float:
        if ev <= 0:
            return ev
        return min(ev, self.intercept + self.slope * ev)  # nunca encoge "hacia arriba"


def implied_probability_from_ev(ev: float, odds: float, commission: float = 0.0) -> float:
    """p que haría que el EV fuese `ev` (útil para mostrar la p encogida)."""
    return (1.0 + ev) / effective_odds(odds, commission)
