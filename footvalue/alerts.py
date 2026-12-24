"""Avisos: siempre se guardan en la app y, si lo activas, también llegan a tu Telegram.

Telegram necesita un bot tuyo: TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID en .env, y
`alerts.telegram.enabled: true` en config.yaml. El token va en la dirección de la
petición, así que ningún error guardado o registrado incluye esa dirección.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from datetime import datetime

import pandas as pd
import requests

from footvalue.ingest.clock import iso
from footvalue.schemas.config import AppConfig
from footvalue.settings import get_secret

log = logging.getLogger(__name__)

Post = Callable[[str, dict, float], int]  # (url, json, segundos) -> código HTTP


def _post(url: str, payload: dict, timeout: float) -> int:
    return requests.post(url, json=payload, timeout=timeout).status_code


def create(conn: sqlite3.Connection, *, kind: str, title: str, body: str, dedupe_key: str,
           now: datetime, expires_at: datetime | None = None) -> bool:
    """Guarda un aviso. False si ya se había avisado de lo mismo."""
    cur = conn.execute(
        "INSERT INTO alerts (created_at, kind, title, body, dedupe_key, expires_at) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (dedupe_key) DO NOTHING",
        (iso(now), kind, title, body, dedupe_key, iso(expires_at) if expires_at else None))
    return cur.rowcount == 1


def send_pending(conn: sqlite3.Connection, config: AppConfig, now: datetime,
                 post: Post = _post) -> tuple[int, int]:
    """Envía a Telegram lo que falte y siga siendo útil. Devuelve (enviados, fallidos)."""
    cfg = config.alerts.telegram
    if not cfg.enabled:
        return 0, 0
    token = get_secret(cfg.token_env, required=False)
    chat = get_secret(cfg.chat_env, required=False)
    if not token or not chat:
        log.warning("Telegram activado, pero falta %s o %s en .env", cfg.token_env, cfg.chat_env)
        return 0, 0
    rows = conn.execute("SELECT * FROM alerts WHERE sent_at IS NULL AND (expires_at IS NULL OR "
                        "expires_at > ?) ORDER BY alert_id LIMIT ?",
                        (iso(now), cfg.max_per_run)).fetchall()
    sent = failed = 0
    for r in rows:
        try:
            status = post(f"{cfg.base_url}/bot{token}/sendMessage",
                          {"chat_id": chat, "text": f"{r['title']}\n{r['body']}"},
                          config.http.timeout_seconds)
            error = None if 200 <= status < 300 else f"HTTP {status}"
        except requests.RequestException as exc:
            error = type(exc).__name__  # el texto del error llevaría el token
        if error is None:
            conn.execute("UPDATE alerts SET sent_at = ?, send_error = NULL WHERE alert_id = ?",
                         (iso(now), r["alert_id"]))
            sent += 1
        else:
            conn.execute("UPDATE alerts SET send_error = ? WHERE alert_id = ?", (error, r["alert_id"]))
            failed += 1
    if failed:
        log.warning("Telegram: %d aviso(s) sin enviar; se reintentará en la próxima pasada", failed)
    return sent, failed


def unseen(conn: sqlite3.Connection, now: datetime) -> int:
    return conn.execute("SELECT COUNT(*) FROM alerts WHERE seen_at IS NULL AND (expires_at IS NULL "
                        "OR expires_at > ?)", (iso(now),)).fetchone()[0]


def mark_all_seen(conn: sqlite3.Connection, now: datetime) -> int:
    return conn.execute("UPDATE alerts SET seen_at = ? WHERE seen_at IS NULL", (iso(now),)).rowcount


def frame(conn: sqlite3.Connection, limit: int = 200) -> pd.DataFrame:
    return pd.read_sql_query("SELECT * FROM alerts ORDER BY alert_id DESC LIMIT ?", conn, params=(limit,))
