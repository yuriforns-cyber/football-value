"""Eliminación del margen (de-vig) de una línea de cuotas.

  multiplicative: p_i = (1/o_i) / Σ(1/o_j). Reparte el margen en proporción.
  power ("logarítmico"): p_i = (1/o_i)^k con k tal que Σ p_i = 1. Corrige el
      sesgo favorito-outsider (más margen en el outsider).
  shin: modelo de Shin (1993) con insiders z; resuelve z de forma que Σ p_i = 1.
El método por mercado se fija en config (markets[].devig_method) y el backtest
compara los tres contra el resultado real (log-loss) para justificarlo.
"""

from __future__ import annotations

import numpy as np
from scipy.optimize import brentq


def _implied(odds) -> np.ndarray:
    with np.errstate(divide="ignore"):
        q = 1.0 / np.asarray(odds, dtype=float)
    if np.any(~np.isfinite(q)) or np.any(q <= 0):
        raise ValueError("cuotas inválidas")
    return q


def multiplicative(odds) -> np.ndarray:
    q = _implied(odds)
    return q / q.sum()


def power(odds) -> np.ndarray:
    q = _implied(odds)
    if abs(q.sum() - 1) < 1e-12:
        return q
    k = brentq(lambda k: np.sum(q ** k) - 1, 1e-6, 50.0)
    return q ** k


def shin(odds) -> np.ndarray:
    q = _implied(odds)
    s = q.sum()
    if s <= 1 + 1e-12:  # sin margen (o negativo): no hay insiders que estimar
        return q / s

    def probs(z):
        return (np.sqrt(z ** 2 + 4 * (1 - z) * q ** 2 / s) - z) / (2 * (1 - z))

    z = brentq(lambda z: probs(z).sum() - 1, 0.0, 0.999)
    p = probs(z)
    return p / p.sum()


METHODS = {"multiplicative": multiplicative, "power": power, "logarithmic": power, "shin": shin}


def devig(odds, method: str) -> np.ndarray:
    return METHODS[method](odds)


def devig_rows(odds_matrix: np.ndarray, method: str) -> np.ndarray:
    """Aplica el de-vig fila a fila; filas con algún NaN devuelven NaN."""
    out = np.full(odds_matrix.shape, np.nan)
    fn = METHODS[method]
    ok = np.all(np.isfinite(odds_matrix) & (odds_matrix > 1.0), axis=1)
    for i in np.flatnonzero(ok):
        out[i] = fn(odds_matrix[i])
    return out
