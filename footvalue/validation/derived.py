"""¿Aciertan los cálculos en los mercados derivados del marcador? (ADR 0014)

Se mide la matriz cruzada (cuotas previas de Pinnacle) y la del modelo propio, reajustado cada
semana solo con partidos anteriores. Las temporadas se parten en dos:
  ajuste   desde validation.test_from: de aquí sale una corrección (a, b) por apuesta;
  examen   desde scanner.extra_markets.exam_from: aquí no se ajusta nada, solo se comprueba.
Una apuesta es «apta» si en el examen la cruzada corregida mejora la frecuencia de la liga sin
que pueda ser azar y no tiene un problema de calibración. Apta significa que la PROBABILIDAD
es fiable; no que apostar ahí dé dinero: para eso no hay cuotas históricas, salvo en hándicap.
"""

from __future__ import annotations

import io
import json
import logging
import sqlite3
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.special import expit, logit
from scipy.stats import norm

from footvalue.calibration.evaluate import sharp_probs
from footvalue.ingest.clock import iso
from footvalue.ingest.raw_store import RawStore
from footvalue.models import derived
from footvalue.models.backtest import test_start
from footvalue.models.dataset import load_dataset, pre_match_view
from footvalue.models.goals import fit_goals
from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import MarketId
from footvalue.validation import stats

log = logging.getLogger(__name__)

FILE_NAME = "extra_markets.json"
EPS = 1e-6
CASES: list[tuple[str, str, float | None]] = [
    *(("goals_lines", "over", x) for x in (0.5, 1.0, 1.5, 2.0, 3.0, 3.5, 4.0, 4.5)),
    *((m, "over", x) for m in ("home_goals", "away_goals") for x in (0.5, 1.0, 1.5, 2.0, 2.5)),
    *(("asian_handicap", "home", x / 2) for x in range(-5, 6)),
    ("both_teams_score", "yes", None),
    *(("double_chance", s, None) for s in derived.MARKETS["double_chance"].selections),
    ("draw_no_bet", "home", None)]


def case_key(market: str, selection: str, line: float | None) -> str:
    return f"{market}|{selection}|{'' if line is None else f'{line:g}'}"


def path(config: AppConfig) -> Path:
    return config.paths.models_dir / FILE_NAME


def load(config: AppConfig) -> dict | None:
    p = path(config)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def find_case(doc: dict | None, market: str, selection: str, line: float | None) -> tuple[dict | None, bool]:
    """(apuesta medida, ¿es la contraria?). Se mide un solo lado: el otro es su complemento."""
    cases = (doc or {}).get("casos", {})
    hit = cases.get(case_key(market, selection, line))
    if hit is not None:
        return hit, False
    sels = derived.MARKETS[market].selections
    if len(sels) == 2:
        return cases.get(case_key(market, sels[0], line)), True
    return None, False


def corrected(p, a: float, b: float):
    """Corrección de calibración sobre la probabilidad."""
    return expit(a + b * logit(np.clip(p, EPS, 1 - EPS)))


# ------------------------------------------------------------------ modelo propio, sin futuro
def _league_rates(args) -> pd.DataFrame:
    from threadpoolctl import threadpool_limits

    df, config, start = args
    df = df.sort_values(["match_date", "match_id"], kind="mergesort")
    first = test_start(df, config.backtest.min_train_seasons)
    out, warm = [], None
    if first is not None:
        d, step = max(first, start), pd.Timedelta(days=config.backtest.refit_every_days)
        with threadpool_limits(limits=1):
            while d <= df["match_date"].max():
                block = df[(df["match_date"] >= d) & (df["match_date"] < d + step)]
                if len(block):
                    warm = fit_goals(df[df["match_date"] < d], d, config.model, warm)
                    v = pre_match_view(block)
                    lh, la = warm.rates_vec(v["home_id"], v["away_id"], v["rest_home"], v["rest_away"])
                    out.append(pd.DataFrame({"match_id": v["match_id"], "lh": lh, "la": la, "rho": warm.rho}))
                d += step
    return pd.concat(out) if out else pd.DataFrame(columns=["match_id", "lh", "la", "rho"])


def own_rates(df: pd.DataFrame, config: AppConfig, start: pd.Timestamp) -> pd.DataFrame:
    """Goles esperados de cada partido según el modelo ajustado con los anteriores."""
    tasks = [(g, config, start) for _, g in df.groupby("league")]
    if config.backtest.workers > 1 and len(tasks) > 1:
        with ProcessPoolExecutor(max_workers=config.backtest.workers) as pool:
            parts = list(pool.map(_league_rates, tasks))
    else:
        parts = [_league_rates(t) for t in tasks]
    return pd.concat(parts).set_index("match_id")


