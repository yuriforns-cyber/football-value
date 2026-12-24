"""Modelos de conteo por equipo y partido: tarjetas y córners (binomial negativa NB2).

Regresión NB2 penalizada: log μ = offset + Xβ + Σ efectos de grupo; cada grupo
lleva un prior normal N(0, sd²) (encogimiento). Una fila por equipo y partido.

Tarjetas: y = amarillas·c_am + rojas·c_roja (config cards_counting; la convención
de doble amarilla depende de la liga, ver leagues[].yellow_includes_second_yellow).
  offset  = log(faltas esperadas relativas) = log(faltas del equipo / media) +
            log(faltas provocadas por el rival / media), con decaimiento temporal.
  X       = [intercepto, local, estado esperado (λ_rival − λ_propio)].
  grupos  = equipo (propensión), rival (provoca), árbitro (media) y
            árbitro × local (sesgo local/visitante).
  Contexto de competición: el modelo se ajusta por liga (intercepto propio).
Córners: X = [intercepto, local, estado esperado]; offset = ritmo (tiros a favor
del equipo y en contra del rival, relativos a la liga); grupos = equipo y rival.
El total del partido = convolución de las dos NB (independencia condicional).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import digamma, gammaln
from scipy.stats import nbinom

from footvalue.models.goals import GoalsModel, decay_weights
from footvalue.schemas.config import AppConfig


# --------------------------------------------------------------- puntos de tarjeta
def card_points(yellow, red, leagues, config: AppConfig):
    """Puntos de tarjeta según la regla de liquidación (Winamax: amarilla 1, roja 2,
    doble amarilla 3). football-data no cuenta en Inglaterra/Escocia la primera
    amarilla de una doble amarilla: se suma cuota_doble_amarilla × rojas × peso de
    la amarilla (corrección media, porque la fuente no distingue el tipo de roja)."""
    cc = config.cards_counting
    pts = yellow * cc.yellow + red * cc.red
    share = cc.uk_second_yellow_share
    if share:
        uk = pd.Series(leagues).map(
            lambda code: not config.league(code).yellow_includes_second_yellow).to_numpy()
        pts = pts + np.where(uk, share * cc.yellow * red, 0.0)
    return pts


def league_over_rates(train: pd.DataFrame, total: pd.Series, lines: list[float],
                      as_of: pd.Timestamp) -> dict[float, float]:
    """Frecuencia de cada over en los 365 días previos a `as_of` (NaN con menos de 30 partidos)."""
    recent = total[(train["match_date"] >= as_of - pd.Timedelta(days=365)) & total.notna()]
    if len(recent) < 30:
        return {line: np.nan for line in lines}
    return {line: float((recent > line).mean()) for line in lines}


# --------------------------------------------------------------- NB2 penalizada
@dataclass
class Group:
    idx: np.ndarray       # nivel de cada fila (n,)
    n_levels: int
    prior_sd: float


def nb_loglik_terms(y, mu, alpha):
    r = 1.0 / alpha
    return (gammaln(y + r) - gammaln(r) - gammaln(y + 1) + r * np.log(r / (r + mu))
            + y * np.log(mu / (r + mu)))


def nb_objective(theta: np.ndarray, y: np.ndarray, X: np.ndarray, offset: np.ndarray,
                 groups: list[Group], w: np.ndarray) -> tuple[float, np.ndarray]:
    """−log-verosimilitud ponderada + penalización normal; gradiente analítico.
    θ = [β (p), efectos de cada grupo..., log α]."""
    p = X.shape[1]
    beta, k = theta[:p], p
    eta = offset + X @ beta
    effects = []
    for g in groups:
        e = theta[k:k + g.n_levels]
        effects.append(e)
        eta = eta + e[g.idx]
        k += g.n_levels
    mu = np.exp(np.clip(eta, -20, 20))
    alpha = np.exp(theta[-1])
    r = 1.0 / alpha
    f = -np.sum(w * nb_loglik_terms(y, mu, alpha))
    d_eta = w * (y - mu) / (1 + alpha * mu)
    grad = np.empty_like(theta)
    grad[:p] = -(X.T @ d_eta)
    k = p
    for g, e in zip(groups, effects):
        prec = 1 / g.prior_sd ** 2
        f += 0.5 * prec * (e @ e)
        grad[k:k + g.n_levels] = -np.bincount(g.idx, d_eta, g.n_levels) + prec * e
        k += g.n_levels
    d_r = digamma(y + r) - digamma(r) + np.log(r / (r + mu)) + (mu - y) / (r + mu)
    grad[-1] = np.sum(w * d_r * r)
    return f, grad


def fit_nb(y: np.ndarray, X: np.ndarray, offset: np.ndarray, groups: list[Group],
           w: np.ndarray, theta0: np.ndarray | None = None) -> tuple[np.ndarray, dict]:
    """Ajuste por L-BFGS-B. Devuelve θ = [β (p), efectos de cada grupo..., log α]."""
    n_par = X.shape[1] + sum(g.n_levels for g in groups) + 1
    if theta0 is None or len(theta0) != n_par:
        theta0 = np.zeros(n_par)
        theta0[0] = np.log(max(np.average(y, weights=w), 0.05))
        theta0[-1] = np.log(0.1)
    bounds = [(None, None)] * (n_par - 1) + [(np.log(1e-4), np.log(10.0))]
    res = minimize(nb_objective, theta0, args=(y, X, offset, groups, w), jac=True,
                   method="L-BFGS-B", bounds=bounds, options={"maxiter": 500, "gtol": 1e-6})
    return res.x, {"converged": bool(res.success), "iterations": int(res.nit)}


def nb_pmf(mu: float, alpha: float, max_count: int) -> np.ndarray:
    r = 1.0 / alpha
    pmf = nbinom.pmf(np.arange(max_count + 1), r, r / (r + mu))
    return pmf / pmf.sum()


def total_over_probs(mu_h: float, mu_a: float, alpha: float, lines: list[float],
                     max_count: int) -> dict[float, float]:
    total = np.convolve(nb_pmf(mu_h, alpha, max_count), nb_pmf(mu_a, alpha, max_count))
    ks = np.arange(len(total))
    return {line: float(total[ks > line].sum()) for line in lines}


# --------------------------------------------------------------- utilidades de features
def _levels(values: pd.Series) -> tuple[dict, np.ndarray]:
    uniq = pd.unique(values.dropna())
    index = {v: i for i, v in enumerate(uniq)}
    return index, values.map(index).fillna(len(uniq)).to_numpy(dtype=int)


def side_rows(train: pd.DataFrame, own: dict[str, str]) -> pd.DataFrame:
    """Partidos -> filas por equipo. `own`: nombre canónico -> (col local, col visitante)."""
    rows = []
    for side, team, opp in (("home", "home_id", "away_id"), ("away", "away_id", "home_id")):
        d = pd.DataFrame({"match_id": train["match_id"].to_numpy(),
                          "match_date": train["match_date"].to_numpy(),
                          "team": train[team].to_numpy(), "opp": train[opp].to_numpy(),
                          "is_home": float(side == "home"),
                          "referee_id": train["referee_id"].to_numpy()})
        for name, (hcol, acol) in own.items():
            d[name] = train[hcol if side == "home" else acol].to_numpy(dtype=float)
            d[f"{name}_against"] = train[acol if side == "home" else hcol].to_numpy(dtype=float)
        rows.append(d)
    return pd.concat(rows, ignore_index=True)


def weighted_rates(rows: pd.DataFrame, col: str, w: np.ndarray, key: str) -> tuple[dict, float]:
    ok = rows[col].notna().to_numpy()
    if not ok.any():
        return {}, np.nan
    sub, ww = rows.loc[ok], w[ok]
    league = float(np.average(sub[col], weights=ww))
    num = pd.Series(sub[col].to_numpy() * ww).groupby(sub[key].to_numpy()).sum()
    den = pd.Series(ww).groupby(sub[key].to_numpy()).sum()
    return (num / den).to_dict(), league


def _rel_log(values: pd.Series, rates: dict, league: float) -> np.ndarray:
    if not rates or not np.isfinite(league) or league <= 0:
        return np.zeros(len(values))
    r = values.map(rates).to_numpy(dtype=float)
    return np.where(np.isfinite(r) & (r > 0), np.log(np.maximum(r, 1e-6) / league), 0.0)


# --------------------------------------------------------------- modelo genérico
@dataclass
class CountModel:
    kind: str
    beta: np.ndarray
    effects: dict[str, tuple[dict, np.ndarray]]
    alpha: float
    rates: dict[str, tuple[dict, float]]
    max_count: int
    n_train: int
    extra: dict = field(default_factory=dict)

    def _effect(self, name: str, key) -> float:
        index, values = self.effects.get(name, ({}, np.array([])))
        i = index.get(key)
        return float(values[i]) if i is not None else 0.0

    def side_components(self, team, opp, is_home: bool, state: float, referee) -> dict:
        c = {"base": float(self.beta[0]), "localía": float(self.beta[1]) * is_home,
             "estado_de_juego": float(self.beta[2]) * state,
             "equipo": self._effect("team", team), "rival": self._effect("opp", opp)}
        if self.kind == "cards":
            c["árbitro"] = self._effect("referee", referee)
            c["árbitro_sesgo_local"] = self._effect("referee_home", referee) if is_home else 0.0
        for name, (rates, league) in self.rates.items():
            subject = team if name.endswith("_for") else opp
            c[f"ritmo_{name}"] = float(_rel_log(pd.Series([subject]), rates, league)[0])
        return c

    def means(self, home_id, away_id, lam_h: float, lam_a: float, referee=None) -> tuple[float, float]:
        ch = self.side_components(home_id, away_id, True, lam_a - lam_h, referee)
        ca = self.side_components(away_id, home_id, False, lam_h - lam_a, referee)
        return float(np.exp(sum(ch.values()))), float(np.exp(sum(ca.values())))

    def over_probs(self, home_id, away_id, lam_h, lam_a, lines, referee=None) -> dict[float, float]:
        mh, ma = self.means(home_id, away_id, lam_h, lam_a, referee)
        return total_over_probs(mh, ma, self.alpha, lines, self.max_count)


def _state(rows: pd.DataFrame, goals: GoalsModel) -> np.ndarray:
    """Déficit esperado del equipo (λ_rival − λ_propio) según el modelo de goles."""
    home = rows["is_home"].to_numpy() == 1
    hid = np.where(home, rows["team"], rows["opp"])
    aid = np.where(home, rows["opp"], rows["team"])
    lh, la = goals.rates_vec(hid, aid)
    return np.where(home, la - lh, lh - la)


def fit_count_model(kind: str, train: pd.DataFrame, as_of: pd.Timestamp, goals: GoalsModel,
                    config: AppConfig, warm: CountModel | None = None) -> CountModel | None:
    mcfg = config.model
    if kind == "cards":
        train = train.assign(hcards=card_points(train["hy"], train["hr"], train["league"], config),
                             acards=card_points(train["ay"], train["ar"], train["league"], config))
        own = {"y": ("hcards", "acards"), "fouls": ("hf", "af")}
    else:
        own = {"y": ("hc", "ac"), "shots": ("hs", "as_")}
    rows = side_rows(train, own)
    w_all = decay_weights(rows["match_date"], as_of, mcfg.time_decay_half_life_days)
    keep = (w_all >= mcfg.min_weight) & rows["y"].notna().to_numpy()
    rows, w = rows[keep].reset_index(drop=True), w_all[keep]
    if len(rows) < 200:
        return None

    rates: dict[str, tuple[dict, float]] = {}
    offset = np.zeros(len(rows))
    stat = "fouls" if kind == "cards" else "shots"
    use = mcfg.cards.use_fouls_offset if kind == "cards" else mcfg.corners.use_pace
    if use:
        r_for, lg_for = weighted_rates(rows, stat, w, "team")
        r_against, lg_against = weighted_rates(rows, f"{stat}_against", w, "team")
        rates = {f"{stat}_for": (r_for, lg_for), f"{stat}_against": (r_against, lg_against)}
        offset = _rel_log(rows["team"], r_for, lg_for) + _rel_log(rows["opp"], r_against, lg_against)

    X = np.column_stack([np.ones(len(rows)), rows["is_home"].to_numpy(), _state(rows, goals)])
    sd = mcfg.cards.prior_sd_team if kind == "cards" else mcfg.corners.prior_sd_team
    team_ix, team_idx = _levels(rows["team"])
    opp_ix, opp_idx = _levels(rows["opp"])
    groups = [Group(team_idx, len(team_ix) + 1, sd), Group(opp_idx, len(opp_ix) + 1, sd)]
    names = [("team", team_ix), ("opp", opp_ix)]
    if kind == "cards":
        ref_ix, ref_idx = _levels(rows["referee_id"])
        ref_home_idx = np.where(rows["is_home"].to_numpy() == 1, ref_idx, len(ref_ix))
        groups += [Group(ref_idx, len(ref_ix) + 1, mcfg.cards.prior_sd_referee),
                   Group(ref_home_idx, len(ref_ix) + 1, mcfg.cards.prior_sd_referee)]
        names += [("referee", ref_ix), ("referee_home", ref_ix)]

    theta0 = None
    if warm is not None:  # solo β y α: los niveles de los grupos cambian entre ajustes
        theta0 = np.zeros(X.shape[1] + sum(g.n_levels for g in groups) + 1)
        theta0[:X.shape[1]] = warm.beta
        theta0[-1] = np.log(warm.alpha)
    theta, info = fit_nb(rows["y"].to_numpy(dtype=float), X, offset, groups, w, theta0)
    p, k = X.shape[1], X.shape[1]
    effects = {}
    for (name, index), g in zip(names, groups):
        effects[name] = (index, theta[k:k + g.n_levels])
        k += g.n_levels
    return CountModel(kind, theta[:p].copy(), effects, float(np.exp(theta[-1])), rates,
                      mcfg.max_count, len(rows), info)
