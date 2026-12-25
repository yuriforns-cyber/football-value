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
    from footvalue.ops.runs import register_run

    config = load_config(args.config)
    args.run_id = setup_logging(config)
    conn = connect(config.database)
    migrate(conn)
    register_run(conn, config, args.run_id, args.command)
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
                                             _csv_list(args.seasons), args.retry_permanent)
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


def _cmd_calibrate_value(args: argparse.Namespace) -> int:
    from footvalue.valuation.calibration import build_calibration, save_calibration

    config, conn = _open(args)
    try:
        cal = build_calibration(conn, config)
    finally:
        conn.close()
    cal["run_id"] = args.run_id
    path = save_calibration(cal, config.paths.models_dir)
    for market, m in cal["markets"].items():
        thr = m["calibrated_threshold"]
        print(f"{market}: EV_cierre = {m['intercept']:+.4f} + {m['slope']:.3f}·EV_pre "
              f"(n={m['n']}; {len(m['buckets'])} tramos de cuota); umbral calibrado "
              f"{'—' if thr is None else f'{thr:.1%}'}")
    print(f"Guardado en {path}")
    return 0


def _resolve_team(conn, name: str | None):
    if not name:
        return None
    row = conn.execute("SELECT team_id FROM teams WHERE lower(canonical_name) = lower(?)",
                       (name,)).fetchone()
    if row is None:
        log.warning("Equipo '%s' no encontrado: la exposición por equipo no se aplicará", name)
        return None
    return row["team_id"]


def _resolve_match(conn, league: str, home_id, away_id):
    """match_id del partido (si ya existe en la base) para el tope por partido."""
    if home_id is None or away_id is None:
        return None
    row = conn.execute(
        "SELECT m.match_id FROM matches m JOIN competitions c USING (competition_id) "
        "WHERE c.code = ? AND m.home_team_id = ? AND m.away_team_id = ? "
        "AND m.match_date >= date('now', '-1 day') ORDER BY m.match_date LIMIT 1",
        (league, home_id, away_id)).fetchone()
    return row["match_id"] if row else None


def _cmd_quote(args: argparse.Namespace) -> int:
    """Valoración de una candidata. DRY-RUN: no escribe nada en la base."""
    import json

    from footvalue.calibration.devig import devig
    from footvalue.ingest.clock import utc_now
    from footvalue.schemas.enums import MARKET_SELECTIONS, MarketId
    from footvalue.valuation.calibration import load_calibration
    from footvalue.valuation.engine import Candidate, assess

    config, conn = _open(args)
    try:
        market = MarketId(args.market)
        p_sharp = p_model = None
        if args.p is not None:
            p_final = args.p
            note = "p indicada a mano"
        else:
            if not args.sharp_odds:
                print("Indica --sharp-odds (todas las selecciones del mercado) o --p.", file=sys.stderr)
                return 2
            odds = [float(x) for x in args.sharp_odds.split(",")]
            sels = list(("home", "draw", "away") if market == MarketId.MATCH_ODDS_1X2
                        else ("over", "under"))
            if len(odds) != len(sels):
                print(f"--sharp-odds necesita {len(sels)} cuotas en orden {sels}", file=sys.stderr)
                return 2
            probs = devig(odds, config.market(market).devig_method.value)
            p_sharp = float(probs[sels.index(args.selection)])
            weights_path = config.paths.models_dir / "blend_weights.json"
            w = 0.0
            if weights_path.exists():
                w = (json.loads(weights_path.read_text())["weights"].get(market.value) or {}).get("w") or 0.0
            if w > 0:
                print("w > 0 requiere el modelo de producción (Fase 4).", file=sys.stderr)
                return 2
            p_final = p_sharp
            note = f"p_final = p_sharp (w = {w:g} según el backtest de la Fase 2)"
        home_id, away_id = _resolve_team(conn, args.home), _resolve_team(conn, args.away)
        match_id = _resolve_match(conn, args.league, home_id, away_id)
        if match_id is None and home_id is not None and away_id is not None:
            log.warning("Partido aún no cargado en la base: el tope por partido no puede ver "
                        "apuestas abiertas de este partido (sí aplican los de equipo y liga)")
        cand = Candidate(market=market.value, selection=args.selection, odds=args.odds,
                         bookmaker=args.bookmaker, p_final=p_final, league=args.league,
                         home_team_id=home_id, away_team_id=away_id, match_key=match_id,
                         line=args.line, p_model=p_model, p_sharp=p_sharp)
        from footvalue.evaluation.clv import recent_clv

        result = assess(cand, config, conn, utc_now(), calibration=load_calibration(config.paths.models_dir),
                        record=False, run_id=args.run_id, recent_clv=recent_clv(conn, config))
    finally:
        conn.close()
    print("\n".join(result.summary_lines()))
    print(f"  ({note}; dry-run: no se ha escrito nada)")
    return 0


