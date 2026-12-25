"""Medidas y niveles de evidencia.

Una «apuesta» es una fila con: match_id, match_date, odds, y (1 ganó, 0 perdió), p, ev
(previsto) y clv. Todo a 1 unidad por apuesta.

  yield  = beneficio / importe apostado
  CLV    = cuota tomada × probabilidad de cierre sin margen − 1
  Los intervalos se calculan por PARTIDO, no por apuesta: dos apuestas del mismo partido
  no son dos pruebas independientes.

Niveles de evidencia, de `evidence()`:
  sin_datos      ninguna apuesta liquidada
  insuficiente   menos de validation.min_signals
  pierde         todo el intervalo del yield bajo 0
  rentable       ≥ evaluation.min_bets_per_market y todo el intervalo del yield sobre 0
  prometedor     todo el intervalo del CLV sobre 0, pero el yield aún puede ser suerte
  sin_demostrar  hay muestra, pero nada significativo
Al comparar muchos grupos a la vez alguno sale bien por azar: `comparisons` estrecha el
criterio (Bonferroni). El intervalo que se enseña sigue siendo el normal.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.special import expit
from scipy.stats import norm

from footvalue.evaluation.metrics import max_drawdown
from footvalue.schemas.config import AppConfig

LEVELS = ("rentable", "prometedor", "sin_demostrar", "insuficiente", "sin_datos", "pierde")
MIN_FOR_CI = 30            # con menos, un intervalo engaña más que ayuda
BOOTSTRAP_UP_TO = 1000     # con más partidos la aproximación normal es igual de buena


def cluster_mean(values: np.ndarray, clusters: np.ndarray, n_boot: int, seed: int,
                 level: float) -> tuple[float, tuple[float, float], float]:
    """Media por apuesta, intervalo y error típico, remuestreando partidos enteros."""
    n = len(values)
    if n == 0:
        return np.nan, (np.nan, np.nan), np.nan
    mean = float(np.mean(values))
    if n < MIN_FOR_CI:
        return mean, (np.nan, np.nan), np.nan
    _, idx = np.unique(clusters, return_inverse=True)
    total, count = np.bincount(idx, weights=values), np.bincount(idx)
    k = len(total)
    se = float(np.sqrt(((total - mean * count) ** 2).sum() * k / max(k - 1, 1)) / n)
    if k > BOOTSTRAP_UP_TO:
        z = norm.ppf(0.5 + level / 2)
        return mean, (mean - z * se, mean + z * se), se
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, k, (n_boot, k))
    stats = total[draws].sum(axis=1) / count[draws].sum(axis=1)
    lo, hi = np.quantile(stats, [(1 - level) / 2, (1 + level) / 2])
    return mean, (float(lo), float(hi)), se


def bets_needed(sd: float, edge: float, level: float = 0.95, power: float = 0.80) -> int | None:
    """Apuestas para distinguir de 0 una ventaja `edge` el 80 % de las veces."""
    if not np.isfinite(sd) or sd <= 0:
        return None
    return int(np.ceil(((norm.ppf(0.5 + level / 2) + norm.ppf(power)) * sd / edge) ** 2))


def _bounds(mean: float, se: float, level: float, comparisons: int) -> tuple[float, float]:
    z = norm.ppf(1 - (1 - level) / (2 * max(comparisons, 1)))
    return mean - z * se, mean + z * se


def evidence(n: int, yield_: float, yield_ci: tuple, yield_se: float, n_clv: int, clv: float,
             clv_ci: tuple, clv_se: float, config: AppConfig, comparisons: int = 1) -> str:
    if n == 0:
        return "sin_datos"
    if n < config.validation.min_signals:
        return "insuficiente"
    level = config.evaluation.confidence_level
    y_lo, y_hi = _bounds(yield_, yield_se, level, comparisons)
    y_lo, y_hi = min(y_lo, yield_ci[0]), max(y_hi, yield_ci[1])  # manda el más prudente
    if y_hi < 0:
        return "pierde"
    if n >= config.evaluation.min_bets_per_market and y_lo > 0:
        return "rentable"
    if n_clv >= config.validation.min_signals:
        c_lo = min(_bounds(clv, clv_se, level, comparisons)[0], clv_ci[0])
        if c_lo > 0:
            return "prometedor"
    return "sin_demostrar"


def summarize(bets: pd.DataFrame, config: AppConfig, comparisons: int = 1) -> dict:
    """Resumen de apuestas LIQUIDADAS (sin nulas)."""
    ev = config.evaluation
    b = bets.sort_values(["match_date", "match_id"], kind="mergesort")
    n = len(b)
    profit = (b["odds"] * b["y"] - 1).to_numpy(dtype=float)
    args = (ev.bootstrap_samples, config.model.seed, ev.confidence_level)
    y, y_ci, y_se = cluster_mean(profit, b["match_id"].to_numpy(), *args)
    c = b[b["clv"].notna()]
    clv, clv_ci, clv_se = cluster_mean(c["clv"].to_numpy(dtype=float), c["match_id"].to_numpy(), *args)
    sd = float(profit.std(ddof=1)) if n > 1 else np.nan
    return {
        "apuestas": n, "partidos": int(b["match_id"].nunique()),
        "cuota_media": float(b["odds"].mean()) if n else np.nan,
        "ev_previsto": float(b["ev"].mean()) if n else np.nan,
        "aciertos_previstos": float(b["p"].mean()) if n else np.nan,
        "aciertos": float(b["y"].mean()) if n else np.nan,
        "beneficio_u": float(profit.sum()), "yield": y, "yield_lo": y_ci[0], "yield_hi": y_ci[1],
        "n_clv": len(c), "clv": clv, "clv_lo": clv_ci[0], "clv_hi": clv_ci[1],
        "drawdown_u": max_drawdown(profit, 0.0)[0],
        "apuestas_necesarias": bets_needed(sd, config.validation.target_edge, ev.confidence_level),
        "evidencia": evidence(n, y, y_ci, y_se, len(c), clv, clv_ci, clv_se, config, comparisons)}


def grouped(bets: pd.DataFrame, by: str | list[str], config: AppConfig) -> list[dict]:
    """Una fila por grupo. El criterio se endurece según cuántos grupos con muestra hay."""
    keys = [by] if isinstance(by, str) else by
    if bets.empty:
        return []
    sizes = bets.groupby(keys).size()
    k = int((sizes >= config.validation.min_signals).sum())
    return [dict(zip(keys, key)) | summarize(g, config, k) for key, g in bets.groupby(keys)]


# ------------------------------------------------------------------ calibración
def logit_fit(p: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    """(a, b) que mejor ajustan logit(P(y = 1)) = a + b · logit(p)."""
    p = np.clip(np.asarray(p, dtype=float), 1e-6, 1 - 1e-6)
    X = np.column_stack([np.ones(len(p)), np.log(p / (1 - p))])

    def loglik(b: np.ndarray) -> float:
        eta = X @ b
        return float((y * eta - np.logaddexp(0, eta)).sum())

    beta = np.array([0.0, 1.0])
    for _ in range(50):
        mu = expit(X @ beta)
        hess = X.T @ (X * (mu * (1 - mu))[:, None])
        step = np.linalg.solve(hess, X.T @ (y - mu))
        now = loglik(beta)
        # Con probabilidades muy malas el paso completo se pasa de largo: se acorta.
        while np.abs(step).max() > 1e-10 and loglik(beta + step) < now:
            step = step / 2
        beta = beta + step
        if np.abs(step).max() < 1e-10:
            break
    return float(beta[0]), float(beta[1])


def calibration(p: np.ndarray, y: np.ndarray, clusters: np.ndarray, bins: int, level: float) -> dict:
    """Desvío medio, ECE y pendiente de calibración (logit), con errores por partido.

    Pendiente 1 = bien calibrado; por debajo de 1 = probabilidades demasiado extremas.
    """
    p = np.clip(np.asarray(p, dtype=float), 1e-6, 1 - 1e-6)
    y = np.asarray(y, dtype=float)
    _, idx = np.unique(clusters, return_inverse=True)
    z = norm.ppf(0.5 + level / 2)
    d = p - y
    bias = float(d.mean())
    bias_se = float(np.sqrt((np.bincount(idx, weights=d - bias) ** 2).sum()) / len(d))
    which = np.minimum((p * bins).astype(int), bins - 1)
    count = np.bincount(which, minlength=bins)
    ok = count > 0
    mean_p = np.bincount(which, weights=p, minlength=bins)[ok] / count[ok]
    freq = np.bincount(which, weights=y, minlength=bins)[ok] / count[ok]
    X = np.column_stack([np.ones(len(p)), np.log(p / (1 - p))])
    beta = np.array(logit_fit(p, y))
    mu = expit(X @ beta)
    score = X * (y - mu)[:, None]
    per = np.column_stack([np.bincount(idx, weights=score[:, j]) for j in (0, 1)])
    inv = np.linalg.inv(X.T @ (X * (mu * (1 - mu))[:, None]))
    slope_se = float(np.sqrt((inv @ (per.T @ per) @ inv)[1, 1]))
    return {"desvio": bias, "desvio_lo": bias - z * bias_se, "desvio_hi": bias + z * bias_se,
            "ece": float((count[ok] * np.abs(mean_p - freq)).sum() / count.sum()),
            "pendiente": float(beta[1]), "pendiente_lo": float(beta[1]) - z * slope_se,
            "pendiente_hi": float(beta[1]) + z * slope_se,
            "curva": [[float(a), float(b), int(c)] for a, b, c in zip(mean_p, freq, count[ok])]}


def calibration_problem(cal: dict, config: AppConfig) -> str | None:
    """Texto del problema si el desvío es grande Y no puede ser azar."""
    v = config.validation
    out = []
    if abs(cal["desvio"]) > v.max_bias and not cal["desvio_lo"] <= 0 <= cal["desvio_hi"]:
        out.append(f"se {'pasa' if cal['desvio'] > 0 else 'queda corto'} "
                   f"{abs(cal['desvio']) * 100:.1f} puntos de media".replace(".", ","))
    if abs(cal["pendiente"] - 1) > v.max_slope_error and not (
            cal["pendiente_lo"] <= 1 <= cal["pendiente_hi"]):
        out.append("exagera los favoritos y las sorpresas" if cal["pendiente"] < 1
                   else "es demasiado tímido con los favoritos")
    return " y ".join(out) or None


# ------------------------------------------------------------------ bankroll
def bankroll_curve(bets: pd.DataFrame, config: AppConfig) -> dict:
    """Bankroll simulado con tus reglas de stake (Kelly fraccional, tope por apuesta y por día).

    Las apuestas de un día se calculan con el bankroll de la mañana y se cobran al acabar.
    """
    s, start = config.staking, config.bankroll.initial
    bank, curve, staked = start, [], 0.0
    b = bets.sort_values(["match_date", "match_id"], kind="mergesort")
    edge = (b["p"] * b["odds"] - 1) / (b["odds"] - 1)
    frac = np.minimum(np.clip(edge, 0, None) * s.kelly_fraction, s.max_stake_pct)
    profit = b["odds"] * b["y"] - 1
    for day, rows in pd.DataFrame({"d": b["match_date"], "f": frac, "r": profit}).groupby("d"):
        f = rows["f"].to_numpy()
        if f.sum() > s.max_daily_exposure_pct:
            f = f * s.max_daily_exposure_pct / f.sum()
        staked += bank * f.sum()
        bank += bank * float(f @ rows["r"].to_numpy())
        curve.append([str(day)[:10], bank])
    pnl = np.diff([start, *(v for _, v in curve)])
    dd = max_drawdown(pnl, start)
    return {"curva": curve, "final": bank, "roi": bank / start - 1, "apostado": staked,
            "drawdown_pct": dd[1]}
