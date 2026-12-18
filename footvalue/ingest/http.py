"""Cliente HTTP, rate limit por fuente, backoff exponencial y clasificación de errores.

Solo los fetchers (`ingest/sources`) usan este módulo. Los parsers nunca hacen red.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Protocol

import requests

from footvalue import __version__
from footvalue.schemas.config import HttpConfig

log = logging.getLogger(__name__)

RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


@dataclass(frozen=True)
class HttpResponse:
    status: int
    content: bytes
    url: str
    headers: Mapping[str, str] = field(default_factory=dict)

    @property
    def content_type(self) -> str | None:
        for key, value in self.headers.items():
            if key.lower() == "content-type":
                return value
        return None


class HttpClient(Protocol):
    def get(self, url: str, *, headers: Mapping[str, str] | None, timeout: float) -> HttpResponse: ...


class FetchError(Exception):
    """Fallo al obtener un recurso. `permanent` = no tiene sentido reintentar."""

    def __init__(self, message: str, *, permanent: bool, http_status: int | None = None,
                 source_down: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent
        self.http_status = http_status
        self.source_down = source_down


class RequestsClient:
    """Cliente real (requests) con sesión persistente: conserva cookies por fuente."""

    def __init__(self, user_agent: str) -> None:
        self._session = requests.Session()
        self._session.headers["User-Agent"] = user_agent

    def get(self, url: str, *, headers: Mapping[str, str] | None, timeout: float) -> HttpResponse:
        try:
            resp = self._session.get(url, headers=dict(headers or {}), timeout=timeout,
                                     allow_redirects=True)
        except (requests.ConnectionError, requests.Timeout) as exc:
            raise FetchError(f"error de red: {exc}", permanent=False) from exc
        return HttpResponse(resp.status_code, resp.content, resp.url, dict(resp.headers))


def build_user_agent(config: HttpConfig, contact: str | None) -> str:
    if not contact:
        log.warning("%s vacío: el User-Agent irá sin contacto", config.contact_env)
        contact = "sin contacto"
    return config.user_agent_template.format(version=__version__, contact=contact)


class RateLimiter:
    """Garantiza un intervalo mínimo entre peticiones de una misma fuente."""

    def __init__(self, min_interval: float, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.min_interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None

    def wait(self) -> None:
        if self._last is not None:
            remaining = self.min_interval - (self._clock() - self._last)
            if remaining > 0:
                self._sleep(remaining)
        self._last = self._clock()


def backoff_delay(attempt: int, base: float, maximum: float) -> float:
    """Espera tras el intento `attempt` (1, 2, 3...): base * 2^(attempt-1), con tope."""
    if attempt < 1:
        raise ValueError("attempt empieza en 1")
    return min(base * 2 ** (attempt - 1), maximum)


def classify_status(status: int) -> FetchError | None:
    """None si el código es éxito; FetchError (reintentable o no) en otro caso."""
    if 200 <= status < 300:
        return None
    permanent = status not in RETRYABLE_STATUS
    return FetchError(f"HTTP {status}", permanent=permanent, http_status=status)
