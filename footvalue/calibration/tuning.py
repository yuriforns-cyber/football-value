"""Ajuste de hiperparámetros del modelo de goles sin tocar el holdout.

Rejilla (prior_sd × semivida) evaluada SOLO en las primeras `validation_seasons`
temporadas de test. Las temporadas posteriores (holdout) no intervienen en la
elección: el veredicto del informe se da sobre ellas.
"""

from __future__ import annotations

import itertools
import logging

import pandas as pd

from footvalue.calibration import evaluate as ev
from footvalue.models.backtest import BacktestOptions, attach_outcomes, run_backtest
from footvalue.schemas.config import AppConfig
from footvalue.schemas.enums import MarketId

log = logging.getLogger(__name__)


def split_seasons(df: pd.DataFrame, config: AppConfig) -> tuple[list[str], list[str]]:
    """(temporadas de validación, temporadas de holdout), comunes a todas las ligas."""
    seasons = sorted(df["season"].unique())
    test = seasons[config.backtest.min_train_seasons:]
    n = config.backtest.tuning.validation_seasons
    return test[:n], test[n:]


def tune_goals(df: pd.DataFrame, config: AppConfig) -> pd.DataFrame:
    validation, _ = split_seasons(df, config)
    if not validation:
        return pd.DataFrame()
    end = df.loc[df["season"].isin(validation), "match_date"].max()
    rows = []
    t = config.backtest.tuning
    for prior_sd, half_life in itertools.product(t.prior_sd, t.half_life_days):
        opts = BacktestOptions(prior_sd=prior_sd, half_life_days=half_life,
                               use_rest=config.model.goals.use_rest, count_models=False, end=end)
        preds = attach_outcomes(run_backtest(df, config, opts), df, config)
        preds = preds[preds["season"].isin(validation)]
        row = {"prior_sd": prior_sd, "semivida_dias": half_life}
        for market, label in ((MarketId.MATCH_ODDS_1X2.value, "ll_1x2"),
                              (MarketId.TOTAL_GOALS.value, "ll_ou25")):
            f = preds[preds["market"] == market]
            if market == MarketId.TOTAL_GOALS.value:
                f = f[f["line"] == 2.5]
            row[label] = float(ev.events(f, "p_model")["ll"].mean())
        row["objetivo"] = row["ll_1x2"] + row["ll_ou25"]
        rows.append(row)
        log.info("Ajuste: prior_sd=%.2f semivida=%d -> 1X2 %.4f, O/U %.4f", prior_sd, half_life,
                 row["ll_1x2"], row["ll_ou25"])
    return pd.DataFrame(rows).sort_values("objetivo").reset_index(drop=True)