def _cmd_kill(args: argparse.Namespace) -> int:
    from footvalue.ingest.clock import utc_now
    from footvalue.valuation.risk import set_kill

    config, conn = _open(args)
    try:
        set_kill(conn, args.command == "kill", args.reason, utc_now(), args.run_id)
    finally:
        conn.close()
    print("Kill switch " + ("ACTIVADO: no se propondrá ningún stake." if args.command == "kill"
                            else "desactivado."))
    return 0


def _cmd_account(args: argparse.Namespace) -> int:
    from datetime import datetime

    from footvalue.ingest.clock import utc_now
    from footvalue.valuation.risk import set_account

    config, conn = _open(args)
    try:
        now = utc_now()
        valid = datetime.fromisoformat(args.since) if args.since else now
        if valid.tzinfo is None:
            from zoneinfo import ZoneInfo
            valid = valid.replace(tzinfo=ZoneInfo(config.risk.timezone))
        set_account(conn, args.bookmaker, args.status, args.max_stake, valid, args.note, now)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()
    print(f"Cuenta {args.bookmaker}: {args.status}" +
          (f", stake máximo {args.max_stake:.2f} €" if args.max_stake else ""))
    return 0


def _cmd_risk_status(args: argparse.Namespace) -> int:
    from footvalue.ingest.clock import utc_now
    from footvalue.valuation.ledger import ledger_state
    from footvalue.valuation.risk import account_state, evaluate_blocks

    config, conn = _open(args)
    try:
        now = utc_now()
        led = ledger_state(conn, config, now)
        print(f"Bankroll {format_amount(led.bankroll)} € (máximo {format_amount(led.peak_bankroll)} €) · "
              f"P&L hoy {led.pnl_today:+.2f} € · semana {led.pnl_week:+.2f} € · "
              f"apostado hoy {led.staked_today:.2f} € · liquidadas {led.n_settled}")
        for b in config.bookmakers.operating:
            acc = account_state(conn, b.id, now)
            print(f"Cuenta {b.name}: {acc.status}" + (f" (máx. {acc.max_stake:.2f} €)" if acc.max_stake else ""))
            from footvalue.evaluation.clv import recent_clv

            blocks = evaluate_blocks(conn, config, led, now, acc, recent_clv(conn, config), record=False)
            print("Bloqueos: " + ("ninguno" if not blocks else "; ".join(x.reason for x in blocks)))
    finally:
        conn.close()
    return 0


def _cmd_evaluate(args: argparse.Namespace) -> int:
    from footvalue.evaluation.report import build_report
    from footvalue.ingest.clock import utc_now

    config, conn = _open(args)
    try:
        path = build_report(conn, config, config.paths.reports_dir / "evaluation", args.run_id,
                            utc_now(), settle=not args.no_settle)
    finally:
        conn.close()
    print(f"Informe: {path}")
    return 0


def _cmd_challenger(args: argparse.Namespace) -> int:
    from footvalue.evaluation.challenger import compare_configs

    config, conn = _open(args)
    try:
        challenger = load_config(args.challenger)
        table = compare_configs(conn, config, challenger, _csv_list(args.leagues))
    finally:
        conn.close()
    out = config.paths.reports_dir / "challenger" / f"{args.run_id}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(out, index=False)
    print(table.to_string(index=False))
    print(f"Guardado en {out}. El challenger solo debe sustituir a la config actual en los "
          "mercados marcados PROMOVER (IC por debajo de 0). No se ha cambiado nada.")
    return 0


def _cmd_book_closing(args: argparse.Namespace) -> int:
    from footvalue.evaluation.clv import record_book_closing
    from footvalue.ingest.clock import utc_now

    config, conn = _open(args)
    try:
        record_book_closing(conn, args.decision_id, args.odds, utc_now())
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()
    print("Cuota de cierre de tu casa registrada (CLV contra tu casa).")
    return 0


def _cmd_daily(args: argparse.Namespace) -> int:
    from footvalue.ops.daily import run_steps

    config = load_config(args.config)
    base = ["--config", args.config] if args.config else []
    steps = [("ingest", lambda: main(base + ["ingest", "--sources", "football_data"])),
             ("evaluate", lambda: main(base + ["evaluate"])),
             ("health", lambda: main(base + ["health"])),
             ("backup", lambda: main(base + ["backup"]))]
    results = run_steps(steps, config.ops.daily_retries, config.ops.daily_retry_wait_seconds,
                        no_retry=frozenset({"health"}))
    return 0 if all(v == "ok" for k, v in results.items() if k != "health") else 1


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


