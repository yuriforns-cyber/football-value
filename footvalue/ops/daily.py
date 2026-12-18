"""Tarea diaria con reintentos: ingesta -> liquidación + informe -> salud -> copia.

Pensada para cron/launchd (ver docs/runbook.md). Cada paso se reintenta
ops.daily_retries veces con espera ops.daily_retry_wait_seconds; un paso fallido no
impide los siguientes. El código de salida es 1 si algún paso acabó fallando.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

log = logging.getLogger(__name__)


def run_steps(steps: list[tuple[str, Callable[[], int]]], retries: int, wait: float,
              sleep: Callable[[float], None] = time.sleep,
              no_retry: frozenset[str] = frozenset()) -> dict[str, str]:
    """`no_retry`: pasos que no se reintentan (p. ej. la salud: esperar no cambia el
    resultado de una comprobación)."""
    results: dict[str, str] = {}
    for name, fn in steps:
        attempts = 1 if name in no_retry else retries + 1
        for attempt in range(1, attempts + 1):
            try:
                code = fn()
            except Exception as exc:  # noqa: BLE001 - se registra y se reintenta
                log.error("Tarea diaria: '%s' intento %d lanzó %s: %s", name, attempt,
                          type(exc).__name__, exc)
                code = 1
            if code == 0:
                results[name] = "ok"
                break
            if attempt < attempts:
                log.warning("Tarea diaria: '%s' falló (intento %d); reintento en %.0f s", name,
                            attempt, wait)
                sleep(wait)
        else:
            results[name] = "FALLO"
            log.error("Tarea diaria: '%s' agotó los reintentos", name)
    log.info("Tarea diaria: %s", ", ".join(f"{k}={v}" for k, v in results.items()))
    return results
