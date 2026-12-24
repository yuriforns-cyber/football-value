"""Informe de evaluación (`make evaluate`): liquida lo pendiente y genera el informe
en reports/evaluation/<run_id>/ (report.md + CSV). Solo con datos registrados."""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from pathlib import Path

import pandas as pd

from footvalue.calibration.report import md_table
from footvalue.evaluation.drift import drift_table
from footvalue.evaluation.metrics import performance
from footvalue.evaluation.paper import paper_frame, paper_performance, settle_paper
from footvalue.evaluation.settle import settle_pending
from footvalue.ingest.sources import is_current_season
from footvalue.models.dataset import load_dataset
from footvalue.schemas.config import AppConfig

log = logging.getLogger(__name__)


def _fmt(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for col in out.columns:
        if out[col].map(lambda x: isinstance(x, tuple)).any():
            out[col] = out[col].map(lambda t: "—" if t is None or any(v is None for v in t)
                                    else f"[{t[0]:+.3f}, {t[1]:+.3f}]")
    return out


def _paper_section(conn: sqlite3.Connection, config: AppConfig, rep, out: Path) -> list[str]:
    L = ["## Señales en papel (sin dinero real)", ""]
    if rep:
        L += [f"Liquidación automática: {rep.settled} liquidadas · {rep.pending_no_data} sin "
              f"resultado aún · {rep.manual_needed} para liquidar a mano.", ""]
    df = paper_frame(conn, config)
    tables = paper_performance(df, config)
    if not tables:
        return [*L, "Todavía no hay señales guardadas. Se guardan solas al calcular una ficha con "
                    "el Dry-run apagado.", ""]
    voided = int((df["outcome"] == "void").sum())
    L += ["Todas las señales de valor de la ficha, a 1 unidad cada una, las hayas apostado o no. "
          f"Anuladas (fuera de las cuentas): {voided}.", ""]
    for title, key in (("Total", "global"), ("Por mercado", "por_mercado"),
                       ("Por semáforo", "por_semaforo")):
        L += [f"### {title}", "", md_table(_fmt(tables[key]))]
        tables[key].to_csv(out / f"papel_{key}.csv", index=False)
    return L


def build_report(conn: sqlite3.Connection, config: AppConfig, out_dir: Path, run_id: str,
                 now: datetime, settle: bool = True) -> Path:
    out = out_dir / run_id
    out.mkdir(parents=True, exist_ok=True)
    settle_rep = settle_pending(conn, config, now) if settle else None
    paper_rep = settle_paper(conn, config, now) if settle else None
    perf = performance(conn, config)
    lvl = int(config.evaluation.confidence_level * 100)
    L = [f"# Informe de evaluación — {run_id}", "",
         f"Generado {now.isoformat()} con los datos registrados en la base. IC {lvl} % "
         f"(bootstrap con semilla fija; acierto: Wilson). Con menos de "
         f"{config.evaluation.min_bets_per_market} apuestas liquidadas por mercado el resultado "
         "es **NO CONCLUYENTE** (regla anti-overfitting).", ""]
    if settle_rep:
        L += [f"Liquidación automática en esta ejecución: {settle_rep.settled} liquidadas · "
              f"{settle_rep.pending_no_data} sin resultado aún · {settle_rep.manual_needed} para "
              "liquidar a mano.", ""]
    if not perf:
        L += ["## Sin datos", "",
              "No hay decisiones registradas todavía. Registra apuestas desde `make ui` (aceptar / "
              "rechazar) y vuelve a ejecutar `make evaluate`.", ""]
    else:
        sections = [("Tus apuestas (aceptadas)", "global"), ("Por mercado", "por_mercado"),
                    ("Con y sin tus vetos", "vetos"), ("Vetos por motivo", "vetos_por_motivo")]
        for title, key in sections:
            L += [f"## {title}", "", md_table(_fmt(perf[key])) if len(perf[key]) else "_sin datos_\n"]
            perf[key].to_csv(out / f"{key}.csv", index=False)
        L += ["Lectura de vetos: «SIN vetos» es lo que habría pasado siguiendo todas las señales con el "
              "stake sugerido; «solo las VETADAS» es lo que te ahorraste (o dejaste de ganar) al "
              "rechazarlas. Si «solo las VETADAS» tiene yield y CLV positivos de forma concluyente, "
              "tus vetos te están costando dinero.", ""]
        if len(perf["pendientes"]):
            L += ["## Pendientes de liquidar", "",
                  "Si un partido no se liquida nunca, revisa su fecha: si no coincide con la de "
                  "football-data, quedó duplicado (S37).", "", md_table(perf["pendientes"])]
    L += _paper_section(conn, config, paper_rep, out)
    df = load_dataset(conn)
    current = [s for s in config.seasons.as_list() if is_current_season(s, now.date())]
    if current:
        drift = drift_table(df, config, current[0])
        flagged = drift[drift["drift"] == "SÍ"] if len(drift) else drift
        L += [f"## Drift de la temporada {current[0]} frente a las 5 anteriores", "",
              f"Avisos (|z| > {config.evaluation.drift_z}): {len(flagged)} de {len(drift)} "
              "comprobaciones.", "", md_table(flagged if len(flagged) else drift.head(0))]
        drift.to_csv(out / "drift.csv", index=False)
    (out / "report.md").write_text("\n".join(L), encoding="utf-8")
    log.info("Informe de evaluación: %s", out / "report.md")
    return out / "report.md"