def _cmd_inplay_backtest(args: argparse.Namespace) -> int:
    from footvalue.ingest.clock import iso, utc_now
    from footvalue.models.inplay import run_backtest

    config, conn = _open(args)
    try:
        path, m = run_backtest(conn, config, iso(utc_now()))
    finally:
        conn.close()
    print(f"Directo, medido al descanso en {m['partidos']} partidos ({' a '.join(m['temporadas'])}):")
    for key, name in (("1x2", "1X2"), ("ou", "Goles 2,5")):
        r = m[key]
        print(f"  {name}: error {r['modelo']:.4f}; frecuencia por marcador {r['frecuencia']:.4f}; "
              f"diferencia {r['diferencia']:+.4f} [{r['ic'][0]:+.4f}, {r['ic'][1]:+.4f}]")
    print(f"Guardado en {path}. No mide rentabilidad: no hay cuotas en directo.")
    return 0


def _cmd_tennis(args: argparse.Namespace) -> int:
    from footvalue.ingest.clock import iso, utc_now
    from footvalue.tennis import files, model

    config = load_config(args.config)
    setup_logging(config)
    if not config.tennis.enabled:
        print("El tenis está apagado en config.yaml (tennis.enabled).", file=sys.stderr)
        return 2
    try:
        data = files.load(config)
        path = model.build(data, config, iso(utc_now()))
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"{len(data.files)} ficheros, {len(data.matches)} partidos ({data.invalid} filas ilegibles, "
          f"{data.duplicated} repetidas).")
    state = model.load_state(config)
    for name, tour in state["tours"].items():
        m = tour["metrics"]
        if m is None:
            print(f"  {name}: sin años suficientes con cuotas para medirlo.")
            continue
        print(f"  {name}: {m['n']} partidos ({m['years'][0]}-{m['years'][1]}). Error: modelo {m['model']:.4f}, "
              f"mercado {m['market']:.4f}, mezcla {m['blend']:.4f}; mezcla − mercado {m['diff']:+.4f} "
              f"[{m['ic'][0]:+.4f}, {m['ic'][1]:+.4f}] -> se usa "
              f"{'la mezcla' if tour['use_blend'] else 'solo el mercado'}")
    for problem in state["problems"]:
        print(f"  Aviso: {problem}")
    print(f"Guardado en {path}")
    return 0


def _scan_once(config, conn, run_id: str):
    from footvalue.scan import factory, runner

    return runner.run_scan(conn, config, provider=factory.make_provider(conn, config),
                           fixtures_client=factory.fixtures_client(config),
                           models_for=factory.models_loader(conn, config), run_id=run_id)


def _refresh_results(config, conn) -> None:
    """Descarga resultados solo si hay señales pendientes de partidos ya jugados, y las liquida.

    La propia descarga se limita a una vez cada `refresh_after_hours`.
    """
    from footvalue.evaluation.paper import settle_paper
    from footvalue.ingest.clock import utc_now

    now = utc_now()
    leagues = [r[0] for r in conn.execute(
        "SELECT DISTINCT c.code FROM paper_bets p JOIN competitions c USING (competition_id) "
        "WHERE p.outcome IS NULL AND p.match_date < ?", (now.date().isoformat(),))]
    if not leagues:
        return
    start = now.year if now.month >= 7 else now.year - 1
    _pipeline(config, conn).run(["football_data"], leagues, [f"{start}-{start + 1}"])
    settle_paper(conn, config, now)


