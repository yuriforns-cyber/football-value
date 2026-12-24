"""Recalibración de tarjetas y córners (ADR 0009).

El modelo exagera: sus probabilidades se alejan demasiado de la frecuencia de la liga.
Una regresión logística las corrige con dos datos conocidos antes del partido:

    logit(p) = a + b·logit(p_modelo) + c·logit(p_liga)

p_liga es la frecuencia de esa línea en la liga durante los 365 días previos. b y c no
pueden ser negativos: así el over de una línea alta nunca supera al de una más baja.

Sin fuga: en el backtest, cada temporada usa parámetros ajustados solo con partidos
jugados antes de que esa temporada empezara en CUALQUIER liga. El modelo original no
cambia; esto es una capa posterior que se activa por mercado en `model.recalibration`.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import expit, logit

from footvalue.schemas.config import AppConfig

log = logging.getLogger(__name__)

FILE_NAME = "recalibration.json"
CLIP = 0.01  # evita que una frecuencia de liga de 0 o 1 dé logits infinitos


@dataclass(frozen=True)
class Recalibration:
    intercept: float
    w_model: float
    w_league: float
    n_events: int
    n_seasons: int
    trained_until: str  # fecha del último partido usado en el ajuste

    def apply(self, p_model, p_league):
        """Probabilidad recalibrada; NaN si falta alguna de las dos entradas."""
        return expit(self.intercept + self.w_model * _z(p_model) + self.w_league * _z(p_league))


def _z(p) -> np.ndarray:
    return logit(np.clip(np.asarray(p, dtype=float), CLIP, 1 - CLIP))


def _usable(frame: pd.DataFrame) -> pd.DataFrame:
    return frame[frame[["y", "p_model", "p_naive"]].notna().all(axis=1)]


def fit(frame: pd.DataFrame, min_seasons: int) -> Recalibration | None:
    """Ajusta con todas las filas de `frame`, que ya deben ser anteriores a su uso."""
    f = _usable(frame)
    n_seasons = int(f["season"].nunique())
    if n_seasons < min_seasons:
        return None
    x = np.column_stack([np.ones(len(f)), _z(f["p_model"]), _z(f["p_naive"])])
    sign = 2 * f["y"].to_numpy(dtype=float) - 1

    def objective(b: np.ndarray) -> tuple[float, np.ndarray]:
        m = sign * (x @ b)
        return np.logaddexp(0, -m).mean(), -(x * (sign * expit(-m))[:, None]).mean(axis=0)

    res = minimize(objective, [0.0, 0.5, 0.5], jac=True, method="L-BFGS-B",
                   bounds=[(None, None), (0, None), (0, None)])
    if not res.success:
        raise RuntimeError(f"la recalibración no converge: {res.message}")
    a, b, c = map(float, res.x)
    return Recalibration(a, b, c, len(f), n_seasons, str(f["match_date"].max().date()))


def walk_forward(frame: pd.DataFrame, min_seasons: int) -> tuple[pd.Series, dict[str, Recalibration]]:
    """p recalibrada de UN mercado, fuera de muestra, y los parámetros de cada temporada.
    NaN en las primeras temporadas, que solo sirven para ajustar."""
    out = pd.Series(np.nan, index=frame.index, dtype=float)
    used: dict[str, Recalibration] = {}
    for season, block in frame.groupby("season", sort=True):
        past = frame[frame["match_date"] < block["match_date"].min()]
        r = fit(past, min_seasons)
        if r is None:
            continue
        out.loc[block.index] = r.apply(block["p_model"], block["p_naive"])
        used[season] = r
    return out, used


def to_document(fits: dict[str, Recalibration | None], header: dict) -> dict:
    return {**header, "markets": {m: None if r is None else asdict(r) for m, r in fits.items()}}


def load_recalibration(config: AppConfig) -> dict[str, Recalibration]:
    """Parámetros en uso por mercado. Vacío (precio del modelo sin corregir) si no hay
    fichero, si el mercado no está activado o si se ajustaron con otra versión del modelo."""
    active = [m.value for m in config.model.recalibration.markets]
    path = config.paths.models_dir / FILE_NAME
    if not active or not path.exists():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc.get("model_version") != config.model.version:
        log.warning("Recalibración ignorada: es del modelo %s y usas el %s. Ejecuta make backtest.",
                    doc.get("model_version"), config.model.version)
        return {}
    return {m: Recalibration(**v) for m, v in doc.get("markets", {}).items() if v and m in active}