# ------------------------------------------------------------------ medida
def _loss(p, y):
    p = np.clip(p, EPS, 1 - EPS)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def _outcome(case, hg, ag) -> np.ndarray:
    """1 gana, 0 pierde, NaN se devuelve."""
    d = derived.margin(*case, np.asarray(hg, dtype=float), np.asarray(ag, dtype=float))
    return np.where(d == 0, np.nan, (d > 0).astype(float))


def _past_frequency(case, played: pd.DataFrame, rows: pd.DataFrame) -> np.ndarray:
    """Frecuencia de la apuesta en esa liga en las temporadas ANTERIORES."""
    y = pd.Series(_outcome(case, played["hg"], played["ag"]),
                  index=pd.MultiIndex.from_frame(played[["league", "season"]]))
    g = y.groupby(level=[0, 1]).agg(["sum", "count"]).sort_index()
    past = g.groupby(level=0).cumsum() - g
    freq = past["sum"] / past["count"].where(past["count"] > 0)
    return freq.reindex(pd.MultiIndex.from_frame(rows[["league", "season"]])).to_numpy()


def measure(rows: pd.DataFrame, cross: np.ndarray, own: np.ndarray, played: pd.DataFrame,
            config: AppConfig) -> dict[str, dict]:
    """`rows`: partidos con hg, ag, league, season, en el orden de las matrices."""
    level, bins = config.evaluation.confidence_level, config.backtest.reliability_bins
    exam = (rows["season"] >= config.scanner.extra_markets.exam_from).to_numpy()
    ids, out = rows.index.to_numpy(), {}
    for case in CASES:
        y, naive = _outcome(case, rows["hg"], rows["ag"]), _past_frequency(case, played, rows)
        raw, model = derived.probability(cross, *case), derived.probability(own, *case)
        ok = np.isfinite(y) & np.isfinite(naive)
        fit, test = ok & ~exam, ok & exam
        n = int(test.sum())
        if fit.sum() < config.evaluation.min_bets_per_market or n < config.evaluation.min_bets_per_market:
            out[case_key(*case)] = {"n": n, "apta": False, "motivo": "pocos partidos para medirlo"}
            continue
        a, b = stats.logit_fit(raw[fit], y[fit])
        p = corrected(raw, a, b)
        cal = stats.calibration(p[test], y[test], ids[test], bins, level)
        gain = (_loss(naive, y) - _loss(p, y))[test]
        half = norm.ppf(0.5 + level / 2) * gain.std(ddof=1) / np.sqrt(n)
        problem = stats.calibration_problem(cal, config)
        if gain.mean() - half <= 0:
            problem = "no mejora la frecuencia de la liga"
        # La corrección que se usa después sale de todos los partidos, ya pasado el examen.
        a, b = stats.logit_fit(raw[ok], y[ok])
        out[case_key(*case)] = {
            "n": n, "apta": problem is None, "motivo": problem, "a": a, "b": b,
            "error_frecuencia": float(_loss(naive, y)[test].mean()),
            "error_propio": float(_loss(model, y)[test].mean()),
            "error_cruzado": float(_loss(p, y)[test].mean()),
            "mejora": float(gain.mean()), "mejora_lo": float(gain.mean() - half),
            "mejora_hi": float(gain.mean() + half),
            **{k: cal[k] for k in ("desvio", "desvio_lo", "desvio_hi", "pendiente", "pendiente_lo",
                                   "pendiente_hi")}}
    return out


# ------------------------------------------------------------------ hándicap: hay cuotas reales
HANDICAP_HOUSES = {"bet365": "B365", "mejor_cuota": "Max"}


def _handicap_files(conn: sqlite3.Connection, config: AppConfig) -> pd.DataFrame:
    """Hándicap de los ficheros originales ya descargados; de cada liga y temporada, el último."""
    store, files = RawStore(conn, config.paths.raw_dir), {}
    for r in conn.execute("SELECT path, sha256, context_json FROM raw_files WHERE source = 'football_data' "
                          "AND parse_status = 'parsed' ORDER BY fetched_at, raw_file_id"):
        c = json.loads(r["context_json"] or "{}")
        if c.get("kind") == "fd_season" and c["season"] >= config.validation.test_from:
            files[c["league"], c["season"]] = r
    wanted = ["Date", "FTHG", "FTAG", "AHh", "AHCh", "PAHH", "PAHA", "PCAHH", "PCAHA",
              *(f"{h}AH{s}" for h in HANDICAP_HOUSES.values() for s in "HA")]
    frames = []
    for r in files.values():
        try:
            content = store.read(r["path"], r["sha256"])
        except FileNotFoundError:
            continue
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("latin-1")
        frames.append(pd.read_csv(io.StringIO(text)).reindex(columns=wanted))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=wanted)


