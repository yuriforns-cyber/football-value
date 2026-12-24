"""Backtest completo + informe honesto contra el benchmark.

Salidas en reports/backtest/<run_id>/: report.md, metrics.json, predictions.csv.gz,
reliability_<mercado>.png, config_snapshot.yaml, manifest.json (run_id, hash del
dataset, versiones de modelo y config, semilla, commit). El peso w por mercado se
guarda además en data/models/blend_weights.json para las fases siguientes, y la
recalibración de tarjetas y córners en data/models/recalibration.json (ADR 0009).
"""

from __future__ import annotations

import json
import logging
import subprocess
import time
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from footvalue.calibration import evaluate as ev
from footvalue.calibration import recalibrate as rc
from footvalue.ingest.clock import iso, utc_now
from footvalue.models.backtest import BacktestOptions, attach_outcomes, run_backtest
from footvalue.models.dataset import dataset_hash
from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import MarketId
from footvalue.settings import config_version

log = logging.getLogger(__name__)

MARKET_NAMES = {"match_odds_1x2": "1X2", "total_goals": "Goles O/U 2.5",
                "total_cards": "Tarjetas totales", "total_corners": "Córners totales"}
SHARP_MARKETS = (MarketId.MATCH_ODDS_1X2.value, MarketId.TOTAL_GOALS.value)
RECAL_MARKETS = (MarketId.TOTAL_CARDS.value, MarketId.TOTAL_CORNERS.value)


def md_table(df: pd.DataFrame, floats: int = 4) -> str:
    if df is None or df.empty:
        return "_sin datos_\n"
    cols = list(df.columns)
    out = ["| " + " | ".join(map(str, cols)) + " |", "|" + "---|" * len(cols)]
    for row in df.itertuples(index=False):
        cells = []
        for v in row:
            if isinstance(v, float | np.floating):
                cells.append("—" if not np.isfinite(v) else f"{v:.{floats}f}")
            else:
                cells.append(str(v))
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out) + "\n"


