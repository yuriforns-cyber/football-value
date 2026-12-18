"""Carga de config.yaml y de secretos (.env). Único punto de acceso a parámetros."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

from footvalue.schemas.config import AppConfig

CONFIG_ENV_VAR = "FOOTVALUE_CONFIG"
DEFAULT_CONFIG_FILE = "config.yaml"


class ConfigError(RuntimeError):
    """Configuración ausente o inválida."""


def resolve_config_path(path: str | Path | None = None) -> Path:
    load_dotenv(override=False)
    raw = path or os.environ.get(CONFIG_ENV_VAR) or DEFAULT_CONFIG_FILE
    return Path(raw).expanduser().resolve()


def load_config(path: str | Path | None = None) -> AppConfig:
    config_path = resolve_config_path(path)
    if not config_path.is_file():
        raise ConfigError(f"no existe el fichero de configuración: {config_path}")
    with config_path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ConfigError(f"config vacía o mal formada: {config_path}")
    try:
        return AppConfig.model_validate(data)
    except ValueError as exc:  # pydantic.ValidationError hereda de ValueError
        raise ConfigError(f"config inválida ({config_path}):\n{exc}") from exc


def config_version(config: AppConfig) -> str:
    """Huella estable de la configuración efectiva (se guarda con cada salida)."""
    canonical = json.dumps(config.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def get_secret(env_name: str, *, required: bool = True) -> str | None:
    """Lee un secreto del entorno. Nunca lo registra en logs."""
    load_dotenv(override=False)
    value = os.environ.get(env_name, "").strip()
    if not value:
        if required:
            raise ConfigError(f"falta la variable de entorno {env_name} (ver .env.example)")
        return None
    return value
