"""Copias de seguridad de la base (y del crudo) con prueba de restauración real.

backup:  copia en caliente con la API de backup de SQLite -> integrity_check ->
         manifiesto (sha256, conteos) -> PRUEBA: se restaura en un fichero temporal
         y se comparan conteos e integridad. Si la prueba falla, la copia se marca
         como inválida y el comando falla.
restore: verifica el sha256 y la integridad de la copia, aparta la base actual
         (nunca la borra) y coloca la copia. El crudo solo se restaura si falta en
         disco: es inmutable y jamás se sobrescribe.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

from footvalue.ingest.clock import Clock, iso, utc_now

log = logging.getLogger(__name__)

PREFIX = "footvalue_"


class BackupError(RuntimeError):
    pass


@dataclass(frozen=True)
class BackupResult:
    db_file: Path
    manifest: Path
    raw_archive: Path | None
    table_counts: dict[str, int]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def table_counts(path: Path) -> dict[str, int]:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name")]
        return {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}
    finally:
        conn.close()


def _integrity(path: Path) -> None:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        result = conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()
    if result != "ok":
        raise BackupError(f"integrity_check falló en {path}: {result}")


def _copy_db(src: Path, dst: Path) -> None:
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    target = sqlite3.connect(dst)
    try:
        source.backup(target)
        target.execute("PRAGMA journal_mode = DELETE")  # copia autocontenida (sin -wal/-shm)
    finally:
        target.close()
        source.close()


def backup(db_path: Path, backups_dir: Path, *, raw_dir: Path | None, keep_last: int,
           clock: Clock = utc_now) -> BackupResult:
    if not db_path.exists():
        raise BackupError(f"no existe la base {db_path}")
    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = clock().strftime("%Y%m%dT%H%M%SZ")
    db_file = backups_dir / f"{PREFIX}{stamp}.sqlite"
    if db_file.exists():
        raise BackupError(f"ya existe {db_file}")
    _copy_db(db_path, db_file)
    _integrity(db_file)
    counts = table_counts(db_file)

    raw_archive = None
    if raw_dir is not None and raw_dir.exists():
        raw_archive = backups_dir / f"{PREFIX}{stamp}_raw.tar.gz"
        with tarfile.open(raw_archive, "w:gz") as tar:
            tar.add(raw_dir, arcname="raw")

    manifest = backups_dir / f"{PREFIX}{stamp}.json"
    manifest.write_text(json.dumps({
        "created_at": iso(clock()), "db_file": db_file.name, "sha256": _sha256(db_file),
        "size_bytes": db_file.stat().st_size, "table_counts": counts,
        "raw_archive": raw_archive.name if raw_archive else None,
        "raw_sha256": _sha256(raw_archive) if raw_archive else None,
        "restore_test": "pending",
    }, indent=2), encoding="utf-8")

    _restore_test(db_file, counts)
    meta = json.loads(manifest.read_text(encoding="utf-8"))
    meta["restore_test"] = "ok"
    manifest.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    log.info("Copia creada y verificada (restauración de prueba OK): %s (%d tablas, %s filas)",
             db_file.name, len(counts), f"{sum(counts.values()):,}".replace(",", "."))
    _prune(backups_dir, keep_last)
    return BackupResult(db_file, manifest, raw_archive, counts)


def _restore_test(db_file: Path, expected: dict[str, int]) -> None:
    """Restauración real en un fichero temporal: misma integridad y mismos conteos."""
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "restore_test.sqlite"
        _copy_db(db_file, target)
        _integrity(target)
        got = table_counts(target)
    if got != expected:
        raise BackupError(f"la restauración de prueba no coincide: {got} != {expected}")


def _prune(backups_dir: Path, keep_last: int) -> None:
    manifests = sorted(backups_dir.glob(f"{PREFIX}*.json"))
    for old in manifests[:-keep_last]:
        meta = json.loads(old.read_text(encoding="utf-8"))
        for name in (meta.get("db_file"), meta.get("raw_archive")):
            if name:
                (backups_dir / name).unlink(missing_ok=True)
        old.unlink()
        log.info("Copia antigua eliminada: %s", old.stem)


def latest_manifest(backups_dir: Path) -> Path:
    manifests = sorted(backups_dir.glob(f"{PREFIX}*.json"))
    if not manifests:
        raise BackupError(f"no hay copias en {backups_dir}")
    return manifests[-1]


def restore(manifest_path: Path, db_path: Path, *, raw_dir: Path | None,
            clock: Clock = utc_now) -> Path | None:
    """Restaura la copia. Devuelve la ruta donde se apartó la base anterior."""
    meta = json.loads(manifest_path.read_text(encoding="utf-8"))
    if meta.get("restore_test") != "ok":
        raise BackupError(f"{manifest_path.name} no pasó la prueba de restauración")
    db_file = manifest_path.parent / meta["db_file"]
    if _sha256(db_file) != meta["sha256"]:
        raise BackupError(f"{db_file.name}: el sha256 no coincide; copia alterada")
    _integrity(db_file)

    set_aside = None
    if db_path.exists():
        set_aside = db_path.with_name(f"{db_path.name}.pre-restore-{clock().strftime('%Y%m%dT%H%M%SZ')}")
        _copy_db(db_path, set_aside)
        log.warning("Base actual apartada en %s (no se borra)", set_aside)
    tmp = db_path.with_name(db_path.name + ".restoring")
    tmp.unlink(missing_ok=True)
    _copy_db(db_file, tmp)
    for suffix in ("-wal", "-shm"):
        Path(str(db_path) + suffix).unlink(missing_ok=True)
    tmp.replace(db_path)
    if table_counts(db_path) != meta["table_counts"]:
        raise BackupError("la base restaurada no coincide con el manifiesto")

    if raw_dir is not None and meta.get("raw_archive"):
        archive = manifest_path.parent / meta["raw_archive"]
        if _sha256(archive) != meta["raw_sha256"]:
            raise BackupError(f"{archive.name}: el sha256 no coincide")
        restored = 0
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar.getmembers():
                if not member.isfile() or not member.name.startswith("raw/"):
                    continue
                target = raw_dir / member.name[len("raw/"):]
                if target.exists():
                    continue  # inmutable: nunca se sobrescribe
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tar.extractfile(member)
                if src is not None:
                    target.write_bytes(src.read())
                    restored += 1
        log.info("Crudo: %d ficheros restaurados (los existentes no se tocan)", restored)
    log.info("Restauración completada desde %s", manifest_path.name)
    return set_aside