def _cmd_validate_markets(args: argparse.Namespace) -> int:
    """Mide con partidos pasados las probabilidades de los mercados derivados del marcador."""
    from footvalue.ingest.clock import utc_now
    from footvalue.validation import derived

    config, conn = _open(args)
    try:
        doc = derived.run(conn, config, utc_now())
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    good = [k for k, c in doc["casos"].items() if c["apta"]]
    print(f"{doc['partidos']} partidos. Apuestas con el cálculo comprobado: {len(good)} de {len(doc['casos'])}")
    for key, c in doc["casos"].items():
        print(f"  {key}: {'apta' if c['apta'] else 'NO apta: ' + c['motivo']}")
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    from footvalue.ingest.clock import utc_now
    from footvalue.validation import history, report

    config, conn = _open(args)
    try:
        result = report.run(conn, config, args.run_id, utc_now())
    except history.NoBacktest as exc:
        print(f"No se puede validar: {exc}.", file=sys.stderr)
        return 2
    finally:
        conn.close()
    seasons = result["periodos"]["prueba"]
    print(f"Prueba histórica {seasons[0]} a {seasons[-1]} (simulada, 1 unidad por apuesta)")
    print(f"{'Método':<27}{'Cuota':<26}{'Mercado':<17}{'Apuestas':>9}{'Rentab.':>9}"
          f"{'Margen':>19}{'CLV':>8}  Evidencia")
    for r in result["resumen"]:
        margin = "" if r["yield_lo"] != r["yield_lo"] else f"{r['yield_lo']:+.1%} a {r['yield_hi']:+.1%}"
        print(f"{report.METHOD_LABEL[r['method']]:<27}{report.house_label(r['house'], config):<26}"
              f"{r['market']:<17}{r['apuestas']:>9}{r['yield']:>+9.1%}{margin:>19}{r['clv']:>+8.1%}  "
              f"{report.LEVEL_LABEL[r['evidencia']]}")
    print("Una simulación no demuestra que se gane dinero. Detalle en la página «Validación».")
    return 0


def _cmd_scan(args: argparse.Namespace) -> int:
    import time

    from footvalue.ingest.clock import utc_now
    from footvalue.scan import factory, runner

    config, conn = _open(args)
    try:
        if why := factory.missing(config):
            print(f"No se puede escanear: {why}.", file=sys.stderr)
            return 2
        while True:
            try:
                rep = _scan_once(config, conn, args.run_id)
            except runner.ScanBusy as exc:
                print(f"No se escanea: {exc}.", file=sys.stderr)
                return 1
            print(f"Escáner {rep.status}: {rep.message()}")
            _refresh_results(config, conn)
            if not args.loop:
                return 1 if rep.status == "error" else 0
            if rep.permanent:
                print("Se detiene: repetirlo no lo arreglaría.", file=sys.stderr)
                return 1
            wait = runner.next_wait(config, factory.make_provider(conn, config).budget.left(), utc_now())
            print(f"Próxima pasada en {wait.total_seconds() / 60:.0f} min. Para pararlo: Ctrl+C")
            time.sleep(wait.total_seconds())
    except KeyboardInterrupt:
        print("Escáner parado.")
        return 0
    finally:
        conn.close()


