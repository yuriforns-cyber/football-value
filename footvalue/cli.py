"""CLI de footvalue. Uso: python -m footvalue <comando>."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence

from footvalue import __version__
from footvalue.db.connection import connect, db_path
from footvalue.db.migrate import migrate
from footvalue.logging_setup import setup_logging
from footvalue.settings import ConfigError, config_version, get_secret, load_config

log = logging.getLogger("footvalue")


def format_amount(value: float) -> str:
    """Formato español: 5.000,00."""
    return f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


def _csv_list(value: str | None) -> list[str] | None:
    return [v.strip() for v in value.split(",") if v.strip()] if value else None


def _open(args: argparse.Namespace):
    config = load_config(args.config)
    setup_logging(config)
    conn = connect(config.database)
    migrate(conn)
    return config, conn


def _cmd_check_config(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    print(f"Configuración válida. config_version={config_version(config)}")
    print(f"  Ligas activas: {len(config.enabled_leagues)} "
          f"({sum(lg.has_xg for lg in config.enabled_leagues)} con xG)")
    seasons = config.seasons.as_list()
    print(f"  Temporadas: {seasons[0]} → {seasons[-1]} ({len(seasons)})")
    print(f"  Casas operativas: {', '.join(b.name for b in config.bookmakers.operating)}; "
          f"sharp: {config.bookmakers.sharp.name}")
    print(f"  Bankroll: {format_amount(config.bankroll.initial)} {config.bankroll.currency}")
    print(f"  Mercados: {', '.join(m.id for m in config.markets if m.enabled)}")
    return 0


def _cmd_init_db(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    setup_logging(config)
    path = db_path(config.database)
    log.info("Inicializando base de datos en %s", path)
    conn = connect(config.database)
    try:
        applied = migrate(conn)
    finally:
        conn.close()
    log.info("Base de datos lista (%d migraciones nuevas)", len(applied))
    return 0


def _pipeline(config, conn):
    from footvalue.ingest.http import RequestsClient, build_user_agent
    from footvalue.ingest.pipeline import IngestPipeline

    user_agent = build_user_agent(config.http, get_secret(config.http.contact_env, required=False))
    return IngestPipeline(config, conn, client_factory=lambda _source: RequestsClient(user_agent))


def _cmd_ingest(args: argparse.Namespace) -> int:
    from footvalue.ingest.coverage import write_coverage

    config, conn = _open(args)
    try:
        report = _pipeline(config, conn).run(_csv_list(args.sources), _csv_list(args.leagues),
                                             _csv_list(args.seasons))
        write_coverage(conn, config.paths.reports_dir)
        from footvalue.ops.health import check_health

        check_health(config, conn)
    except KeyboardInterrupt:
        log.warning("Ingesta interrumpida: se reanudará donde se quedó en la próxima ejecución")
        return 130
    finally:
        conn.close()
    errors = sum(r.files_error for r in report.sources.values())
    return 1 if errors else 0


def _cmd_reparse(args: argparse.Namespace) -> int:
    config, conn = _open(args)
    try:
        _pipeline(config, conn).reparse(args.source)
    finally:
        conn.close()
    return 0


def _cmd_coverage(args: argparse.Namespace) -> int:
    from footvalue.ingest.coverage import write_coverage

    config, conn = _open(args)
    try:
        write_coverage(conn, config.paths.reports_dir)
    finally:
        conn.close()
    return 0


def _cmd_review(args: argparse.Namespace) -> int:
    from footvalue.ingest import review

    config, conn = _open(args)
    try:
        if args.action == "list":
            rows = review.pending(conn)
            if not rows:
                print("Cola de revisión vacía.")
            for r in rows:
                score = "-" if r["match_score"] is None else f"{r['match_score']:.0f}"
                print(f"[{r['entity_map_id']}] {r['entity_type']:8} {r['source']:13} "
                      f"'{r['external_name']}' -> sugerencia: {r['suggested_id']} "
                      f"({r['suggested_name']}) score {score}")
            return 0
        if args.entity_map_id is None:
            print("Indica el id de la entrada (entity_map_id).", file=sys.stderr)
            return 2
        if args.action == "confirm":
            if args.internal_id is None:
                print("confirm necesita el id interno de destino.", file=sys.stderr)
                return 2
            n = review.confirm(conn, args.entity_map_id, args.internal_id)
        elif args.action == "new":
            new_id = review.create_new(conn, args.entity_map_id, args.country)
            n = 0
            print(f"Creada entidad nueva con id {new_id}.")
        else:
            review.reject(conn, args.entity_map_id)
            n = 0
        print(f"Hecho. {n} ficheros marcados para volver a parsear en la próxima `make ingest`.")
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()
    return 0


def _cmd_health(args: argparse.Namespace) -> int:
    from footvalue.ops.health import check_health

    config, conn = _open(args)
    try:
        return 0 if check_health(config, conn).ok else 1
    finally:
        conn.close()


def _cmd_backup(args: argparse.Namespace) -> int:
    from footvalue.ops.backup import BackupError, backup

    config = load_config(args.config)
    setup_logging(config)
    try:
        result = backup(db_path(config.database), config.paths.backups_dir,
                        raw_dir=config.paths.raw_dir if config.backup.include_raw else None,
                        keep_last=config.backup.keep_last)
    except BackupError as exc:
        log.error("Copia fallida: %s", exc)
        return 1
    print(f"Copia verificada: {result.db_file}")
    return 0


def _cmd_restore(args: argparse.Namespace) -> int:
    from pathlib import Path

    from footvalue.ops.backup import BackupError, latest_manifest, restore

    config = load_config(args.config)
    setup_logging(config)
    try:
        manifest = Path(args.file) if args.file else latest_manifest(config.paths.backups_dir)
        if manifest.suffix == ".sqlite":
            manifest = manifest.with_suffix(".json")
        aside = restore(manifest, db_path(config.database), raw_dir=config.paths.raw_dir)
    except BackupError as exc:
        log.error("Restauración fallida: %s", exc)
        return 1
    print(f"Restaurado desde {manifest.name}." + (f" Base anterior apartada en {aside}." if aside else ""))
    return 0


def _cmd_backtest(args: argparse.Namespace) -> int:
    from footvalue.calibration.report import run_and_report

    config, conn = _open(args)
    try:
        out = run_and_report(conn, config, config.paths.reports_dir, config.paths.models_dir,
                             leagues=_csv_list(args.leagues), ablations=not args.no_ablations)
    finally:
        conn.close()
    print(f"Informe: {out / 'report.md'}")
    return 0


def _cmd_api_leagues(args: argparse.Namespace) -> int:
    from footvalue.ingest.api_leagues import suggest_league_ids
    from footvalue.ingest.fetch import DailyBudget
    from footvalue.ingest.http import FetchError, RequestsClient, build_user_agent

    config, conn = _open(args)
    cfg = config.sources.api_football
    key = get_secret(cfg.api_key_env, required=False)
    if key is None:
        print(f"Falta {cfg.api_key_env} en .env.", file=sys.stderr)
        return 2
    budget = DailyBudget(conn, "api_football", cfg.daily_request_limit)
    if not budget.available():
        print("Límite diario de API-Football agotado.", file=sys.stderr)
        return 2
    from footvalue.ingest.raw_store import RawStore
    from footvalue.ingest.sources import validate_api_football

    client = RequestsClient(build_user_agent(config.http,
                                             get_secret(config.http.contact_env, required=False)))
    url = cfg.base_url.rstrip("/") + "/leagues"
    budget.consume()
    resp = client.get(url, headers={cfg.api_key_header: key}, timeout=config.http.timeout_seconds)
    error = validate_api_football(resp)
    if error or resp.status != 200:
        print(f"ERROR: {error or FetchError(f'HTTP {resp.status}', permanent=True)}", file=sys.stderr)
        return 1
    RawStore(conn, config.paths.raw_dir).save(
        source="api_football", name="leagues", ext="json", content=resp.content, url=url,
        http_status=resp.status, content_type=resp.content_type, context={"kind": "af_leagues"})
    print("Copia el id correcto en leagues[].api_football_id de config.yaml:")
    for line in suggest_league_ids(config, resp.content):
        print("  " + line)
    conn.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="footvalue", description="Motor de valor en fútbol")
    parser.add_argument("--version", action="version", version=f"footvalue {__version__}")
    parser.add_argument("--config", default=None, help="ruta a config.yaml (por defecto $FOOTVALUE_CONFIG)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check-config", help="valida config.yaml").set_defaults(func=_cmd_check_config)
    sub.add_parser("init-db", help="crea o migra la base de datos").set_defaults(func=_cmd_init_db)

    ing = sub.add_parser("ingest", help="descarga y carga las fuentes (reanudable)")
    ing.add_argument("--sources", help="subconjunto: football_data,understat,api_football")
    ing.add_argument("--leagues", help="subconjunto de códigos de liga, p. ej. E0,SP1")
    ing.add_argument("--seasons", help="subconjunto de temporadas, p. ej. 2024-2025")
    ing.set_defaults(func=_cmd_ingest)

    rep = sub.add_parser("ingest-reparse", help="vuelve a parsear el crudo ya descargado")
    rep.add_argument("--source", default=None)
    rep.set_defaults(func=_cmd_reparse)

    sub.add_parser("coverage", help="informe de cobertura de datos").set_defaults(func=_cmd_coverage)

    rv = sub.add_parser("review", help="cola de revisión de entity_map")
    rv.add_argument("action", choices=["list", "confirm", "new", "reject"])
    rv.add_argument("entity_map_id", nargs="?", type=int)
    rv.add_argument("internal_id", nargs="?", type=int)
    rv.add_argument("--country", default=None, help="país del equipo nuevo (acción new)")
    rv.set_defaults(func=_cmd_review)

    bt = sub.add_parser("backtest", help="backtest temporal, calibración de w e informe")
    bt.add_argument("--leagues", help="subconjunto de ligas, p. ej. E0,SP1")
    bt.add_argument("--no-ablations", action="store_true", help="omite las ablaciones")
    bt.set_defaults(func=_cmd_backtest)

    sub.add_parser("health", help="comprueba la salud del pipeline").set_defaults(func=_cmd_health)
    sub.add_parser("backup", help="copia verificada de la base y del crudo").set_defaults(func=_cmd_backup)
    rs = sub.add_parser("restore", help="restaura una copia (por defecto la última)")
    rs.add_argument("--file", default=None, help="manifiesto .json o copia .sqlite")
    rs.set_defaults(func=_cmd_restore)

    sub.add_parser("api-football-leagues", help="sugiere api_football_id para config.yaml"
                   ).set_defaults(func=_cmd_api_leagues)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"ERROR de configuración: {exc}", file=sys.stderr)
        return 2