def _git_commit() -> str:
    try:
        sha = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                             check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"],
                               capture_output=True, text=True, check=True).stdout.strip()
        return sha + ("-dirty" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "desconocido"


def _market_frame(preds: pd.DataFrame, market: str, line: float | None = None) -> pd.DataFrame:
    f = preds[preds["market"] == market]
    if line is not None:
        f = f[f["line"] == line]
    return f


def _compare(frame: pd.DataFrame, a: str, b: str, config: AppConfig) -> dict:
    f = ev.common(frame, [a, b])
    if f.empty:
        return {"n_partidos": 0}
    ea, eb = ev.events(f, a), ev.events(f, b)
    point, lo, hi = ev.cluster_bootstrap_diff(ea[["match_id", "ll"]], eb[["match_id", "ll"]],
                                              config.evaluation.bootstrap_samples,
                                              config.model.seed, config.evaluation.confidence_level)
    return {"n_partidos": int(f["match_id"].nunique()), "n_eventos": int(len(ea)),
            f"ll_{a}": float(ea["ll"].mean()), f"ll_{b}": float(eb["ll"].mean()),
            f"brier_{a}": float(ea["brier"].mean()), f"brier_{b}": float(eb["brier"].mean()),
            "diff": point, "ci_lo": lo, "ci_hi": hi}


def _verdict(cmp: dict, a: str, b: str) -> str:
    if not cmp.get("n_partidos"):
        return "sin muestra"
    if cmp["ci_hi"] < 0:
        return f"{a} MEJOR que {b} (IC por debajo de 0)"
    if cmp["ci_lo"] > 0:
        return f"{a} PEOR que {b} (IC por encima de 0)"
    return f"sin diferencia significativa entre {a} y {b}"


def _recalibration_metrics(f: pd.DataFrame, fits: dict[str, rc.Recalibration], holdout: list[str],
                           config: AppConfig) -> dict:
    """Recalibrado frente al ingenuo y al modelo original, con la misma muestra."""
    f = f[f["p_recal"].notna()]
    recent = sorted(f["season"].unique())[-2:]
    windows = {"todas": f, "holdout": f[f["season"].isin(holdout)],
               "últimas 2 temporadas": f[f["season"].isin(recent)]}
    bias = f[f["y"].notna()].groupby("league")[["p_model", "p_recal", "y"]].mean()
    return {
        "comparaciones": {w: {"modelo_vs_ingenuo": _compare(g, "p_model", "p_naive", config),
                              "recalibrado_vs_ingenuo": _compare(g, "p_recal", "p_naive", config),
                              "recalibrado_vs_modelo": _compare(g, "p_recal", "p_model", config)}
                          for w, g in windows.items()},
        "por_temporada": [{"temporada": s, "a": r.intercept, "peso modelo": r.w_model,
                           "peso liga": r.w_league, "eventos": r.n_events,
                           "ajustado hasta": r.trained_until} for s, r in fits.items()],
        "sesgo_liga": [{"liga": k, "sesgo modelo": r.p_model - r.y, "sesgo recalibrado": r.p_recal - r.y}
                       for k, r in bias.iterrows()],
        "fiabilidad": ev.reliability(f, "p_recal", config.backtest.reliability_bins).to_dict("records")}


def _plot_reliability(frame: pd.DataFrame, cols: dict[str, str], bins: int, title: str,
                      path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(5.2, 5.2), dpi=110)
    ax.plot([0, 1], [0, 1], color="#999999", lw=1, ls="--", label="perfecta")
    for (label, col), color in zip(cols.items(), ("#2a6fdb", "#d9822b", "#3a9d5d", "#9b59b6")):
        rel = ev.reliability(frame, col, bins)
        if rel.empty:
            continue
        ax.plot(rel["p_media"], rel["frecuencia"], marker="o", ms=4, lw=1.5, color=color,
                label=label)
    ax.set_xlabel("probabilidad prevista")
    ax.set_ylabel("frecuencia observada")
    ax.set_title(title, fontsize=10)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.legend(fontsize=8, loc="upper left")
    ax.grid(alpha=0.25)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def run_and_report(conn, config: AppConfig, reports_dir: Path, models_dir: Path,
                   leagues: list[str] | None = None, ablations: bool = True) -> Path:
    from footvalue.models.dataset import load_dataset

    t0 = time.time()
    started = utc_now()
    cfg_version = config_version(config)
    run_id = f"{started.strftime('%Y%m%dT%H%M%SZ')}_{cfg_version[:8]}"
    out = reports_dir / "backtest" / run_id
    out.mkdir(parents=True, exist_ok=True)

    df = load_dataset(conn, leagues)
    data_hash = dataset_hash(df)
    from footvalue.calibration.tuning import split_seasons, tune_goals

    validation, holdout = split_seasons(df, config)
    tuning = tune_goals(df, config) if ablations else pd.DataFrame()
    log.info("Backtest %s: %d partidos, dataset %s", run_id, len(df), data_hash[:16])
    preds = attach_outcomes(run_backtest(df, config), df, config)
    preds = ev.attach_sharp(preds, df, config)
    preds["p_naive"] = preds["p_naive"].astype(float)
    # Se mide siempre en los dos mercados; la config solo decide si la app la aplica.
    preds["p_recal"] = np.nan
    min_seasons = config.model.recalibration.min_train_seasons
    season_fits: dict = {}
    for market in RECAL_MARKETS:
        mask = preds["market"] == market
        preds.loc[mask, "p_recal"], season_fits[market] = rc.walk_forward(preds[mask], min_seasons)
    log.info("Predicciones fuera de muestra: %d filas en %.0f s", len(preds), time.time() - t0)

    metrics: dict = {"run_id": run_id, "markets": {}, "devig": {}, "sharp_candidates": {},
                     "ablations": {}, "validation_seasons": validation, "holdout_seasons": holdout,
                     "tuning": tuning.to_dict("records"), "holdout": {}}
    for market in [m.value for m in MarketId]:
        f = _market_frame(preds, market, 2.5 if market == MarketId.TOTAL_GOALS.value else None)
        f = f[f["season"].isin(holdout)]
        refs = ("p_sharp_pre", "p_sharp_close") if market in SHARP_MARKETS else ("p_naive",)
        metrics["holdout"][market] = {ref: _compare(f, "p_model", ref, config) for ref in refs}
    metrics["recalibration"] = {
        m: _recalibration_metrics(_market_frame(preds, m), season_fits[m], holdout, config)
        for m in RECAL_MARKETS}
    lines_md: list[str] = []
    bins = config.backtest.reliability_bins
    weights: dict = {}

    for market in [m.value for m in MarketId]:
        name = MARKET_NAMES[market]
        f = _market_frame(preds, market, 2.5 if market == MarketId.TOTAL_GOALS.value else None)
        mres: dict = {"modelo": ev.summary(f, "p_model"), "ingenuo": ev.summary(f, "p_naive")}
        mres["modelo_vs_ingenuo"] = _compare(f, "p_model", "p_naive", config)
        if market in SHARP_MARKETS:
            for ref in ("p_sharp_pre", "p_sharp_close"):
                mres[f"modelo_vs_{ref[2:]}"] = _compare(f, "p_model", ref, config)
            blend = ev.calibrate_w(f, config)
            if blend is not None:
                mres["blend"] = blend.__dict__
                weights[market] = {"w": blend.w_final, "w_ci": list(blend.w_ci),
                                   "sharp": "pinnacle pre_closing",
                                   "devig": config.market(MarketId(market)).devig_method.value}
                f = f.assign(p_blend=ev.apply_blend(f, blend.w_final))
                mres["blend_vs_sharp_close"] = _compare(f, "p_blend", "p_sharp_close", config)
            seasons = []
            for s, g in f.groupby("season"):
                c = ev.common(g, ["p_model", "p_sharp_pre"])
                if c.empty:
                    continue
                seasons.append({"temporada": s, "partidos": c["match_id"].nunique(),
                                "ll_modelo": ev.events(c, "p_model")["ll"].mean(),
                                "ll_sharp_pre": ev.events(c, "p_sharp_pre")["ll"].mean(),
                                "ll_sharp_cierre": ev.events(c, "p_sharp_close")["ll"].mean()})
            mres["por_temporada"] = seasons
            metrics["devig"][market] = ev.devig_comparison(df, preds, market).to_dict("records")
            ref = "p_sharp_pre"
        else:
            weights[market] = {"w": None, "motivo": "sin línea sharp histórica (football-data no "
                                                     "publica cuotas de tarjetas ni córners)"}
            ref = "p_naive"
        # segmentos
        seg = f.copy()
        seg["rango_cuota"] = pd.cut(seg["odds_sharp_pre"], config.backtest.odds_buckets)
        mres["segmentos"] = {
            "liga": ev.segments(seg, "league", ref).to_dict("records"),
            "selección" if market == MarketId.MATCH_ODDS_1X2.value else "línea":
                ev.segments(seg, "selection" if market == MarketId.MATCH_ODDS_1X2.value
                            else "line", ref).to_dict("records"),
        }
        if market in SHARP_MARKETS:
            mres["segmentos"]["rango_cuota_pinnacle"] = ev.segments(
                seg.dropna(subset=["rango_cuota"]).assign(rango_cuota=lambda x: x["rango_cuota"].astype(str)),
                "rango_cuota", ref).to_dict("records")
        cols = {"modelo": "p_model"}
        if market in SHARP_MARKETS:
            cols.update({"mezcla (w final)": "p_blend", "Pinnacle pre-cierre": "p_sharp_pre"}
                        if "p_blend" in f else {"Pinnacle pre-cierre": "p_sharp_pre"})
        else:
            cols.update({"recalibrado": "p_recal", "ingenuo": "p_naive"})
        _plot_reliability(f, cols, bins, f"Fiabilidad — {name}", out / f"reliability_{market}.png")
        mres["fiabilidad"] = {k: ev.reliability(f, c, bins).to_dict("records") for k, c in cols.items()}
        metrics["markets"][market] = mres

    # candidatos a línea sharp (Pinnacle vs Betfair Exchange) donde coinciden
    for market in SHARP_MARKETS:
        f = _market_frame(preds, market, 2.5 if market == MarketId.TOTAL_GOALS.value else None)
        metrics["sharp_candidates"][market] = {
            "cierre": _compare(f, "p_bfe_close", "p_sharp_close", config),
            "pre_cierre": _compare(f, "p_bfe_pre", "p_sharp_pre", config),
            "avg_pre_vs_pinnacle_pre": _compare(f, "p_avg_pre", "p_sharp_pre", config)}

    if ablations:
        metrics["ablations"] = _ablations(df, config, preds, validation, holdout)

    weights_doc = {"run_id": run_id, "dataset_hash": data_hash, "config_version": cfg_version,
                   "model_version": config.model.version, "created_at": iso(started),
                   "weights": weights}
    models_dir.mkdir(parents=True, exist_ok=True)
    for target in (out / "blend_weights.json", models_dir / "blend_weights.json"):
        target.write_text(json.dumps(weights_doc, indent=2, ensure_ascii=False), encoding="utf-8")

    # Para partidos futuros se ajusta con todo lo ya jugado.
    recal_doc = rc.to_document(
        {m: rc.fit(_market_frame(preds, m), min_seasons) for m in RECAL_MARKETS},
        {k: weights_doc[k] for k in ("run_id", "dataset_hash", "config_version", "model_version",
                                     "created_at")})
    for target in (out / rc.FILE_NAME, models_dir / rc.FILE_NAME):
        target.write_text(json.dumps(recal_doc, indent=2, ensure_ascii=False), encoding="utf-8")

    preds.to_csv(out / "predictions.csv.gz", index=False, float_format="%.6f")
    (out / "metrics.json").write_text(json.dumps(metrics, indent=1, default=_json_default,
                                                 ensure_ascii=False), encoding="utf-8")
    (out / "config_snapshot.yaml").write_text(
        yaml.safe_dump(config.model_dump(mode="json"), allow_unicode=True, sort_keys=False),
        encoding="utf-8")
    manifest = {"run_id": run_id, "created_at": iso(started), "duration_s": round(time.time() - t0, 1),
                "dataset_hash": data_hash, "n_matches": int(len(df)),
                "model_version": config.model.version, "config_version": cfg_version,
                "seed": config.model.seed, "git_commit": _git_commit(),
                "leagues": sorted(df["league"].unique().tolist())}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    (out / "report.md").write_text(render_report(metrics, manifest, weights_doc, config),
                                   encoding="utf-8")
    log.info("Informe: %s (%.0f s)", out / "report.md", time.time() - t0)
    return out


def _ablations(df: pd.DataFrame, config: AppConfig, base: pd.DataFrame,
               validation: list[str], holdout: list[str]) -> dict:
    """Efecto de cada variable fuera de muestra, por separado en validación (donde se
    decide) y en holdout (donde se confirma). Cada variante invierte UNA variable."""
    g, c = config.model.goals, config.model
    counts_cards, counts_corners = (MarketId.TOTAL_CARDS.value,), (MarketId.TOTAL_CORNERS.value,)
    variants = {
        ("con_descanso" if not g.use_rest else "sin_descanso"):
            (BacktestOptions(use_rest=not g.use_rest, count_models=False), SHARP_MARKETS),
        ("tarjetas_sin_offset_faltas" if c.cards.use_fouls_offset else "tarjetas_con_offset_faltas"):
            (BacktestOptions(use_fouls_offset=not c.cards.use_fouls_offset), counts_cards),
        ("córners_sin_ritmo" if c.corners.use_pace else "córners_con_ritmo"):
            (BacktestOptions(use_pace=not c.corners.use_pace), counts_corners),
    }
    if df["hxg"].notna().any():
        variants["con_xg_0.5"] = (BacktestOptions(xg_weight=0.5, count_models=False), SHARP_MARKETS)
    res = {}
    for name, (opts, markets) in variants.items():
        alt = attach_outcomes(run_backtest(df, config, opts), df, config)
        res[name] = {}
        for market in markets:
            line = 2.5 if market == MarketId.TOTAL_GOALS.value else None
            b, a = _market_frame(base, market, line), _market_frame(alt, market, line)
            if a.empty:
                continue
            merged = b[["match_id", "market", "selection", "line", "y", "season", "p_model"]].merge(
                a[["match_id", "market", "selection", "line", "p_model"]].rename(
                    columns={"p_model": "p_alt"}), on=["match_id", "market", "selection", "line"])
            res[name][market] = {
                "validación": _compare(merged[merged["season"].isin(validation)], "p_alt", "p_model", config),
                "holdout": _compare(merged[merged["season"].isin(holdout)], "p_alt", "p_model", config)}
    return res


def rerender(run_dir: Path, config: AppConfig) -> None:
    """Regenera report.md desde metrics.json (sin repetir el backtest)."""
    metrics = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    weights = json.loads((run_dir / "blend_weights.json").read_text(encoding="utf-8"))
    (run_dir / "report.md").write_text(render_report(metrics, manifest, weights, config),
                                       encoding="utf-8")


def _json_default(o):
    if isinstance(o, np.integer | np.floating):
        return o.item()
    if isinstance(o, pd.Interval):
        return str(o)
    return str(o)


def _fmt_ci(c: dict) -> str:
    if not c.get("n_partidos"):
        return "—"
    return f"{c['diff']:+.4f} [{c['ci_lo']:+.4f}, {c['ci_hi']:+.4f}]"


def render_report(m: dict, manifest: dict, weights: dict, config: AppConfig) -> str:
    lvl = int(config.evaluation.confidence_level * 100)
    L = [f"# Informe de backtest — {manifest['run_id']}", "",
         f"- Partidos en el dataset: {manifest['n_matches']:,}".replace(",", "."),
         f"- Hash del dataset: `{manifest['dataset_hash']}`",
         f"- Modelo {manifest['model_version']} · config `{manifest['config_version']}` · "
         f"semilla {manifest['seed']} · commit `{manifest['git_commit']}`",
         f"- Validación temporal walk-forward: reajuste cada {config.backtest.refit_every_days} "
         f"días; primeras {config.backtest.min_train_seasons} temporadas de cada liga solo para "
         "entrenar. Nunca aleatoria.",
         f"- Diferencias de log-loss: modelo − referencia (negativo = modelo mejor), IC {lvl} % "
         "bootstrap por partido.", ""]

    ho = m.get("holdout", {})
    L += ["## Veredicto en holdout (temporadas que no intervinieron en ningún ajuste)", "",
          f"Validación (solo para elegir hiperparámetros): {', '.join(m['validation_seasons'])}. "
          f"Holdout: {', '.join(m['holdout_seasons'])}.", "",
          "| Mercado | Referencia | Partidos | LL modelo | LL referencia | Brier modelo | Brier referencia | Modelo − referencia (LL) [IC] | Veredicto |",
          "|---|---|---|---|---|---|---|---|---|"]
    ref_names = {"p_sharp_pre": "Pinnacle pre-cierre", "p_sharp_close": "Pinnacle cierre",
                 "p_naive": "ingenuo (frecuencia de liga)"}
    for market, refs in ho.items():
        for ref, c in refs.items():
            if not c.get("n_partidos"):
                continue
            L.append(f"| {MARKET_NAMES[market]} | {ref_names[ref]} | {c['n_partidos']} | "
                     f"{c['ll_p_model']:.4f} | {c[f'll_{ref}']:.4f} | {c['brier_p_model']:.4f} | "
                     f"{c[f'brier_{ref}']:.4f} | {_fmt_ci(c)} | "
                     f"{_verdict(c, 'modelo', ref_names[ref])} |")
    L.append("")
    if m.get("tuning"):
        L += ["## Ajuste de hiperparámetros del modelo de goles (solo validación)", "",
              "Regla fijada de antemano: mínimo de (log-loss 1X2 + log-loss O/U 2.5) en las temporadas "
              f"de validación. Valores en uso: prior_sd = {config.model.goals.prior_sd}, semivida = "
              f"{config.model.time_decay_half_life_days:g} días.", "",
              md_table(pd.DataFrame(m["tuning"]))]

    L += ["## Resumen por mercado (todas las temporadas de test)", "",
          "| Mercado | Partidos | LL modelo | LL Pinnacle pre | LL Pinnacle cierre | Modelo − Pinnacle pre | Veredicto | w final [IC] |",
          "|---|---|---|---|---|---|---|---|"]
    for market, r in m["markets"].items():
        name = MARKET_NAMES[market]
        if market in SHARP_MARKETS:
            c = r["modelo_vs_sharp_pre"]
            cc = r["modelo_vs_sharp_close"]
            b = r.get("blend", {})
            w = f"{b['w_final']:.2f} [{b['w_ci'][0]:.2f}, {b['w_ci'][1]:.2f}]" if b else "—"
            L.append(f"| {name} | {c.get('n_partidos', 0)} | {c.get('ll_p_model', np.nan):.4f} | "
                     f"{c.get('ll_p_sharp_pre', np.nan):.4f} | {cc.get('ll_p_sharp_close', np.nan):.4f} | "
                     f"{_fmt_ci(c)} | {_verdict(c, 'modelo', 'Pinnacle pre-cierre')} | {w} |")
        else:
            c = r["modelo_vs_ingenuo"]
            L.append(f"| {name} | {c.get('n_partidos', 0)} | {c.get('ll_p_model', np.nan):.4f} | "
                     f"sin cuotas | sin cuotas | — | vs ingenuo: {_fmt_ci(c)} — "
                     f"{_verdict(c, 'modelo', 'ingenuo')} | no calibrable |")
    L.append("")

    L += ["## Mezcla con la línea sharp (w por mercado)", ""]
    for market in SHARP_MARKETS:
        b = m["markets"][market].get("blend")
        if not b:
            continue
        d = b["nested_diff_ci"]
        L += [f"### {MARKET_NAMES[market]}", "",
              f"- **w final = {b['w_final']:.2f}** (IC {lvl} %: {b['w_ci'][0]:.2f}–{b['w_ci'][1]:.2f}), "
              f"{b['n_eventos']} eventos con Pinnacle pre-cierre.",
              f"- Validación anidada (w elegido solo con temporadas anteriores): log-loss mezcla "
              f"{b['nested_ll']:.4f} · solo Pinnacle {b['nested_sharp_ll']:.4f} · solo modelo "
              f"{b['nested_model_ll']:.4f}. Mezcla − Pinnacle: {d[0]:+.4f} [{d[1]:+.4f}, {d[2]:+.4f}].",
              f"- w elegido en cada temporada (con datos previos): " +
              ", ".join(f"{s}: {w:.2f}" for s, w in b["w_by_season"].items()),
              "- Log-loss según w: " + ", ".join(f"w={g:.1f}: {v:.4f}" for g, v in b["curve"]), ""]
        c = m["markets"][market].get("blend_vs_sharp_close", {})
        if c.get("n_partidos"):
            L += [f"- Mezcla (w final) contra **cierre** de Pinnacle: {_fmt_ci(c)} → "
                  f"{_verdict(c, 'mezcla', 'Pinnacle cierre')}.", ""]

    L += ["## Rendimiento por temporada (muestra común con Pinnacle pre-cierre)", ""]
    for market in SHARP_MARKETS:
        L += [f"**{MARKET_NAMES[market]}**", "",
              md_table(pd.DataFrame(m["markets"][market]["por_temporada"]))]

    L += ["## Tarjetas y córners (sin benchmark de mercado)", "",
          "football-data no publica cuotas de estos mercados: no hay línea sharp con la que "
          "comparar ni con la que calibrar w. El único benchmark posible es un modelo ingenuo "
          "(frecuencia de la liga en los 365 días previos).", ""]
    for market in (MarketId.TOTAL_CARDS.value, MarketId.TOTAL_CORNERS.value):
        r = m["markets"][market]
        L += [f"**{MARKET_NAMES[market]}** — modelo − ingenuo: {_fmt_ci(r['modelo_vs_ingenuo'])} → "
              f"{_verdict(r['modelo_vs_ingenuo'], 'modelo', 'ingenuo')}", "",
              md_table(pd.DataFrame(r["segmentos"]["línea"])[
                  ["line", "n", "p_modelo", "frecuencia", "sesgo_modelo", "ll_modelo", "ll_ref", "sesgo_ref"]
              ].rename(columns={"line": "línea", "ll_ref": "ll_ingenuo", "sesgo_ref": "sesgo_ingenuo"}))]

    if m.get("recalibration"):
        active = {x.value for x in config.model.recalibration.markets}
        L += ["## Recalibración de tarjetas y córners (ADR 0009)", "",
              "Mezcla logística del modelo con la frecuencia reciente de la liga. Cada temporada usa "
              "parámetros ajustados solo con partidos anteriores a su inicio. Ganar al ingenuo no "
              "demuestra ventaja frente a la casa: no hay cuotas de estos mercados.", ""]
        for market, r in m["recalibration"].items():
            rows = [{"muestra": w, "partidos": c["recalibrado_vs_modelo"].get("n_partidos", 0),
                     "modelo − ingenuo": _fmt_ci(c["modelo_vs_ingenuo"]),
                     "recalibrado − ingenuo": _fmt_ci(c["recalibrado_vs_ingenuo"]),
                     "recalibrado − modelo": _fmt_ci(c["recalibrado_vs_modelo"])}
                    for w, c in r["comparaciones"].items()]
            L += [f"**{MARKET_NAMES[market]}** ({'en uso' if market in active else 'solo medida'})", "",
                  md_table(pd.DataFrame(rows)), md_table(pd.DataFrame(r["por_temporada"])),
                  md_table(pd.DataFrame(r["sesgo_liga"])), md_table(pd.DataFrame(r["fiabilidad"]))]

    L += ["## Método de de-vig (Pinnacle; log-loss contra el resultado)", ""]
    for market, rows in m["devig"].items():
        L += [f"**{MARKET_NAMES[market]}** (configurado: "
              f"`{config.market(MarketId(market)).devig_method.value}`)", "", md_table(pd.DataFrame(rows))]

    L += ["## ¿Qué línea sharp usar cuando no hay Pinnacle? (muestra común)", ""]
    for market, r in m["sharp_candidates"].items():
        rows = []
        for label, c in r.items():
            if c.get("n_partidos"):
                keys = [k for k in c if k.startswith("ll_")]
                rows.append({"comparación": label, "partidos": c["n_partidos"],
                             "ll_candidata": c[keys[0]], "ll_pinnacle": c[keys[1]],
                             "diferencia [IC]": _fmt_ci(c)})
        L += [f"**{MARKET_NAMES[market]}**", "", md_table(pd.DataFrame(rows))]

    if m.get("ablations"):
        L += ["## Ablaciones (efecto de cada variable fuera de muestra)", "",
              "Diferencia de log-loss variante − modelo en uso (negativo = la variante mejora). "
              "Regla: la decisión se toma con **validación**; el holdout solo confirma.", ""]
        rows = []
        for name, by_market in m["ablations"].items():
            for market, per in by_market.items():
                rows.append({"variante": name, "mercado": MARKET_NAMES[market],
                             "validación [IC]": _fmt_ci(per["validación"]),
                             "holdout [IC]": _fmt_ci(per["holdout"])})
        L += [md_table(pd.DataFrame(rows))]

    L += ["## Calibración por segmentos", "",
          "Sesgo = probabilidad media − frecuencia observada (uno contra el resto en 1X2).", ""]
    for market, r in m["markets"].items():
        for seg_name, rows in r["segmentos"].items():
            if seg_name == "línea" and market not in SHARP_MARKETS:
                continue
            L += [f"**{MARKET_NAMES[market]} — por {seg_name}**", "", md_table(pd.DataFrame(rows))]

    L += ["## Curvas de fiabilidad", ""]
    for market in m["markets"]:
        L += [f"![{MARKET_NAMES[market]}](reliability_{market}.png)", ""]
    return "\n".join(L)