def _cmd_scan_setup(args: argparse.Namespace) -> int:
    """Comprueba la clave y que el proveedor habla como dice su documentación."""
    from footvalue.ingest.http import FetchError
    from footvalue.ingest.parsers.base import ParseError
    from footvalue.scan import factory
    from footvalue.scan.oddspapi import QuotaExceeded

    config, conn = _open(args)
    cfg = config.sources.oddspapi
    if get_secret(cfg.api_key_env, required=False) is None:
        print(f"Falta tu clave: escríbela en el fichero .env, en {cfg.api_key_env}=", file=sys.stderr)
        conn.close()
        return 2
    try:
        provider = factory.make_provider(conn, config)
        plan: dict = {}
        for sub in provider.account().get("subscriptions") or []:
            plan |= sub.get("bookmakers") or {}
            print(f"Plan: {sub.get('request_count')} de {sub.get('request_limit')} peticiones usadas")
        missing_books = [s for s in (*cfg.bookmakers.values(), cfg.reference) if s not in plan]
        for slug in (*cfg.bookmakers.values(), cfg.reference):
            print(f"  Casa {slug}: {'incluida' if slug in plan else 'NO aparece en tu plan'}")
        good, issues = provider.tournaments()
        for league, number in good.items():
            print(f"  Liga {league}: correcta (torneo {number})")
        for issue in issues:
            league = issue.split(":")[0]
            options = provider.candidates(cfg.tournaments[league].category)
            print(f"  {issue}. Opciones: " + "; ".join(f"{i} {n}" for i, n in options[:30]))
        wanted = {(m.value, line): kind for m, kind in config.scanner.markets.items()
                  for line in (config.market(m).lines or [None])}
        found = {(m, line) for m, line, _ in provider.markets(wanted).values()}
        for market, line in wanted:
            print(f"  Mercado {market}{'' if line is None else f' {line:g}'}: "
                  f"{'correcto' if (market, line) in found else 'NO encontrado'}")
        ok = not issues and found == set(wanted) and not missing_books
        print("Todo listo." if ok else "Hay puntos que revisar antes de activar el escáner.")
        return 0 if ok else 1
    except (FetchError, ParseError, QuotaExceeded) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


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
    ing.add_argument("--retry-permanent", action="store_true",
                     help="reintenta también los fallos permanentes (p. ej. cuenta reactivada)")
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

    sub.add_parser("calibrate-value", help="calibra encogimiento del EV y umbrales").set_defaults(
        func=_cmd_calibrate_value)
    q = sub.add_parser("quote", help="valora una apuesta candidata (dry-run, no escribe)")
    q.add_argument("--market", required=True)
    q.add_argument("--selection", required=True)
    q.add_argument("--odds", type=float, required=True, help="cuota de tu casa")
    q.add_argument("--bookmaker", default="winamax")
    q.add_argument("--line", type=float, default=None)
    q.add_argument("--league", required=True)
    q.add_argument("--home", default=None)
    q.add_argument("--away", default=None)
    q.add_argument("--sharp-odds", default=None,
                   help="cuotas de referencia de TODAS las selecciones (p. ej. 2.10,3.40,3.60)")
    q.add_argument("--p", type=float, default=None, help="probabilidad final indicada a mano")
    q.set_defaults(func=_cmd_quote)
    for name, helptext in (("kill", "activa el kill switch"), ("unkill", "desactiva el kill switch")):
        k = sub.add_parser(name, help=helptext)
        k.add_argument("--reason", required=True)
        k.set_defaults(func=_cmd_kill)
    ac = sub.add_parser("account", help="registra el estado de una cuenta (normal/limited/closed)")
    ac.add_argument("--bookmaker", required=True)
    ac.add_argument("--status", required=True, choices=["normal", "limited", "closed"])
    ac.add_argument("--max-stake", type=float, default=None)
    ac.add_argument("--since", default=None, help="fecha ISO desde la que aplica (por defecto, ahora)")
    ac.add_argument("--note", default=None)
    ac.set_defaults(func=_cmd_account)
    sub.add_parser("risk-status", help="bankroll, cuentas y bloqueos activos").set_defaults(
        func=_cmd_risk_status)

    ev = sub.add_parser("evaluate", help="liquida lo pendiente e informe de rendimiento (CLV, ROI, vetos)")
    ev.add_argument("--no-settle", action="store_true", help="no liquidar automáticamente")
    ev.set_defaults(func=_cmd_evaluate)
    ch = sub.add_parser("challenger", help="compara una config candidata con la actual fuera de muestra")
    ch.add_argument("challenger", help="ruta a la config candidata")
    ch.add_argument("--leagues", default=None)
    ch.set_defaults(func=_cmd_challenger)
    bc = sub.add_parser("book-closing", help="registra la cuota de cierre de tu casa para una decisión")
    bc.add_argument("decision_id", type=int)
    bc.add_argument("odds", type=float)
    bc.set_defaults(func=_cmd_book_closing)
    sub.add_parser("daily", help="tarea diaria con reintentos (ingesta, evaluación, salud, copia)"
                   ).set_defaults(func=_cmd_daily)

    sub.add_parser("health", help="comprueba la salud del pipeline").set_defaults(func=_cmd_health)
    sub.add_parser("backup", help="copia verificada de la base y del crudo").set_defaults(func=_cmd_backup)
    rs = sub.add_parser("restore", help="restaura una copia (por defecto la última)")
    rs.add_argument("--file", default=None, help="manifiesto .json o copia .sqlite")
    rs.set_defaults(func=_cmd_restore)

    sub.add_parser("api-football-leagues", help="sugiere api_football_id para config.yaml"
                   ).set_defaults(func=_cmd_api_leagues)

    sc = sub.add_parser("scan", help="escáner: cuotas de Winamax contra la referencia (papel y avisos)")
    sc.add_argument("--loop", action="store_true", help="repite hasta que lo pares")
    sc.set_defaults(func=_cmd_scan)
    sub.add_parser("scan-setup", help="comprueba tu clave de OddsPapi, ligas y mercados"
                   ).set_defaults(func=_cmd_scan_setup)
    sub.add_parser("validate", help="mide la rentabilidad histórica por casa, mercado y liga"
                   ).set_defaults(func=_cmd_validate)
    sub.add_parser("validate-markets", help="comprueba los cálculos de los mercados derivados del marcador"
                   ).set_defaults(func=_cmd_validate_markets)
    sub.add_parser("inplay-backtest", help="ajusta y mide el cálculo en directo (al descanso)"
                   ).set_defaults(func=_cmd_inplay_backtest)
    sub.add_parser("tennis", help="lee tus ficheros de tenis, ajusta el modelo y lo mide"
                   ).set_defaults(func=_cmd_tennis)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"ERROR de configuración: {exc}", file=sys.stderr)
        return 2
