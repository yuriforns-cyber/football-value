"""Montaje del escáner real (clave de .env y clientes HTTP), común al comando y a la app."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable

import pandas as pd

from footvalue import __version__
from footvalue.ingest.http import RequestsClient, build_user_agent
from footvalue.models.dataset import load_dataset
from footvalue.models.production import LeagueModels, fit_league
from footvalue.scan.oddspapi import OddsPapi
from footvalue.schemas.config import AppConfig
from footvalue.settings import get_secret


def missing(config: AppConfig) -> str | None:
    """Qué falta para poder escanear, en lenguaje llano. None = todo listo."""
    if get_secret(config.sources.oddspapi.api_key_env, required=False) is None:
        return f"falta tu clave de OddsPapi: escríbela en el fichero .env, en {config.sources.oddspapi.api_key_env}="
    if not config.scanner.enabled:
        return "el escáner está apagado: pon `enabled: true` en el apartado `scanner` de config.yaml"
    return None


def make_provider(conn: sqlite3.Connection, config: AppConfig) -> OddsPapi:
    # Sin el contacto del usuario: es un dato personal y este proveedor no lo pide.
    client = RequestsClient(f"footvalue/{__version__}")
    return OddsPapi(conn, config.sources.oddspapi, get_secret(config.sources.oddspapi.api_key_env),
                    client, config.paths.data_dir, timeout=config.http.timeout_seconds)


def fixtures_client(config: AppConfig) -> RequestsClient:
    contact = get_secret(config.http.contact_env, required=False)
    return RequestsClient(build_user_agent(config.http, contact))


def models_loader(conn: sqlite3.Connection, config: AppConfig) -> Callable[[str], LeagueModels]:
    """Modelos ajustados con lo jugado hasta hoy, una vez por liga."""
    cache: dict[str, LeagueModels] = {}

    def load(league: str) -> LeagueModels:
        if league not in cache:
            as_of = pd.Timestamp.now().normalize() + pd.Timedelta(days=1)
            cache[league] = fit_league(load_dataset(conn, [league]), league, as_of, config)
        return cache[league]

    return load
