"""Liga SINTÉTICA (MOCK) para tests del modelo: fuerzas conocidas, semilla fija.

No son datos reales. Sirve para comprobar que el modelo recupera parámetros
conocidos, que no hay fuga temporal y que la salida es determinista.
"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from footvalue.models.dataset import column_registry, odds_col

TRUE_HOME = 0.25
TRUE_MU = 0.1


def _round_robin(n: int) -> list[list[tuple[int, int]]]:
    teams = list(range(n))
    rounds = []
    for r in range(n - 1):
        pairs = [(teams[i], teams[n - 1 - i]) for i in range(n // 2)]
        rounds.append([(a, b) if r % 2 == 0 else (b, a) for a, b in pairs])
        teams = [teams[0]] + [teams[-1]] + teams[1:-1]
    return rounds + [[(b, a) for a, b in rnd] for rnd in rounds]


def synthetic_league(seed: int = 7, n_teams: int = 10, first_season: int = 2019,
                     n_seasons: int = 4, league: str = "E0") -> tuple[pd.DataFrame, dict]:
    rng = np.random.default_rng(seed)
    att = rng.normal(0, 0.3, n_teams)
    dfn = rng.normal(0, 0.3, n_teams)
    card_prone = rng.normal(0, 0.2, n_teams)
    ref_eff = rng.normal(0, 0.25, 6)
    ids = np.arange(101, 101 + n_teams)
    rows, mid = [], 1
    for s in range(n_seasons):
        start = date(first_season + s, 8, 10)
        season = f"{first_season + s}-{first_season + s + 1}"
        for r, rnd in enumerate(_round_robin(n_teams)):
            day = start + timedelta(days=7 * r)
            for h, a in rnd:
                lh = np.exp(TRUE_MU + TRUE_HOME + att[h] - dfn[a])
                la = np.exp(TRUE_MU + att[a] - dfn[h])
                hg, ag = rng.poisson(lh), rng.poisson(la)
                ref = int(rng.integers(0, 6))
                hy = rng.poisson(np.exp(0.6 + card_prone[h] + ref_eff[ref]))
                ay = rng.poisson(np.exp(0.7 + card_prone[a] + ref_eff[ref]))
                hs = rng.poisson(12 * np.exp(att[h]))
                as_ = rng.poisson(10 * np.exp(att[a]))
                ph = _p1x2(lh, la)
                row = {"match_id": mid, "league": league, "season": season,
                       "match_date": pd.Timestamp(day), "home_id": int(ids[h]),
                       "away_id": int(ids[a]), "referee_id": 900 + ref,
                       "rest_home": 7.0, "rest_away": 7.0,
                       "hg": hg, "ag": ag, "hs": hs, "as_": as_,
                       "hst": rng.binomial(hs, 0.35), "ast": rng.binomial(as_, 0.35),
                       "hc": rng.poisson(5.5 * np.exp(att[h] / 2)),
                       "ac": rng.poisson(4.5 * np.exp(att[a] / 2)),
                       "hf": rng.poisson(11), "af": rng.poisson(12), "hy": hy, "ay": ay,
                       "hr": rng.binomial(1, 0.05), "ar": rng.binomial(1, 0.06)}
                for kind, noise in (("pre_closing", 0.04), ("closing", 0.02)):
                    p = np.clip(ph * np.exp(rng.normal(0, noise, 3)), 0.01, None)
                    p = p / p.sum()
                    for sel, pi in zip(("home", "draw", "away"), p):
                        row[odds_col("pinnacle", kind, sel)] = round(1 / (pi * 1.03), 3)
                rows.append(row)
                mid += 1
    df = pd.DataFrame(rows)
    for col in column_registry():
        if col not in df.columns:
            df[col] = np.nan
    truth = {"att": dict(zip(ids, att)), "dfn": dict(zip(ids, dfn)), "home": TRUE_HOME}
    return df[list(column_registry())], truth


def _p1x2(lh: float, la: float) -> np.ndarray:
    from scipy.stats import poisson

    g = np.arange(11)
    m = np.outer(poisson.pmf(g, lh), poisson.pmf(g, la))
    hg, ag = np.indices(m.shape)
    return np.array([m[hg > ag].sum(), np.trace(m), m[hg < ag].sum()])
