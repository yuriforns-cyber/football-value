"""Modelo de ganador: Elo general + Elo por superficie, comparado con el mercado (ADR 0012).

Los ratings avanzan por DÍAS: todos los partidos de una fecha se predicen antes de aprender
de ninguno de ellos. Los pesos de cada año se estiman solo con años anteriores. Los partidos
sin terminar (retiradas, walkover) no enseñan ni puntúan.

No hay riesgo de colar el resultado por el orden ganador-perdedor del fichero: el modelo no
tiene constante y es simétrico, P(A gana a B) = 1 − P(B gana a A).
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

from footvalue.schemas.config import AppConfig
from footvalue.tennis.files import TennisData

FILE_NAME = "tennis.json"
START = 1500.0
K_GRID = (120.0, 180.0, 250.0, 350.0)  # paso inicial del rating; se elige con años anteriores
SCALE = math.log(10) / 400
RIDGE = 1e-3
EPS = 1e-9


def _step(k: float, played: int) -> float:
    return k / (played + 5) ** 0.4


def ratings(df: pd.DataFrame, k: float) -> tuple[np.ndarray, dict]:
    """(por partido: ventaja general y en la superficie del ganador, y partidos del que menos
    tenía, todo ANTES de jugar; estado final)."""
    overall: dict = defaultdict(lambda: START)
    surface: dict = defaultdict(lambda: START)
    n_all: dict = defaultdict(int)
    n_surf: dict = defaultdict(int)
    last: dict = {}
    out = np.zeros((len(df), 3))
    rows = list(zip(df["date"], df["surface"], df["winner"], df["loser"], df["completed"]))
    i = 0
    while i < len(rows):
        j = i
        while j < len(rows) and rows[j][0] == rows[i][0]:
            _, s, w, l, _ = rows[j]
            out[j] = (overall[w] - overall[l], surface[w, s] - surface[l, s], min(n_all[w], n_all[l]))
            j += 1
        for idx in range(i, j):
            day, s, w, l, completed = rows[idx]
            if not completed:
                continue
            for book, count, a, b, gap in ((overall, n_all, w, l, out[idx, 0]),
                                          (surface, n_surf, (w, s), (l, s), out[idx, 1])):
                miss = 1 - 1 / (1 + math.exp(-SCALE * gap))
                book[a] += _step(k, count[a]) * miss
                book[b] -= _step(k, count[b]) * miss
                count[a] += 1
                count[b] += 1
            last[w] = last[l] = day
        i = j
    return out, _players(overall, surface, n_all, last)


def _players(overall, surface, n_all, last) -> dict:
    by: dict = defaultdict(dict)
    for (p, s), r in surface.items():
        by[p][s] = r
    return {p: {"r": overall[p], "n": n_all[p], "last": str(last[p].date()), "surfaces": by[p]}
            for p in last}


def features(gaps: np.ndarray, best_of: np.ndarray) -> np.ndarray:
    """Al mejor de 5 sets el favorito gana más: su ventaja general lleva un peso extra."""
    g = gaps[:, :2] * SCALE
    return np.column_stack([g, g[:, 0] * (np.asarray(best_of) == 5)])


def fit_weights(x: np.ndarray) -> np.ndarray:
    """Logística sin constante con las variables orientadas al ganador (Newton)."""
    b = np.zeros(x.shape[1])
    for _ in range(50):
        p = 1 / (1 + np.exp(-(x @ b)))
        grad = x.T @ (1 - p) - RIDGE * b
        hess = (x * (p * (1 - p))[:, None]).T @ x + RIDGE * np.eye(len(b))
        step = np.linalg.solve(hess, grad)
        b += step
        if np.abs(step).max() < 1e-9:
            break
    return b


def _ll(z: np.ndarray) -> np.ndarray:
    return np.logaddexp(0, -z)


def _logit(p):
    p = np.clip(p, EPS, 1 - EPS)
    return np.log(p / (1 - p))


def market_p(odds_w, odds_l):
    """Probabilidad del primero sin margen (proporcional: mercado de dos)."""
    return (1 / odds_w) / (1 / odds_w + 1 / odds_l)


def _train(df: pd.DataFrame, gaps: dict[float, np.ndarray], mask: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
    """(k, pesos del modelo, pesos de la mezcla modelo-mercado) con los partidos de `mask`."""
    best = None
    for k, g in gaps.items():
        x = features(g[mask], df["best_of"].to_numpy()[mask])
        w = fit_weights(x)
        ll = _ll(x @ w).mean()
        if best is None or ll < best[0]:
            best = (ll, k, w, x @ w)
    _, k, w, z = best
    m = _logit(market_p(df["odds_w"].to_numpy()[mask], df["odds_l"].to_numpy()[mask]))
    has = ~np.isnan(m)
    blend = fit_weights(np.column_stack([z[has], m[has]])) if has.sum() >= 100 else np.array([0.0, 1.0])
    return k, w, blend


def run_tour(df: pd.DataFrame, config: AppConfig) -> dict:
    """Medición año a año y estado final de un circuito."""
    cfg = config.tennis
    df = df.reset_index(drop=True)
    runs = {k: ratings(df, k) for k in K_GRID}
    gaps = {k: r[0] for k, r in runs.items()}
    year = df["date"].dt.year.to_numpy()
    years = sorted(set(year))
    usable = (df["completed"].to_numpy() & (gaps[K_GRID[0]][:, 2] >= cfg.min_player_matches)
              & (year >= years[0] + cfg.warmup_years))
    if usable.sum() < 200:
        raise ValueError(f"pocos partidos para {df['tour'].iloc[0]}: hacen falta más años de ficheros "
                         f"(los {cfg.warmup_years} primeros solo sirven para arrancar)")
    scores = []
    for y in years:
        train, test = usable & (year < y), usable & (year == y)
        if train.sum() < 200 or not test.any():
            continue
        k, w, blend = _train(df, gaps, train)
        z = features(gaps[k][test], df["best_of"].to_numpy()[test]) @ w
        m = _logit(market_p(df["odds_w"].to_numpy()[test], df["odds_l"].to_numpy()[test]))
        scores.append(pd.DataFrame({"year": y, "model": _ll(z), "market": _ll(m),
                                    "blend": _ll(blend[0] * z + blend[1] * m)}))
    k, w, blend = _train(df, gaps, usable)
    metrics = summary(pd.concat(scores, ignore_index=True)) if scores else None
    return {"k": k, "weights": w.tolist(), "blend": blend.tolist(), "metrics": metrics,
            # Solo se mezcla con el mercado si lo ha mejorado en años que no había visto.
            "use_blend": bool(metrics and metrics["ic"][1] < 0),
            "matches": len(df), "until": str(df["date"].max().date()), "players": runs[k][1]}


def summary(scores: pd.DataFrame) -> dict | None:
    both = scores.dropna(subset=["market"])
    if len(both) < 2:
        return None
    d = both["blend"] - both["market"]
    half = 1.96 * d.std() / math.sqrt(len(d))
    return {"n": len(both), "years": [int(both["year"].min()), int(both["year"].max())],
            "model": float(both["model"].mean()), "market": float(both["market"].mean()),
            "blend": float(both["blend"].mean()), "diff": float(d.mean()),
            "ic": [float(d.mean() - half), float(d.mean() + half)]}


def build(data: TennisData, config: AppConfig, created_at: str) -> Path:
    tours, problems = {}, []
    for tour, df in data.matches.groupby("tour"):
        try:
            tours[tour] = run_tour(df, config)
        except ValueError as exc:
            problems.append(str(exc))
    if not tours:
        raise ValueError("; ".join(problems) or "no hay partidos")
    path = config.paths.models_dir / FILE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"created_at": created_at, "files": data.files, "problems": problems,
                                "tours": tours}, ensure_ascii=False), encoding="utf-8")
    return path


def load_state(config: AppConfig) -> dict | None:
    path = config.paths.models_dir / FILE_NAME
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def model_p(tour: dict, a: str, b: str, surface: str, best_of: int) -> float:
    pa, pb = tour["players"][a], tour["players"][b]
    gap = np.array([[pa["r"] - pb["r"], pa["surfaces"].get(surface, START) - pb["surfaces"].get(surface, START)]])
    return float(1 / (1 + math.exp(-(features(gap, np.array([best_of])) @ np.array(tour["weights"]))[0])))


def final_p(tour: dict, p_model: float, p_market: float | None) -> float | None:
    """Precio para decidir. Sin cuotas de referencia no hay: el modelo solo es una opinión."""
    if p_market is None:
        return None
    if not tour["use_blend"]:
        return p_market
    z = tour["blend"][0] * _logit(p_model) + tour["blend"][1] * _logit(p_market)
    return float(1 / (1 + math.exp(-z)))
