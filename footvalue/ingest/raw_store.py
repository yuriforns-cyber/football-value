"""Almacén de crudo inmutable: data/raw/<fuente>/<fecha>/<nombre>.<ext> + .meta.json.

Reglas:
  * Mismo contenido (sha256) con el mismo nombre no se vuelve a escribir.
  * Un fichero existente nunca se sobrescribe: si el nombre ya existe ese día con
    otro contenido, se añade el sufijo __<sha8>.
  * Escritura atómica (fichero temporal + rename): un corte no deja ficheros a medias.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from footvalue.ingest.clock import Clock, iso, utc_now

log = logging.getLogger(__name__)

META_SUFFIX = ".meta.json"


@dataclass(frozen=True)
class RawArtifact:
    raw_file_id: int
    source: str
    name: str
    path: str  # relativo a raw_dir, separador '/'
    sha256: str
    size_bytes: int
    is_new: bool


def sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _atomic_write(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-", suffix=target.suffix)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class RawStore:
    def __init__(self, conn: sqlite3.Connection, raw_dir: Path, clock: Clock = utc_now) -> None:
        self.conn = conn
        self.raw_dir = raw_dir
        self.clock = clock

    def abs_path(self, rel_path: str) -> Path:
        return self.raw_dir / rel_path

    def read(self, rel_path: str, expected_sha256: str | None = None) -> bytes:
        data = self.abs_path(rel_path).read_bytes()
        if expected_sha256 and sha256_bytes(data) != expected_sha256:
            raise RuntimeError(f"el crudo {rel_path} no coincide con su hash: fichero alterado")
        return data

    def save(self, *, source: str, name: str, ext: str, content: bytes, url: str,
             http_status: int | None, content_type: str | None,
             context: dict[str, Any]) -> RawArtifact:
        digest = sha256_bytes(content)
        row = self.conn.execute(
            "SELECT raw_file_id, path FROM raw_files WHERE source = ? AND name = ? AND sha256 = ?",
            (source, name, digest),
        ).fetchone()
        if row is not None:
            if not self.abs_path(row["path"]).exists():  # restaura si alguien lo borró
                _atomic_write(self.abs_path(row["path"]), content)
                log.warning("Crudo restaurado en disco: %s", row["path"])
            return RawArtifact(row["raw_file_id"], source, name, row["path"], digest,
                               len(content), is_new=False)

        now = self.clock()
        rel_path = self._find_on_disk(source, name, ext, digest)
        if rel_path is None:
            rel_path = self._new_path(source, now.date().isoformat(), name, ext, digest)
            meta = {
                "source": source,
                "name": name,
                "url": url,
                "fetched_at": iso(now),
                "sha256": digest,
                "http_status": http_status,
                "size_bytes": len(content),
                "content_type": content_type,
            }
            _atomic_write(self.abs_path(rel_path), content)
            _atomic_write(self.abs_path(rel_path + META_SUFFIX),
                          json.dumps(meta, indent=2, ensure_ascii=False).encode("utf-8"))
            log.info("Crudo guardado: %s (%d bytes)", rel_path, len(content))
        else:
            log.info("Crudo ya presente en disco, se registra sin reescribir: %s", rel_path)

        cur = self.conn.execute(
            "INSERT INTO raw_files (source, name, path, sha256, size_bytes, url, http_status, "
            "content_type, context_json, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (source, name, rel_path, digest, len(content), url, http_status, content_type,
             json.dumps(context, sort_keys=True), iso(now)),
        )
        return RawArtifact(cur.lastrowid, source, name, rel_path, digest, len(content), is_new=True)

    def _new_path(self, source: str, day: str, name: str, ext: str, digest: str) -> str:
        rel = f"{source}/{day}/{name}.{ext}"
        if self.abs_path(rel).exists():
            rel = f"{source}/{day}/{name}__{digest[:8]}.{ext}"
        return rel

    def _find_on_disk(self, source: str, name: str, ext: str, digest: str) -> str | None:
        """Busca el mismo contenido ya escrito (p. ej. si se borró la base de datos)."""
        base = self.raw_dir / source
        if not base.exists():
            return None
        for meta_path in base.glob(f"*/{name}*.{ext}{META_SUFFIX}"):
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if meta.get("sha256") == digest and meta.get("name") == name:
                data_path = meta_path.with_name(meta_path.name[: -len(META_SUFFIX)])
                if data_path.exists():
                    return data_path.relative_to(self.raw_dir).as_posix()
        return None
