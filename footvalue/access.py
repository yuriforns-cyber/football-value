"""Acceso con usuario y contraseña a la app (un solo usuario). Apagado hasta que lo creas.

Se guarda un resumen scrypt con sal en data/access.json, nunca la contraseña. Protege la
PANTALLA de la app, no los ficheros: quien pueda abrir tu carpeta puede leer la base o
borrar data/access.json (que también es la forma de recuperar el acceso si la olvidas).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from footvalue.schemas.config import AppConfig

FILE_NAME = "access.json"
MIN_LENGTH = 10
_SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}


def access_file(config: AppConfig) -> Path:
    return config.paths.data_dir / FILE_NAME


def is_enabled(config: AppConfig) -> bool:
    return access_file(config).exists()


def _hash(password: str, salt: bytes, params: dict) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, dklen=32,
                          maxmem=256 * params["n"] * params["r"], **params)


def create_user(config: AppConfig, user: str, password: str) -> None:
    """Crea el usuario o cambia su contraseña (quien llama ya ha comprobado la anterior)."""
    user = user.strip()
    if not user:
        raise ValueError("escribe un nombre de usuario")
    if len(password) < MIN_LENGTH:
        raise ValueError(f"la contraseña debe tener al menos {MIN_LENGTH} caracteres")
    salt = os.urandom(16)
    doc = {"user": user, "salt": base64.b64encode(salt).decode(), **_SCRYPT,
           "hash": base64.b64encode(_hash(password, salt, _SCRYPT)).decode()}
    path = access_file(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc), encoding="utf-8")
    tmp.replace(path)


def verify(config: AppConfig, user: str, password: str) -> bool:
    """Un fichero dañado lanza ValueError: nunca deja entrar."""
    try:
        doc = json.loads(access_file(config).read_text(encoding="utf-8"))
        params = {k: int(doc[k]) for k in ("n", "r", "p")}
        got = _hash(password, base64.b64decode(doc["salt"]), params)
        same_hash = hmac.compare_digest(got, base64.b64decode(doc["hash"]))
        same_user = hmac.compare_digest(user.strip().encode("utf-8"), str(doc["user"]).encode("utf-8"))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{FILE_NAME} está dañado") from exc
    return same_hash and same_user


def remove_user(config: AppConfig) -> None:
    access_file(config).unlink(missing_ok=True)


@dataclass
class Attempts:
    """Freno a los intentos seguidos. Es común a todas las pestañas de la app."""

    failures: int = 0
    locked_until: datetime | None = field(default=None)

    def seconds_left(self, now: datetime) -> int:
        return max(int((self.locked_until - now).total_seconds()), 0) if self.locked_until else 0

    def record(self, ok: bool, now: datetime, config: AppConfig) -> None:
        self.failures = 0 if ok else self.failures + 1
        if self.failures >= config.access.max_attempts:
            self.locked_until = now + timedelta(seconds=config.access.lock_seconds)
            self.failures = 0
