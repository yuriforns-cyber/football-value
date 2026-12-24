"""Avisos (app y Telegram) y acceso con usuario."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
import requests
import yaml

from footvalue import access, alerts
from footvalue.schemas.config import AppConfig

from .conftest import ROOT

NOW = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
TOKEN = "token-de-prueba"
PASSWORD = "una clave larga"


@pytest.fixture
def telegram(raw_config, monkeypatch) -> AppConfig:
    raw_config["alerts"]["telegram"]["enabled"] = True
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    return AppConfig.model_validate(raw_config)


def _add(db, key="a", **kw):
    return alerts.create(db, kind="signal", title="Villa – Leeds", body="algo", dedupe_key=key, now=NOW, **kw)


def test_alert_is_unique_and_can_be_marked(db):
    assert _add(db) and not _add(db)
    assert _add(db, "b", expires_at=NOW + timedelta(hours=1))
    assert alerts.unseen(db, NOW) == 2 and alerts.unseen(db, NOW + timedelta(hours=2)) == 1
    assert alerts.mark_all_seen(db, NOW) == 2 and alerts.unseen(db, NOW) == 0


def test_telegram_is_off_by_default(db, config):
    _add(db)
    assert alerts.send_pending(db, config, NOW, post=lambda *_: pytest.fail("no debe enviar")) == (0, 0)


def test_telegram_sends_once_skips_expired_and_retries(db, telegram):
    _add(db)
    _add(db, "viejo", expires_at=NOW - timedelta(minutes=1))
    assert alerts.send_pending(db, telegram, NOW, post=lambda *_: 500) == (0, 1)
    assert db.execute("SELECT send_error FROM alerts WHERE dedupe_key = 'a'").fetchone()[0] == "HTTP 500"
    sent = []
    assert alerts.send_pending(db, telegram, NOW, post=lambda u, p, t: sent.append(p) or 200) == (1, 0)
    assert sent == [{"chat_id": "42", "text": "Villa – Leeds\nalgo"}]
    assert alerts.send_pending(db, telegram, NOW, post=lambda *_: 200) == (0, 0)


def test_telegram_token_is_never_stored_or_logged(db, telegram, caplog):
    def boom(url, _payload, _timeout):
        assert TOKEN in url
        raise requests.ConnectionError(url)

    _add(db)
    alerts.send_pending(db, telegram, NOW, post=boom)
    assert TOKEN not in caplog.text and TOKEN not in "\n".join(db.iterdump())


@pytest.fixture
def cfg(ingest_config) -> AppConfig:
    return ingest_config


def test_password_is_hashed_and_checked(cfg):
    assert not access.is_enabled(cfg)
    access.create_user(cfg, " yo ", PASSWORD)
    saved = access.access_file(cfg).read_text("utf-8")
    assert access.is_enabled(cfg) and PASSWORD not in saved
    assert access.verify(cfg, "yo", PASSWORD)
    assert not access.verify(cfg, "yo", PASSWORD + "x") and not access.verify(cfg, "otro", PASSWORD)
    access.create_user(cfg, "yo", PASSWORD)
    assert json.loads(access.access_file(cfg).read_text("utf-8"))["hash"] != json.loads(saved)["hash"]  # otra sal
    for user, pw in (("", PASSWORD), ("yo", "corta")):
        with pytest.raises(ValueError):
            access.create_user(cfg, user, pw)


def test_damaged_file_never_lets_in(cfg):
    access.create_user(cfg, "yo", PASSWORD)
    for text in ("{}", "no es json", '{"user": "yo", "n": 0, "r": 0, "p": 0, "salt": "", "hash": ""}'):
        access.access_file(cfg).write_text(text, "utf-8")
        with pytest.raises(ValueError):
            access.verify(cfg, "yo", "")


def test_lock_after_failed_attempts(cfg):
    tries = access.Attempts()
    for _ in range(cfg.access.max_attempts):
        assert tries.seconds_left(NOW) == 0
        tries.record(False, NOW, cfg)
    assert tries.seconds_left(NOW) == cfg.access.lock_seconds
    assert tries.seconds_left(NOW + timedelta(seconds=cfg.access.lock_seconds)) == 0


def _app(raw, tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    file = tmp_path / "config.yaml"
    file.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    monkeypatch.setenv("FOOTVALUE_CONFIG", str(file))
    return AppTest.from_file(str(ROOT / "footvalue" / "ui" / "app.py"), default_timeout=60).run()


def _login(app, user, password):
    app.text_input[0].set_value(user)
    app.text_input[1].set_value(password)
    return app.button[0].click().run()


def test_app_asks_for_password_only_if_user_exists(cfg, ingest_raw_config, tmp_path, monkeypatch):
    from footvalue.ui import extra

    extra._attempts.clear()
    app = _app(ingest_raw_config, tmp_path, monkeypatch)
    assert app.sidebar.radio and not app.exception
    access.create_user(cfg, "yo", PASSWORD)
    app = _app(ingest_raw_config, tmp_path, monkeypatch)
    assert not app.sidebar.radio and not app.header  # no se ve nada de la app
    assert _login(app, "yo", "mala").error and not app.sidebar.radio
    _login(app, "yo", PASSWORD)
    assert app.sidebar.radio and not app.exception
    app.session_state["auth_seen"] = datetime.now(UTC) - timedelta(minutes=cfg.access.session_minutes + 1)
    assert not app.run().sidebar.radio  # caducada


def test_new_pages_render_and_user_can_be_created(cfg, ingest_raw_config, tmp_path, monkeypatch):
    from footvalue.ingest.http import FetchError
    from footvalue.ui import extra, radar

    def offline(*_a):
        raise FetchError("sin red", permanent=False)

    monkeypatch.setattr(radar, "fetch_fixtures", offline)
    monkeypatch.setattr("footvalue.scan.factory.get_secret", lambda *_a, **_k: None)
    extra._attempts.clear()
    app = _app(ingest_raw_config, tmp_path, monkeypatch)
    for page in ("En directo", "Tenis", "Escáner", "Avisos", "Acceso"):
        app.sidebar.radio[0].set_value(page).run()
        assert not app.exception and app.header[0].value == page
    for box, value in zip(app.text_input, ("yo", PASSWORD, PASSWORD + "!")):
        box.set_value(value)
    next(b for b in app.button if b.label == "Guardar").click().run()
    assert app.error and not access.is_enabled(cfg)
    for box, value in zip(app.text_input, ("yo", PASSWORD, PASSWORD)):
        box.set_value(value)
    next(b for b in app.button if b.label == "Guardar").click().run()
    assert app.success and access.verify(cfg, "yo", PASSWORD)
