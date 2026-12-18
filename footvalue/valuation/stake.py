"""Stake: Kelly fraccional sobre p_final con topes. Función pura y explicable.

stake = bankroll · fracción_kelly · f*,  f* = (p·o − 1) / (o − 1)  (o = cuota efectiva)
Topes (se aplica el más restrictivo y se registra cuál ha mandado):
  * % del bankroll por apuesta
  * exposición diaria restante
  * exposición abierta restante por partido, equipo, liga y mercado
  * stake máximo de la cuenta (si la casa te ha limitado)
Después se redondea HACIA ABAJO al múltiplo configurado (nunca supera un tope) y,
si queda por debajo del stake mínimo, no hay apuesta.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from footvalue.valuation.ev import effective_odds


def kelly_fraction(p: float, odds: float, commission: float = 0.0) -> float:
    """f* de Kelly completo; 0 si no hay ventaja."""
    o = effective_odds(odds, commission)
    f = (p * o - 1.0) / (o - 1.0)
    return max(0.0, f)


@dataclass(frozen=True)
class StakeLimits:
    bankroll: float
    kelly_fraction: float
    max_stake_pct: float
    min_stake: float
    rounding: float
    remaining: dict[str, float] = field(default_factory=dict)  # tope -> importe restante (EUR)


@dataclass(frozen=True)
class StakeResult:
    stake: float
    kelly_full: float
    kelly_stake: float           # antes de topes
    binding: str | None          # tope que ha mandado (None si ninguno)
    caps: dict[str, float]       # todos los topes evaluados (EUR)
    reason: str                  # explicación en español


def round_down(amount: float, step: float) -> float:
    if step <= 0:
        raise ValueError("el redondeo debe ser > 0")
    return math.floor(amount / step + 1e-9) * step


def propose_stake(p: float, odds: float, limits: StakeLimits, commission: float = 0.0) -> StakeResult:
    if limits.bankroll <= 0:
        return StakeResult(0.0, 0.0, 0.0, "bankroll", {"bankroll": limits.bankroll}, "bankroll agotado")
    f_full = kelly_fraction(p, odds, commission)
    kelly_stake = limits.bankroll * limits.kelly_fraction * f_full
    caps = {"max_stake_pct": limits.bankroll * limits.max_stake_pct,
            **{k: max(0.0, v) for k, v in limits.remaining.items()}}
    if f_full <= 0:
        return StakeResult(0.0, 0.0, 0.0, None, caps, "sin ventaja: Kelly = 0")
    binding, stake = None, kelly_stake
    for name, cap in sorted(caps.items(), key=lambda kv: kv[1]):
        if cap < stake:
            binding, stake = name, cap
            break
    stake = round_down(stake, limits.rounding)
    if stake < limits.min_stake or stake <= 0:
        why = f"stake {stake:.2f} € por debajo del mínimo {limits.min_stake:.2f} €" + (
            f" (limitado por '{binding}')" if binding else "")
        return StakeResult(0.0, f_full, kelly_stake, binding, caps, why)
    reason = (f"Kelly {limits.kelly_fraction:g} = {kelly_stake:.2f} €" +
              (f"; recortado por '{binding}'" if binding else "") + f"; redondeado a {stake:.2f} €")
    return StakeResult(stake, f_full, kelly_stake, binding, caps, reason)
