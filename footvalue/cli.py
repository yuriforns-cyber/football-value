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
from footvalue.settings import ConfigError, config_version, load_config

log = logging.getLogger("footvalue")


def format_amount(value: float) -> str:
    """Formato español: 5.000,00."""
    return f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="footvalue", description="Motor de valor en fútbol")
    parser.add_argument("--version", action="version", version=f"footvalue {__version__}")
    parser.add_argument("--config", default=None, help="ruta a config.yaml (por defecto $FOOTVALUE_CONFIG)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check-config", help="valida config.yaml").set_defaults(func=_cmd_check_config)
    sub.add_parser("init-db", help="crea o migra la base de datos").set_defaults(func=_cmd_init_db)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"ERROR de configuración: {exc}", file=sys.stderr)
        return 2
