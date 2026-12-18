"""Ayuda para rellenar api_football_id en config.yaml (no escribe la config)."""

from __future__ import annotations

import json
import logging

from rapidfuzz import fuzz

from footvalue.ingest.parsers.api_football import payload_response
from footvalue.schemas.config import AppConfig

log = logging.getLogger(__name__)


def suggest_league_ids(config: AppConfig, content: bytes, top: int = 3) -> list[str]:
    leagues = [item["league"] | {"country": item.get("country", {}).get("name")}
               for item in payload_response(content) if item["league"].get("type") == "League"]
    lines = []
    for lg in config.leagues:
        scored = sorted(leagues, key=lambda x: -fuzz.WRatio(lg.name, x["name"]))[:top]
        options = "; ".join(f"{x['id']} = {x['name']} ({x['country']})" for x in scored)
        current = lg.api_football_id if lg.api_football_id is not None else "sin definir"
        lines.append(f"{lg.code:4} {lg.name} [{lg.country}] -> actual: {current} | candidatos: {options}")
    return lines


def leagues_payload_ok(content: bytes) -> bool:
    try:
        return isinstance(json.loads(content).get("response"), list)
    except json.JSONDecodeError:
        return False
