"""Modelo de goles: Poisson con corrección Dixon-Coles de marcadores bajos.

log λ_local     = μ + localía + ataque[local] − defensa[visitante] + β_desc·d
log λ_visitante = μ +           ataque[vis.]  − defensa[local]     − β_desc·d
  d = diferencia de días de descanso (local − visitante), truncada a ±cap y /cap.
Ataque y defensa: prior normal N(0, prior_sd²) = regularización bayesiana que
encoge hacia la media de la liga (equipos con poca muestra, ascendidos).
Pesos por decaimiento temporal con semivida configurable. ρ (Dixon-Coles) se
estima después, por máxima verosimilitud perfilada.
Con xg_weight > 0, el objetivo de cada partido mezcla goles y xG cuando los dos
equipos tienen muestra de xG suficiente (cuasi-verosimilitud Poisson).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from scipy.optimize import minimize, minimize_scalar
from scipy.stats import poisson

from footvalue.schemas.config import ModelConfig


def decay_weights(dates: pd.Series, as_of: pd.Timestamp, half_life_days: float) -> np.ndarray:
    age = (as_of - dates).dt.days.to_numpy(dtype=float)
    return np.power(0.5, age / half_life_days)


def rest_feature(rest_home: np.ndarray, rest_away: np.ndarray, cap: int) -> np.ndarray:
    diff = np.nan_to_num(rest_home, nan=cap) - np.nan_to_num(rest_away, nan=cap)
    return np.clip(diff, -cap, cap) / cap


def dc_tau(hg: np.ndarray, ag: np.ndarray, lh: np.ndarray, la: np.ndarray, rho: float) -> np.ndarray:
    tau = np.ones_like(lh, dtype=float)
    m00 = (hg == 0) & (ag == 0)
    m01 = (hg == 0) & (ag == 1)
    m10 = (hg == 1) & (ag == 0)
    m11 = (hg == 1) & (ag == 1)
    tau[m00] = 1 - lh[m00] * la[m00] * rho
    tau[m01] = 1 + lh[m01] * rho
    tau[m10] = 1 + la[m10] * rho
    tau[m11] = 1 - rho
    return tau


@dataclass
class GoalsModel:
    team_index: dict[int, int]
    mu: float
    home: float
    beta_rest: float
    rho: float
    att: np.ndarray
    dfn: np.ndarray
    rest_cap: int
    max_goals: int
    n_train: int
    extra: dict = field(default_factory=dict)

    def _team(self, team_id: int) -> tuple[float, float]:
        i = self.team_index.get(int(team_id))
        return (0.0, 0.0) if i is None else (self.att[i], self.dfn[i])

    def components(self, home_id: int, away_id: int, rest_home: float, rest_away: float) -> dict:
        """Contribuciones a log λ (para explicar el precio en la ficha de decisión)."""
        ah, dh = self._team(home_id)
        aa, da = self._team(away_id)
        r = float(rest_feature(np.array([rest_home]), np.array([rest_away]), self.rest_cap)[0])
        return {"base": self.mu, "localía": self.home, "ataque_local": ah, "defensa_local": dh,
                "ataque_visitante": aa, "defensa_visitante": da, "descanso": self.beta_rest * r}

    def rates(self, home_id: int, away_id: int, rest_home: float = np.nan,
              rest_away: float = np.nan) -> tuple[float, float]:
        c = self.components(home_id, away_id, rest_home, rest_away)
        lh = np.exp(c["base"] + c["localía"] + c["ataque_local"] - c["defensa_visitante"] + c["descanso"])
        la = np.exp(c["base"] + c["ataque_visitante"] - c["defensa_local"] - c["descanso"])
        return float(lh), float(la)

    def rates_vec(self, home_ids, away_ids, rest_home=None, rest_away=None):
        """Versión vectorizada de `rates` (equipos desconocidos = media de la liga)."""
        def lookup(ids, arr):
            idx = np.array([self.team_index.get(int(t), -1) for t in ids])
            return np.where(idx >= 0, arr[np.maximum(idx, 0)], 0.0)
        n = len(home_ids)
        rh = np.full(n, np.nan) if rest_home is None else np.asarray(rest_home, dtype=float)
        ra = np.full(n, np.nan) if rest_away is None else np.asarray(rest_away, dtype=float)
        r = self.beta_rest * rest_feature(rh, ra, self.rest_cap)
        lh = np.exp(self.mu + self.home + lookup(home_ids, self.att) - lookup(away_ids, self.dfn) + r)
        la = np.exp(self.mu + lookup(away_ids, self.att) - lookup(home_ids, self.dfn) - r)
        return lh, la

    def score_matrix(self, lh: float, la: float) -> np.ndarray:
        g = np.arange(self.max_goals + 1)
        m = np.outer(poisson.pmf(g, lh), poisson.pmf(g, la))
        m[0, 0] *= 1 - lh * la * self.rho
        m[0, 1] *= 1 + lh * self.rho
        m[1, 0] *= 1 + la * self.rho
        m[1, 1] *= 1 - self.rho
        return m / m.sum()

    def market_probs(self, lh: float, la: float, total_lines: list[float]) -> dict:
        m = self.score_matrix(lh, la)
        hg, ag = np.indices(m.shape)
        out = {"home": float(m[hg > ag].sum()), "draw": float(np.trace(m)),
               "away": float(m[hg < ag].sum())}
        for line in total_lines:
            out[f"over_{line}"] = float(m[hg + ag > line].sum())
        return out


def _targets(train: pd.DataFrame, cfg: ModelConfig, w: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    yh = train["hg"].to_numpy(dtype=float)
    ya = train["ag"].to_numpy(dtype=float)
    alpha = cfg.xg_weight
    if alpha <= 0 or train["hxg"].isna().all():
        return yh, ya
    has = train["hxg"].notna() & train["axg"].notna()
    counts = pd.concat([train.loc[has, "home_id"], train.loc[has, "away_id"]]).value_counts()
    enough = (train["home_id"].map(counts).fillna(0) >= cfg.xg_min_matches) & \
             (train["away_id"].map(counts).fillna(0) >= cfg.xg_min_matches) & has
    use = enough.to_numpy()
    yh = np.where(use, (1 - alpha) * yh + alpha * train["hxg"].to_numpy(dtype=float), yh)
    ya = np.where(use, (1 - alpha) * ya + alpha * train["axg"].to_numpy(dtype=float), ya)
    return yh, ya


def fit_goals(train: pd.DataFrame, as_of: pd.Timestamp, cfg: ModelConfig,
              warm: GoalsModel | None = None) -> GoalsModel:
    """Ajusta con partidos estrictamente anteriores a `as_of` (lo garantiza quien llama)."""
    gcfg = cfg.goals
    train = train[train["hg"].notna() & train["ag"].notna()]
    w = decay_weights(train["match_date"], as_of, cfg.time_decay_half_life_days)
    keep = w >= cfg.min_weight
    train, w = train[keep], w[keep]
    teams = np.unique(np.concatenate([train["home_id"].to_numpy(), train["away_id"].to_numpy()]))
    index = {int(t): i for i, t in enumerate(teams)}
    n_t = len(teams)
    h = train["home_id"].map(index).to_numpy()
    a = train["away_id"].map(index).to_numpy()
    yh, ya = _targets(train, cfg, w)
    rd = (rest_feature(train["rest_home"].to_numpy(dtype=float),
                       train["rest_away"].to_numpy(dtype=float), gcfg.rest_cap_days)
          if gcfg.use_rest else np.zeros(len(train)))
    prec = 1.0 / gcfg.prior_sd ** 2

    def unpack(theta):
        return theta[0], theta[1], theta[2], theta[3:3 + n_t], theta[3 + n_t:]

    def nll(theta):
        mu, home, br, att, dfn = unpack(theta)
        eh = mu + home + att[h] - dfn[a] + br * rd
        ea = mu + att[a] - dfn[h] - br * rd
        lh, la = np.exp(eh), np.exp(ea)
        f = -np.sum(w * (yh * eh - lh + ya * ea - la)) + 0.5 * prec * (att @ att + dfn @ dfn)
        rh, ra = w * (yh - lh), w * (ya - la)  # d(loglik)/d eta
        g = np.empty_like(theta)
        g[0] = -(rh.sum() + ra.sum())
        g[1] = -rh.sum()
        g[2] = -(rh * rd).sum() + (ra * rd).sum() if gcfg.use_rest else 0.0
        g_att = np.bincount(h, rh, n_t) + np.bincount(a, ra, n_t)
        g_def = -np.bincount(a, rh, n_t) - np.bincount(h, ra, n_t)
        g[3:3 + n_t] = -g_att + prec * att
        g[3 + n_t:] = -g_def + prec * dfn
        return f, g

    theta0 = np.zeros(3 + 2 * n_t)
    theta0[0] = np.log(max(np.average(np.concatenate([yh, ya]),
                                      weights=np.concatenate([w, w])), 0.1))
    theta0[1] = 0.25
    if warm is not None:
        theta0[0], theta0[1], theta0[2] = warm.mu, warm.home, warm.beta_rest
        for t, i in index.items():
            j = warm.team_index.get(t)
            if j is not None:
                theta0[3 + i], theta0[3 + n_t + i] = warm.att[j], warm.dfn[j]
    bounds = [(None, None)] * len(theta0)
    if not gcfg.use_rest:
        bounds[2] = (0.0, 0.0)
    res = minimize(nll, theta0, jac=True, method="L-BFGS-B", bounds=bounds,
                   options={"maxiter": 500, "gtol": 1e-6})
    mu, home, br, att, dfn = unpack(res.x)

    rho = 0.0
    if cfg.dixon_coles:
        lh = np.exp(mu + home + att[h] - dfn[a] + br * rd)
        la = np.exp(mu + att[a] - dfn[h] - br * rd)
        gi, ai = np.rint(yh).astype(int), np.rint(ya).astype(int)
        lo, hi = gcfg.rho_bounds
        low_mask = (gi <= 1) & (ai <= 1)
        # cotas que mantienen τ > 0 en los marcadores afectados
        m00 = (gi == 0) & (ai == 0)
        cap00 = float(np.min(1 / (lh[m00] * la[m00]))) if m00.any() else np.inf
        lim_hi = min(hi, 0.999, cap00 - 1e-6)
        lim_lo = max(lo, -1 / max(lh.max(), la.max()) + 1e-6)

        def neg(r):
            tau = dc_tau(gi[low_mask], ai[low_mask], lh[low_mask], la[low_mask], r)
            return -np.sum(w[low_mask] * np.log(np.maximum(tau, 1e-12)))

        rho = float(minimize_scalar(neg, bounds=(lim_lo, lim_hi), method="bounded",
                                    options={"xatol": 1e-5}).x)
    return GoalsModel(index, float(mu), float(home), float(br), rho, att.copy(), dfn.copy(),
                      gcfg.rest_cap_days, cfg.max_count, len(train),
                      {"converged": bool(res.success), "iterations": int(res.nit)})
