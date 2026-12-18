"""Higiene del repositorio: secretos fuera del código y del ejemplo de entorno."""

from __future__ import annotations

import re

from .conftest import ROOT


def test_env_example_has_no_values_for_secrets():
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if re.search(r"KEY|TOKEN|SECRET|PASSWORD", key):
            assert value.strip() == "", f"{key} no debe tener valor en .env.example"


def test_env_is_gitignored():
    assert ".env" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_config_references_secrets_by_env_name_only(config):
    assert config.sources.api_football.api_key_env == "API_FOOTBALL_KEY"
    text = (ROOT / "config.yaml").read_text(encoding="utf-8").lower()
    assert "api_key:" not in text