def handicap_bets(t: pd.DataFrame, house: str, config: AppConfig) -> pd.DataFrame:
    """Apuestas que habría dado la regla del escáner en hándicap: cuota de la casa contra
    Pinnacle, las dos previas y en la misma línea. Sin devueltas. El cierre solo mide el CLV."""
    x, v = config.scanner.extra_markets, config.value
    num = t.drop(columns="Date").apply(pd.to_numeric, errors="coerce")
    ok = (num[["FTHG", "FTAG", "AHh", "PAHH", "PAHA"]].notna().all(axis=1)
          & (num[["PAHH", "PAHA"]] > 1).all(axis=1) & ((num["AHh"] * 2) % 1 == 0))
    num, dates = num[ok], pd.to_datetime(t.loc[ok, "Date"], dayfirst=True, format="mixed")
    p_home = (1 / num["PAHH"]) / (1 / num["PAHH"] + 1 / num["PAHA"])
    close = ((1 / num["PCAHH"]) / (1 / num["PCAHH"] + 1 / num["PCAHA"])).where(num["AHCh"] == num["AHh"])
    diff, out = num["FTHG"] - num["FTAG"] + num["AHh"], []
    for side, p, c, d in (("H", p_home, close, diff), ("A", 1 - p_home, 1 - close, -diff)):
        odds = num[f"{HANDICAP_HOUSES[house]}AH{side}"]
        ev = p * odds - 1
        shrunk = v.default_shrink_intercept + v.default_shrink_slope * ev
        take = (shrunk >= x.ev_threshold) & (ev <= config.scanner.max_plausible_ev) & (d != 0) \
            & odds.between(x.min_odds, x.max_odds)
        out.append(pd.DataFrame({"match_id": num.index, "match_date": dates, "odds": odds, "p": p,
                                 "ev": shrunk, "clv": odds * c - 1, "y": (d > 0).astype(float)})[take])
    return pd.concat(out, ignore_index=True)


# ------------------------------------------------------------------ todo junto
def build(conn: sqlite3.Connection, config: AppConfig) -> dict:
    df = load_dataset(conn)
    played = df[df["hg"].notna() & df["ag"].notna()]
    tested = played[played["season"] >= config.validation.test_from]
    if tested.empty:
        raise ValueError("no hay partidos con resultado en las temporadas de prueba")
    probs = [sharp_probs(tested, "pinnacle", "pre_closing", m.value, config.market(m).devig_method.value)
             for m in (MarketId.MATCH_ODDS_1X2, MarketId.TOTAL_GOALS)]
    ref = probs[0].join(probs[1]).dropna()
    rates = own_rates(played, config, tested["match_date"].min())
    ids = ref.index.intersection(rates.index)
    if len(ids) == 0:
        raise ValueError("ningún partido tiene cuotas previas de Pinnacle y precio del modelo")
    rows, ref, rates = tested.set_index("match_id").loc[ids], ref.loc[ids], rates.loc[ids].astype(float)
    cross = derived.market_matrix(*(ref[s].to_numpy() for s in ("home", "draw", "away", "over")))
    lh, la = rates["lh"].to_numpy(), rates["la"].to_numpy()
    own = derived.low_score_correction(derived.poisson_matrix(lh, la), lh, la, rates["rho"].to_numpy())
    files = _handicap_files(conn, config)
    return {"partidos": len(ids), "temporadas": [rows["season"].min(), rows["season"].max()],
            "examen_desde": config.scanner.extra_markets.exam_from,
            "casos": measure(rows, cross, own, played, config),
            "handicap": {h: stats.summarize(handicap_bets(files, h, config), config, len(HANDICAP_HOUSES))
                         for h in HANDICAP_HOUSES}}


def run(conn: sqlite3.Connection, config: AppConfig, now: datetime) -> dict:
    doc = {"created_at": iso(now), "model_version": config.model.version, **build(conn, config)}
    target = path(config)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, default=float), encoding="utf-8")
    tmp.replace(target)
    log.info("Mercados derivados medidos con %d partidos: %s", doc["partidos"], target)
    return doc
