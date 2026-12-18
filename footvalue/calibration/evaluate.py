"""Evaluación del backtest: métricas, benchmark contra la línea sharp y peso w.

Unidad de evaluación ("evento"): un partido en 1X2 (log-loss multiclase) y un
(partido, línea) en mercados over/under (log-loss binario). Los intervalos de
confianza son bootstrap por partido (los eventos de un mismo partido no son
independientes), con semilla fija.

Mezcla: p_final = w·p_modelo + (1 − w)·p_sharp, con p_sharp = cuota sharp
PRE-CIERRE sin margen (lo que se conoce al decidir). El cierre se usa solo como
benchmark. w se elige por mercado minimizando log-loss:
  * w_anidado: para cada temporada t, w se elige con las temporadas < t y se
    evalúa en t (estimación honesta del rendimiento del procedimiento);
  * w_final: óptimo con todas las temporadas de test (el que se usará en vivo),
    con IC bootstrap.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from footvalue.calibration.devig import devig_rows
from footvalue.models.dataset import odds_col
from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import MarketId

EPS = 1e-12
SELS = {MarketId.MATCH_ODDS_1X2.value: ("home", "draw", "away"),
        MarketId.TOTAL_GOALS.value: ("over", "under")}
DEVIG_METHODS = ("multiplicative", "power", "shin")


# --------------------------------------------------------------- probabilidades sharp
def sharp_probs(df: pd.DataFrame, book: str, kind: str, market: str, method: str) -> pd.DataFrame:
    """Probabilidades sin margen por partido: columnas = selecciones."""
    sels = SELS[market]
    mat = df[[odds_col(book, kind, s) for s in sels]].to_numpy(dtype=float)
    probs = devig_rows(mat, method)
    return pd.DataFrame(probs, columns=list(sels), index=df["match_id"].to_numpy())


def attach_sharp(preds: pd.DataFrame, df: pd.DataFrame, config: AppConfig) -> pd.DataFrame:
    """Añade p_<fuente> a las filas de 1X2 y O/U 2.5 y la cuota pre-cierre de Pinnacle."""
    out = preds.copy()
    sources = {"sharp_pre": ("pinnacle", "pre_closing"), "sharp_close": ("pinnacle", "closing"),
               "bfe_pre": ("betfair_exchange", "pre_closing"),
               "bfe_close": ("betfair_exchange", "closing"),
               "avg_pre": ("market_avg", "pre_closing")}
    for name in sources:
        out[f"p_{name}"] = np.nan
    out["odds_sharp_pre"] = np.nan
    m = df.set_index("match_id")
    for market in SELS:
        method = config.market(MarketId(market)).devig_method.value
        is_m = out["market"] == market
        if market == MarketId.TOTAL_GOALS.value:
            is_m &= out["line"] == 2.5
        for name, (book, kind) in sources.items():
            probs = sharp_probs(df, book, kind, market, method)
            for sel in SELS[market]:
                mask = is_m & (out["selection"] == sel)
                out.loc[mask, f"p_{name}"] = out.loc[mask, "match_id"].map(probs[sel]).to_numpy()
        for sel in SELS[market]:
            mask = is_m & (out["selection"] == sel)
            col = odds_col("pinnacle", "pre_closing", sel)
            out.loc[mask, "odds_sharp_pre"] = out.loc[mask, "match_id"].map(m[col]).to_numpy()
    return out


# --------------------------------------------------------------- eventos y métricas
def events(frame: pd.DataFrame, pcol: str) -> pd.DataFrame:
    """Un evento por partido (1X2) o por partido y línea (O/U). Columnas: ll, brier."""
    f = frame[frame["y"].notna() & frame[pcol].notna()]
    if f.empty:
        return pd.DataFrame(columns=["match_id", "season", "ll", "brier"])
    if (f["market"] == MarketId.MATCH_ODDS_1X2.value).all():
        complete = f.groupby("match_id")["selection"].transform("count") == 3
        f = f[complete]
        p = np.clip(f[pcol].to_numpy(), EPS, 1)
        y = f["y"].to_numpy()
        g = pd.DataFrame({"match_id": f["match_id"].to_numpy(), "season": f["season"].to_numpy(),
                          "ll": -np.log(p) * y, "brier": (p - y) ** 2})
        return g.groupby(["match_id", "season"], as_index=False, sort=False).sum()
    p = np.clip(f[pcol].to_numpy(), EPS, 1 - EPS)
    y = f["y"].to_numpy()
    return pd.DataFrame({"match_id": f["match_id"].to_numpy(), "season": f["season"].to_numpy(),
                         "ll": -(y * np.log(p) + (1 - y) * np.log(1 - p)), "brier": (p - y) ** 2})


def common(frame: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    """Filas de partidos donde todas las columnas de probabilidad existen."""
    ok = frame[cols].notna().all(axis=1) & frame["y"].notna()
    keep = frame.loc[ok, "match_id"].unique()
    if (frame["market"] == MarketId.MATCH_ODDS_1X2.value).all():
        counts = frame[ok].groupby("match_id").size()
        keep = counts[counts == 3].index
    return frame[frame["match_id"].isin(keep) & ok]


def cluster_bootstrap_diff(ev_a: pd.DataFrame, ev_b: pd.DataFrame, n_boot: int, seed: int,
                           level: float) -> tuple[float, float, float]:
    """Diferencia media de log-loss (a − b) e IC bootstrap por partido."""
    a = ev_a.groupby("match_id")["ll"].agg(["sum", "count"])
    b = ev_b.groupby("match_id")["ll"].sum().reindex(a.index)
    diff_sum = (a["sum"] - b).to_numpy()
    cnt = a["count"].to_numpy()
    point = diff_sum.sum() / cnt.sum()
    rng = np.random.default_rng(seed)
    n = len(diff_sum)
    stats = np.empty(n_boot)
    for i in range(n_boot):
        w = np.bincount(rng.integers(0, n, n), minlength=n)
        stats[i] = (w @ diff_sum) / (w @ cnt)
    lo, hi = np.quantile(stats, [(1 - level) / 2, 1 - (1 - level) / 2])
    return float(point), float(lo), float(hi)


def summary(frame: pd.DataFrame, pcol: str) -> dict:
    ev = events(frame, pcol)
    return {"n_eventos": int(len(ev)), "n_partidos": int(ev["match_id"].nunique()) if len(ev) else 0,
            "log_loss": float(ev["ll"].mean()) if len(ev) else np.nan,
            "brier": float(ev["brier"].mean()) if len(ev) else np.nan}


# --------------------------------------------------------------- mezcla y peso w
def blend_ll_grid(frame: pd.DataFrame, grid: np.ndarray) -> tuple[pd.DataFrame, np.ndarray]:
    """Log-loss por evento para cada w de la rejilla. Devuelve (eventos, matriz E×G)."""
    f = frame.copy()
    pm, ps = f["p_model"].to_numpy(), f["p_sharp_pre"].to_numpy()
    if (f["market"] == MarketId.MATCH_ODDS_1X2.value).all():
        obs = f[f["y"] == 1]
        pm, ps = obs["p_model"].to_numpy(), obs["p_sharp_pre"].to_numpy()
        mix = np.clip(np.outer(pm, grid) + np.outer(ps, 1 - grid), EPS, 1)
        return obs[["match_id", "season"]].reset_index(drop=True), -np.log(mix)
    y = f["y"].to_numpy()[:, None]
    mix = np.clip(np.outer(pm, grid) + np.outer(ps, 1 - grid), EPS, 1 - EPS)
    return f[["match_id", "season"]].reset_index(drop=True), -(y * np.log(mix) + (1 - y) * np.log(1 - mix))


@dataclass
class BlendResult:
    w_final: float
    w_ci: tuple[float, float]
    w_by_season: dict[str, float]
    nested_ll: float
    nested_sharp_ll: float
    nested_model_ll: float
    nested_diff_ci: tuple[float, float, float]
    n_eventos: int
    curve: list[tuple[float, float]]


def calibrate_w(frame: pd.DataFrame, config: AppConfig) -> BlendResult | None:
    f = common(frame, ["p_model", "p_sharp_pre"])
    if f.empty:
        return None
    step = config.backtest.blend_weight_grid_step
    grid = np.round(np.arange(0, 1 + step / 2, step), 6)
    ev, mat = blend_ll_grid(f, grid)
    seasons = sorted(ev["season"].unique())
    w_by_season, nested = {}, []
    for i, s in enumerate(seasons):
        if i == 0:
            continue
        past = (ev["season"] < s).to_numpy()
        cur = (ev["season"] == s).to_numpy()
        w = float(grid[np.argmin(mat[past].mean(axis=0))])
        w_by_season[s] = w
        nested.append(pd.DataFrame({"match_id": ev.loc[cur, "match_id"].to_numpy(),
                                    "ll": mat[cur, int(round(w / step))],
                                    "ll_sharp": mat[cur, 0], "ll_model": mat[cur, -1]}))
    j = int(np.argmin(mat.mean(axis=0)))
    # IC de w por bootstrap de partidos
    by_match = pd.DataFrame(mat).groupby(ev["match_id"].to_numpy()).sum()
    counts = ev.groupby("match_id").size().reindex(by_match.index).to_numpy()
    sums = by_match.to_numpy()
    rng = np.random.default_rng(config.model.seed)
    n = len(sums)
    ws = np.empty(config.evaluation.bootstrap_samples)
    for b in range(len(ws)):
        wt = np.bincount(rng.integers(0, n, n), minlength=n)
        ws[b] = grid[np.argmin((wt @ sums) / (wt @ counts))]
    lvl = config.evaluation.confidence_level
    nested_df = pd.concat(nested, ignore_index=True) if nested else pd.DataFrame(
        columns=["match_id", "ll", "ll_sharp", "ll_model"])
    diff = (cluster_bootstrap_diff(nested_df.rename(columns={"ll": "ll"})[["match_id", "ll"]],
                                   nested_df[["match_id", "ll_sharp"]].rename(columns={"ll_sharp": "ll"}),
                                   config.evaluation.bootstrap_samples, config.model.seed, lvl)
            if len(nested_df) else (np.nan, np.nan, np.nan))
    return BlendResult(
        w_final=float(grid[j]), w_ci=tuple(float(q) for q in np.quantile(ws, [(1 - lvl) / 2, 1 - (1 - lvl) / 2])),
        w_by_season=w_by_season, nested_ll=float(nested_df["ll"].mean()) if len(nested_df) else np.nan,
        nested_sharp_ll=float(nested_df["ll_sharp"].mean()) if len(nested_df) else np.nan,
        nested_model_ll=float(nested_df["ll_model"].mean()) if len(nested_df) else np.nan,
        nested_diff_ci=diff, n_eventos=int(len(ev)),
        curve=[(float(g), float(v)) for g, v in zip(grid[::10], mat.mean(axis=0)[::10])])


def apply_blend(frame: pd.DataFrame, w: float) -> pd.Series:
    return w * frame["p_model"] + (1 - w) * frame["p_sharp_pre"]


# --------------------------------------------------------------- fiabilidad y segmentos
def reliability(frame: pd.DataFrame, pcol: str, bins: int) -> pd.DataFrame:
    f = frame[frame["y"].notna() & frame[pcol].notna()]
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(f[pcol], edges) - 1, 0, bins - 1)
    g = f.assign(bin=idx).groupby("bin").agg(p_media=(pcol, "mean"), frecuencia=("y", "mean"),
                                             n=("y", "size"))
    return g.reset_index()


def binary_ll(p: pd.Series, y: pd.Series) -> float:
    p = np.clip(p.to_numpy(), EPS, 1 - EPS)
    y = y.to_numpy()
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def segments(frame: pd.DataFrame, by: str, ref: str | None) -> pd.DataFrame:
    """Calibración por segmento (uno contra el resto en 1X2): sesgo = p media − frecuencia."""
    rows = []
    cols = ["p_model"] + ([ref] if ref else [])
    f = frame[frame["y"].notna()].dropna(subset=cols)
    for key, g in f.groupby(by, observed=True):
        row = {by: key, "n": len(g), "p_modelo": g["p_model"].mean(), "frecuencia": g["y"].mean(),
               "sesgo_modelo": g["p_model"].mean() - g["y"].mean(),
               "ll_modelo": binary_ll(g["p_model"], g["y"])}
        if ref:
            row["ll_ref"] = binary_ll(g[ref], g["y"])
            row["sesgo_ref"] = g[ref].mean() - g["y"].mean()
        rows.append(row)
    return pd.DataFrame(rows)


def devig_comparison(df: pd.DataFrame, preds: pd.DataFrame, market: str) -> pd.DataFrame:
    """Log-loss de cada método de de-vig sobre la cuota de cierre y pre-cierre de Pinnacle."""
    outcome = preds[(preds["market"] == market) & preds["y"].notna()]
    if market == MarketId.TOTAL_GOALS.value:
        outcome = outcome[outcome["line"] == 2.5]
    ids = outcome["match_id"].unique()
    sub = df[df["match_id"].isin(ids)]
    rows = []
    for kind in ("closing", "pre_closing"):
        for method in DEVIG_METHODS:
            probs = sharp_probs(sub, "pinnacle", kind, market, method)
            if market == MarketId.MATCH_ODDS_1X2.value:
                obs = outcome[outcome["y"] == 1]
                p = [probs.at[m, s] if m in probs.index else np.nan
                     for m, s in zip(obs["match_id"], obs["selection"])]
                ll = -np.log(np.clip(np.array(p, dtype=float), EPS, 1))
            else:
                p = outcome["match_id"].map(probs["over"]).to_numpy(dtype=float)
                y = outcome["y"].to_numpy()
                ll = -(y * np.log(np.clip(p, EPS, 1)) + (1 - y) * np.log(np.clip(1 - p, EPS, 1)))
            rows.append({"cuota": kind, "método": method, "n": int(np.isfinite(ll).sum()),
                         "log_loss": float(np.nanmean(ll))})
    return pd.DataFrame(rows)
