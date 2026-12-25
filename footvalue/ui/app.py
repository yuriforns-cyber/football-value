"""Interfaz Streamlit de footvalue. Ejecutar con `make ui`.

Toda la lógica está en footvalue/ui/service.py (testada sin navegador); aquí solo
hay formularios y presentación.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import date, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from footvalue import alerts
from footvalue.db.connection import connect
from footvalue.db.migrate import migrate
from footvalue.evaluation import paper
from footvalue.ingest.clock import utc_now
from footvalue.ingest.http import FetchError, RequestsClient, build_user_agent
from footvalue.ingest.parsers.base import ParseError
from footvalue.logging_setup import setup_logging
from footvalue.models import derived
from footvalue.models.dataset import load_dataset
from footvalue.models.production import fit_league
from footvalue.ops.runs import register_run
from footvalue.schemas.enums import MarketId
from footvalue.settings import config_version, get_secret, load_config
from footvalue.ui import extra, opportunities, radar
from footvalue.ui import validation as validation_page
from footvalue.ui import service as svc
from footvalue.valuation.calibration import load_calibration
from footvalue.valuation.ledger import ledger_state
from footvalue.valuation.risk import account_state, evaluate_blocks, set_account, set_kill

log = logging.getLogger(__name__)

SEMAPHORE = {"verde": "🟢", "ámbar": "🟠", "rojo": "🔴"}
MARKET_LABEL = {"match_odds_1x2": "1X2", "total_goals": "Goles O/U",
                "total_cards": "Tarjetas", "total_corners": "Córners"}
SEL_LABEL = {"home": "Local", "draw": "Empate", "away": "Visitante", "over": "Más", "under": "Menos"}
PAPER_LABEL = MARKET_LABEL | {m: s.label for m, s in derived.MARKETS.items()}
EXTRA_PAGES = ("En directo", "Tenis", "Escáner", "Avisos", "Acceso")
WEEKDAYS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")


@st.cache_resource
def _load_config_cached(path: str, mtime: float):
    """Caché por (ruta, fecha de modificación): editar config.yaml se aplica sin reiniciar."""
    config = load_config(path)
    run_id = setup_logging(config)
    return config, run_id


def _config():
    from footvalue.settings import resolve_config_path

    path = resolve_config_path()
    return _load_config_cached(str(path), path.stat().st_mtime)


def _conn():
    config, run_id = _config()
    conn = connect(config.database)
    migrate(conn)
    register_run(conn, config, run_id, "ui")
    return conn


@st.cache_resource(show_spinner="Ajustando modelos de la liga…")
def _models(league: str, as_of: date, cfg_version: str, db_path: str, data_stamp: str):
    """Se reajusta si cambia el día, la config, la base o hay ingesta nueva (data_stamp)."""
    config, _ = _config()
    conn = connect(config.database)
    try:
        df = load_dataset(conn, [league])
    finally:
        conn.close()
    return fit_league(df, league, pd.Timestamp(as_of), config)


def _data_stamp() -> str:
    conn = _conn()
    try:
        row = conn.execute("SELECT MAX(fetched_at) FROM raw_files").fetchone()
        return str(row[0])
    finally:
        conn.close()


def _teams(conn, league: str) -> dict[str, int]:
    rows = conn.execute(
        "SELECT DISTINCT t.team_id, t.canonical_name FROM matches m JOIN competitions c USING (competition_id) "
        "JOIN teams t ON t.team_id IN (m.home_team_id, m.away_team_id) "
        "WHERE c.code = ? AND m.season IN (SELECT DISTINCT m2.season FROM matches m2 "
        "JOIN competitions c2 USING (competition_id) WHERE c2.code = ? ORDER BY m2.season DESC LIMIT 2) "
        "ORDER BY t.canonical_name", (league, league)).fetchall()
    return {r["canonical_name"]: r["team_id"] for r in rows}


def _odds_inputs(config, key: str) -> list[svc.OddsInput]:
    inputs = []
    tabs = st.tabs([MARKET_LABEL[m] for m in svc.SELECTIONS])
    for tab, market in zip(tabs, svc.SELECTIONS):
        with tab:
            mcfg = config.market(MarketId(market))
            if not mcfg.betting_enabled:
                st.info("Mercado desactivado para apostar en config (betting_enabled = false). "
                        "Puedes ver el precio, pero no habrá señal.")
            line = None
            if mcfg.lines:
                line = st.selectbox("Línea", mcfg.lines, key=f"{key}-{market}-line")
            sels = svc.SELECTIONS[market]
            cols = st.columns(len(sels))
            house, ref = {}, {}
            for col, sel in zip(cols, sels):
                with col:
                    h = st.number_input(f"{SEL_LABEL[sel]} · tu casa", min_value=0.0, step=0.01,
                                        format="%.2f", key=f"{key}-{market}-{sel}-h")
                    r = st.number_input(f"{SEL_LABEL[sel]} · referencia", min_value=0.0, step=0.01,
                                        format="%.2f", key=f"{key}-{market}-{sel}-r",
                                        help="Cuota de referencia (ADR 0003: media del mercado sin "
                                             "Pinnacle). Rellena todas las selecciones o ninguna.")
                    if h > 1:
                        house[sel] = h
                    if r > 1:
                        ref[sel] = r
            if house:
                inputs.append(svc.OddsInput(market, line, house, ref))
    return inputs


def page_sheet(config, run_id):
    conn = _conn()
    try:
        st.header("Ficha de partido")
        bookmakers = [b.id for b in config.bookmakers.operating]
        c1, c2, c3 = st.columns(3)
        league = c1.selectbox("Liga", [lg.code for lg in config.enabled_leagues],
                              format_func=lambda c: f"{c} · {config.league(c).name}")
        bookmaker = c2.selectbox("Casa", bookmakers,
                                 index=bookmakers.index(config.ui.default_bookmaker)
                                 if config.ui.default_bookmaker in bookmakers else 0)
        # Streamlit olvida los controles que no se pintan: sin esto, visitar otra página
        # apagaría el Dry-run y una prueba acabaría guardada.
        if "dry_run" not in st.session_state:
            st.session_state["dry_run"] = st.session_state.get("dry_run_saved", False)
        dry_run = c3.toggle("Dry-run (no escribe)", key="dry_run")
        st.session_state["dry_run_saved"] = dry_run
        teams = _teams(conn, league)
        if len(teams) < 2:
            st.warning("No hay equipos recientes de esta liga en la base. Ejecuta `make ingest`.")
            return
        names = list(teams)
        c1, c2, c3, c4 = st.columns(4)
        home = c1.selectbox("Local", names, index=0)
        away = c2.selectbox("Visitante", names, index=1 if len(names) > 1 else 0)
        match_date = c3.date_input("Fecha", value=date.today() + timedelta(days=1))
        kickoff = c4.time_input("Hora (Madrid)", value=None)
        refs = dict(conn.execute("SELECT canonical_name, referee_id FROM referees ORDER BY 1").fetchall())
        referee = st.selectbox("Árbitro (opcional; afecta a tarjetas)", ["—"] + list(refs))
        odds = _odds_inputs(config, "sheet")
        if home == away:
            st.error("Local y visitante deben ser distintos.")
            return
        if st.button("Calcular ficha", type="primary", disabled=not odds):
            match = svc.MatchInput(league, teams[home], teams[away], match_date, kickoff,
                                   refs.get(referee))
            models = _models(league, date.today() + timedelta(days=1), config_version(config),
                             str(config.database.path), _data_stamp())
            cands = svc.build_candidates(models, match, odds, config, conn, utc_now(), bookmaker,
                                         load_calibration(config.paths.models_dir))
            # calc_id: cada cálculo estrena sus casillas (stake real, motivo); si no, Streamlit
            # conservaría los valores tecleados o sugeridos en la ficha anterior.
            calc_id = st.session_state.get("calc_id", 0) + 1
            st.session_state["calc_id"] = calc_id
            st.session_state["sheet"] = {"match": match, "cands": cands, "bookmaker": bookmaker,
                                         "calc_id": calc_id,
                                         "paper": _save_paper(conn, config, models, match, cands,
                                                              bookmaker, dry_run, run_id),
                                         "label": f"{home} – {away} ({match_date})"}
        sheet = st.session_state.get("sheet")
        if not sheet:
            st.caption("Introduce al menos una cuota de tu casa y pulsa «Calcular ficha».")
            return
        _render_sheet(config, conn, sheet, dry_run, run_id)
    finally:
        conn.close()


def _save_paper(conn, config, models, match, cands, bookmaker, dry_run, run_id) -> tuple[str, str]:
    """Guarda las señales como apuestas en papel. Devuelve (tipo de aviso, texto)."""
    if dry_run:
        n = len(paper.value_signals(cands))
        return "info", f"Papel: Dry-run activado, no se guarda nada ({n} señal(es) en esta ficha)."
    try:
        rep = paper.record_signals(conn, config, models, match, cands, bookmaker=bookmaker,
                                   now=utc_now(), run_id=run_id)
    except (sqlite3.Error, ValueError) as exc:  # la ficha se enseña igual, pero avisando
        log.exception("No se pudieron guardar las señales en papel")
        return "error", f"Papel: NO se han podido guardar las señales ({exc})."
    return ("warning" if rep.skipped else "success" if rep.saved else "info"), rep.message()


def _render_sheet(config, conn, sheet, dry_run, run_id):
    cands = sheet["cands"]
    st.subheader(f"Candidatas · {sheet['label']}")
    kind, text = sheet["paper"]
    getattr(st, kind)(text)
    f1, f2, f3 = st.columns(3)
    markets = f1.multiselect("Mercado", sorted({c.market for c in cands}),
                             default=sorted({c.market for c in cands}), format_func=MARKET_LABEL.get)
    only_signal = f2.toggle("Solo con señal", value=False)
    odds_range = f3.slider("Rango de cuota", 1.0, 15.0, (1.0, 15.0), 0.1)
    shown = [c for c in cands if c.market in markets and (c.assessment.signal or not only_signal)
             and odds_range[0] <= c.house_odds <= odds_range[1]]
    frame = svc.sheet_frame(shown)
    view = frame.copy()
    if not view.empty:
        view["mercado"] = view["mercado"].map(MARKET_LABEL)
        view["selección"] = view["selección"].map(SEL_LABEL)
        view["línea"] = view["línea"].map(lambda x: "" if pd.isna(x) else f"{x:g}")
        view["semáforo"] = view["semáforo"].map(lambda x: f"{SEMAPHORE[x]} {x}")
        for col in ("EV", "EV encogido", "umbral"):
            view[col] = view[col].map(lambda x: f"{x:+.2%}" if col != "umbral" else f"{x:.2%}")
    st.dataframe(view, hide_index=True, width="stretch")
    st.download_button("Exportar ficha (CSV)", frame.to_csv(index=False).encode("utf-8"),
                       file_name="ficha_footvalue.csv", mime="text/csv")
    models = _models(sheet["match"].league, date.today() + timedelta(days=1), config_version(config),
                     str(config.database.path), _data_stamp())
    calibration = load_calibration(config.paths.models_dir)
    for i, cv in enumerate(shown):
        a = cv.assessment
        wid = f"{sheet['calc_id']}-{cv.market}-{cv.selection}-{cv.line}"
        line = f" {cv.line:g}" if cv.line is not None else ""
        title = (f"{SEMAPHORE[cv.semaphore]} {MARKET_LABEL[cv.market]} · {SEL_LABEL[cv.selection]}{line} "
                 f"@ {cv.house_odds:.2f} · EV {cv.ev:+.1%} (encogido {cv.ev_shrunk:+.1%}) · "
                 f"stake {cv.stake:.2f} € · {'APOSTAR' if a.signal else 'no apostar'}")
        with st.expander(title):
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Cuota justa", f"{1 / cv.p_final:.3f}")
            c2.metric("Cuota casa", f"{cv.house_odds:.2f}")
            c3.metric("EV / encogido", f"{cv.ev:+.2%}", f"{cv.ev_shrunk:+.2%}")
            c4.metric("Stake sugerido", f"{cv.stake:.2f} €")
            st.write(f"p_modelo {cv.p_model:.4f} · p_sharp "
                     f"{'—' if cv.p_sharp is None else f'{cv.p_sharp:.4f}'} · p_final {cv.p_final:.4f} "
                     f"(w = {cv.w:g}) · umbral {a.threshold:.2%} ({a.threshold_source})")
            st.write(f"Semáforo **{cv.semaphore}**: " + ("; ".join(cv.semaphore_reasons) or "muestra y "
                                                          "acuerdo con el mercado suficientes"))
            if cv.p_raw is not None:
                st.caption(f"Probabilidad corregida con la frecuencia reciente de la liga; el modelo "
                           f"sin corregir daba {cv.p_raw:.4f}.")
            if cv.w == 0:
                st.caption("Con w = 0 el precio final es el del mercado (Fase 2). Las variables "
                           "muestran qué opina el modelo, no qué fija el precio.")
            st.write("**Variables con más peso** (contribución a log de la tasa esperada):")
            st.dataframe(pd.DataFrame(cv.contributions, columns=["variable", "contribución"]),
                         hide_index=True)
            for b in a.blocks:
                st.error(f"Bloqueo: {b.reason}")
            for f in a.filters:
                st.warning(f"Filtro: {f}")
            if a.stake is not None:
                st.caption(a.stake.reason)
            ca, cr = st.columns(2)
            with ca:
                stake_real = st.number_input("Stake real (€)", min_value=0.0, value=float(cv.stake),
                                             step=0.5, key=f"sr-{wid}")
                if st.button("Aceptar", key=f"acc-{i}", type="primary"):
                    _record(config, models, sheet, cv, "accepted", dry_run, run_id, calibration,
                            stake_real=stake_real)
            with cr:
                tmpl = st.selectbox("Motivo de rechazo", config.ui.reject_reasons, key=f"rt-{wid}")
                text = st.text_input("Detalle (opcional)", key=f"rx-{wid}")
                if st.button("Rechazar", key=f"rej-{i}"):
                    _record(config, models, sheet, cv, "rejected", dry_run, run_id, calibration,
                            template=tmpl, text=text)


def _record(config, models, sheet, cv, action, dry_run, run_id, calibration, stake_real=None,
            template=None, text=None):
    conn = _conn()
    try:
        res = svc.record_decision(conn, config, models, sheet["match"], cv, action=action,
                                  now=utc_now(), bookmaker=sheet["bookmaker"],
                                  reject_template=template, reject_text=text,
                                  stake_real=stake_real, dry_run=dry_run, run_id=run_id,
                                  calibration=calibration)
    except ValueError as exc:
        st.error(str(exc))
        return
    finally:
        conn.close()
    (st.info if res.dry_run else st.success)(res.message)


@st.cache_data(ttl=3600, show_spinner="Descargando los próximos partidos…")
def _fixtures(cfg_version: str):
    """Como mucho una descarga por hora: la fuente solo cambia unas pocas veces al día."""
    config, _ = _config()
    contact = get_secret(config.http.contact_env, required=False)
    return radar.fetch_fixtures(RequestsClient(build_user_agent(config.http, contact)), config)


def _radar_odds(price, show_reference: bool) -> str:
    text = "—" if price.min_odds is None else f"{price.min_odds:.2f}"
    if show_reference and price.reference is not None:
        text += f" (media {price.reference:.2f})"
    return text.replace(".", ",")


def _radar_row(match) -> dict:
    fx = match.fixture
    day = match.kickoff.date() if match.kickoff else fx.match_date
    hour = f" {match.kickoff:%H:%M}" if match.kickoff else ""
    return {"Cuándo": f"{WEEKDAYS[day.weekday()]} {day:%d/%m}{hour}",
            "Partido": f"{fx.home} – {fx.away}"}


def page_radar(config):
    st.header("Radar")
    st.write("Cada número es la **cuota mínima** que tiene que pagar Winamax para que haya valor. "
             "Compárala con lo que ves en Winamax: si paga **eso o más**, rellena la "
             "«Ficha de partido» con las cuotas de ese momento. Si paga menos, no apuestes.")
    if st.button("Volver a descargar"):
        _fixtures.clear()
    try:
        data = _fixtures(config_version(config))
    except (FetchError, ParseError) as exc:
        st.error("No se han podido descargar los próximos partidos. Prueba otra vez dentro de un "
                 f"rato con «Volver a descargar». Detalle: {exc}")
        return
    if data.updated_at:
        local = data.updated_at.astimezone(ZoneInfo(config.risk.timezone))
        st.caption(f"Partidos y cuotas medias actualizados por football-data el {local:%d/%m} a las "
                   f"{local:%H:%M} (hora de Madrid). No son en directo: antes de apostar, mira la "
                   "media actual.")
    if data.invalid_rows:
        st.warning(f"Se han saltado {data.invalid_rows} filas que la fuente trae mal escritas.")
    conn = _conn()
    try:
        matches = radar.upcoming(data.fixtures, config, conn, utc_now())
    finally:
        conn.close()
    if not matches:
        st.info("Ahora mismo no hay próximos partidos publicados de tus ligas.")
        return
    calibration = load_calibration(config.paths.models_dir)

    def models_for(league: str):
        return _models(league, date.today() + timedelta(days=1), config_version(config),
                       str(config.database.path), _data_stamp())

    with_matches = {m.league for m in matches}
    leagues = [lg.code for lg in config.enabled_leagues if lg.code in with_matches]
    label = lambda c: f"{c} · {config.league(c).name}"  # noqa: E731
    view = st.radio("Mercado", ["1X2 y goles", "Tarjetas"], horizontal=True)
    if view == "1X2 y goles":
        _radar_markets(config, matches, leagues, label, calibration, models_for)
    else:
        _radar_cards(config, matches, leagues, label, calibration, models_for)


def _radar_markets(config, matches, leagues, label, calibration, models_for):
    chosen = st.multiselect("Ligas", leagues, format_func=label, placeholder="Todas")
    show_reference = st.toggle("Ver también la cuota media", value=False)
    names = {("match_odds_1x2", "home"): "Local", ("match_odds_1x2", "draw"): "Empate",
             ("match_odds_1x2", "away"): "Visitante", ("total_goals", "over"): "+2,5",
             ("total_goals", "under"): "−2,5"}
    rows = []
    for m in matches:
        if chosen and m.league not in chosen:
            continue
        prices = {names[p.market, p.selection]: _radar_odds(p, show_reference)
                  for p in radar.market_prices(m, config, calibration, models_for)}
        rows.append(_radar_row(m) | {n: prices.get(n, "") for n in names.values()}
                    | {"Liga": config.league(m.league).name})
    _radar_table(rows)
    st.caption("+2,5 / −2,5: más / menos de 2,5 goles. «—»: con ninguna cuota de las que admite la app habría señal. "
               "Casilla vacía: la fuente no trae la cuota media.")


def _radar_cards(config, matches, leagues, label, calibration, models_for):
    st.warning("Aquí el precio sale **solo de tu modelo**, sin mercado con el que compararlo: "
               "es menos fiable que 1X2 y goles. Amarilla = 1, roja = 2.")
    league = st.selectbox("Liga", leagues, format_func=label)
    rows = []
    for m in matches:
        if m.league != league:
            continue
        prices = radar.card_prices(m, config, calibration, models_for)
        row = _radar_row(m)
        row |= {f"{'+' if p.selection == 'over' else '−'}{p.line:g}".replace(".", ","): _radar_odds(p, False)
                for p in sorted(prices, key=lambda p: (p.line, p.selection != "over"))}
        row["Fiabilidad"] = f"{SEMAPHORE[prices[0].semaphore]} {prices[0].semaphore}" if prices else ""
        rows.append(row | {"Árbitro": m.fixture.referee or "sin publicar"})
    _radar_table(rows)
    st.caption("+ / −: más / menos tarjetas que esa línea. «—»: con ninguna cuota de las que admite la app habría señal. Si el árbitro está "
               "«sin publicar», vuelve a mirar cuando se sepa: puede cambiar la cuota mínima.")


def _radar_table(rows):
    frame = pd.DataFrame(rows).fillna("")
    st.dataframe(frame, hide_index=True, width="stretch", height=min(700, 38 + 35 * len(frame)))
    st.download_button("Exportar (CSV)", frame.to_csv(index=False).encode("utf-8-sig"),
                       file_name="radar_footvalue.csv", mime="text/csv")


def page_history(config):
    conn = _conn()
    try:
        st.header("Historial de decisiones")
        df = svc.history(conn)
        if df.empty:
            st.info("Aún no hay decisiones registradas.")
            return
        c1, c2, c3 = st.columns(3)
        leagues = c1.multiselect("Liga", sorted(df["liga"].unique()))
        markets = c2.multiselect("Mercado", sorted(df["mercado"].unique()), format_func=MARKET_LABEL.get)
        actions = c3.multiselect("Acción", ["accepted", "rejected"])
        view = df[(df["liga"].isin(leagues) if leagues else True)
                  & (df["mercado"].isin(markets) if markets else True)
                  & (df["acción"].isin(actions) if actions else True)]
        from footvalue.evaluation.clv import clv_table

        view = view.merge(clv_table(conn, config).rename(columns={"decision_id": "id"}), on="id", how="left")
        st.dataframe(view, hide_index=True, width="stretch")
        st.download_button("Exportar historial (CSV)", view.to_csv(index=False).encode("utf-8"),
                           file_name="historial_footvalue.csv", mime="text/csv")
        st.subheader("Registrar stake real / liquidar")
        c1, c2, c3, c4 = st.columns(4)
        did = c1.number_input("Id de decisión", min_value=1, step=1)
        stake = c2.number_input("Stake real (€)", min_value=0.0, step=0.5)
        if c2.button("Guardar stake real"):
            try:
                svc.set_stake_real(conn, int(did), stake)
                st.success("Stake real guardado.")
            except ValueError as exc:
                st.error(str(exc))
        closing = c4.number_input("Cuota de cierre de tu casa", min_value=0.0, step=0.01)
        if c4.button("Guardar cierre") and closing > 1:
            from footvalue.evaluation.clv import record_book_closing

            try:
                record_book_closing(conn, int(did), closing, utc_now())
                st.success("Cierre registrado (CLV contra tu casa).")
            except ValueError as exc:
                st.error(str(exc))
        outcome = c3.selectbox("Resultado", ["win", "loss", "void", "half_win", "half_loss"])
        if c3.button("Liquidar"):
            try:
                svc.settle(conn, int(did), outcome, utc_now())
                st.success("Apuesta liquidada.")
            except Exception as exc:  # noqa: BLE001 - se muestra al usuario
                st.error(f"No se pudo liquidar: {exc}")
    finally:
        conn.close()


def page_evaluation(config, run_id):
    from footvalue.evaluation.metrics import bets_frame, performance
    from footvalue.evaluation.settle import settle_pending

    conn = _conn()
    try:
        st.header("Evaluación")
        if st.button("Liquidar pendientes con los resultados descargados"):
            rep = settle_pending(conn, config, utc_now())
            paper.settle_paper(conn, config, utc_now())
            st.info(f"{rep.settled} liquidadas · {rep.pending_no_data} sin resultado aún · "
                    f"{rep.manual_needed} para liquidar a mano")
        perf = performance(conn, config)
        if not perf:
            st.info("Aún no hay decisiones registradas.")
            return
        n_min = config.evaluation.min_bets_per_market
        st.caption(f"IC {config.evaluation.confidence_level:.0%}. Con menos de {n_min} apuestas "
                   "liquidadas por mercado el resultado NO es concluyente.")
        for title, key in (("Tus apuestas", "global"), ("Por mercado", "por_mercado"),
                           ("Con y sin tus vetos", "vetos"), ("Vetos por motivo", "vetos_por_motivo")):
            st.subheader(title)
            st.dataframe(perf[key].astype(str), hide_index=True, width="stretch")
        df = bets_frame(conn, config)
        acc = df[(df["action"] == "accepted") & df["outcome"].notna()].sort_values("settled_at")
        if len(acc):
            from footvalue.valuation.ledger import bet_pnl

            acc["pnl"] = [bet_pnl(s, o, r, c) for s, o, r, c in
                          zip(acc["stake_actual"], acc["odds_offered"], acc["outcome"], acc["commission"])]
            st.subheader("Curva de bankroll")
            st.line_chart(pd.DataFrame({"bankroll €": config.bankroll.initial + acc["pnl"].cumsum().to_numpy()},
                                       index=pd.to_datetime(acc["settled_at"])))
        clv = df[(df["action"] == "accepted")].dropna(subset=["clv_sharp"]).sort_values("decided_at")
        if len(clv):
            st.subheader("CLV sharp por apuesta")
            st.bar_chart(pd.DataFrame({"CLV": clv["clv_sharp"].to_numpy()},
                                      index=pd.to_datetime(clv["decided_at"])))
        if len(perf["pendientes"]):
            st.subheader("Pendientes de liquidar")
            st.dataframe(perf["pendientes"], hide_index=True)
    finally:
        conn.close()


def page_paper(config):
    conn = _conn()
    try:
        st.header("Señales en papel")
        st.caption("Cada vez que calculas una ficha con el Dry-run apagado, sus señales de valor se "
                   "guardan aquí solas, a 1 unidad cada una. No es dinero: no cambia tu bankroll, tus "
                   "topes ni la página Evaluación.")
        if st.button("Liquidar señales con los resultados descargados"):
            rep = paper.settle_paper(conn, config, utc_now())
            st.info(f"{rep.settled} liquidadas · {rep.postponed} aplazadas · {rep.pending_no_data} sin "
                    f"resultado aún · {rep.manual_needed} para liquidar a mano")
        notice = st.session_state.pop("paper_notice", None)
        if notice:
            st.success(notice)
        df = paper.paper_frame(conn, config)
        if df.empty:
            st.info("Aún no hay señales guardadas.")
            return
        voided = int((df["outcome"] == "void").sum())
        c1, c2, c3 = st.columns(3)
        c1.metric("Señales", len(df) - voided)
        c2.metric("Liquidadas", int(df["outcome"].isin(["win", "loss"]).sum()))
        c3.metric("Anuladas", voided)
        st.caption(f"Con menos de {config.evaluation.min_bets_per_market} señales liquidadas por "
                   "mercado el resultado NO es concluyente. Si el yield real queda muy por debajo del "
                   "EV previsto, el precio está exagerando el valor.")
        tables = paper.paper_performance(df, config)
        for title, key, labels in (("Total", "global", {}), ("Por mercado", "por_mercado", PAPER_LABEL),
                                   ("Por semáforo", "por_semaforo", {})):
            if key in tables:
                st.subheader(title)
                st.dataframe(_paper_table(tables[key], labels), hide_index=True, width="stretch")
        st.subheader("Listado")
        view = pd.DataFrame({
            "id": df["paper_id"], "partido": df["match_date"], "liga": df["league"],
            "local": df["home"], "visitante": df["away"], "mercado": df["market"].map(opportunities.market_name),
            "selección": [opportunities.bet_name(r.market, r.selection, r.line) for r in df.itertuples()],
            "línea": ["" if pd.isna(r.line) or r.market in derived.MARKETS else f"{r.line:g}"
                      for r in df.itertuples()], "casa": df["bookmaker"],
            "cuota": df["odds"], "cuota justa": (1 / df["p_final"]).round(3),
            "EV": df["ev"].map(_pct), "EV encogido": df["ev_shrunk"].map(_pct),
            "semáforo": df["semaphore"].map(lambda x: f"{SEMAPHORE[x]} {x}"),
            "resultado": [paper.status(r, utc_now().date(), config) for _, r in df.iterrows()],
            "CLV sharp": df["clv_sharp"].map(_pct), "frenada por riesgo": df["held_back"].fillna(""),
            "nota": df["note"].fillna(""), "guardada (UTC)": df["detected_at"].str[:16]})
        st.dataframe(view, hide_index=True, width="stretch")
        st.download_button("Exportar señales (CSV)", view.to_csv(index=False).encode("utf-8-sig"),
                           file_name="senales_papel_footvalue.csv", mime="text/csv")
        pending = df.loc[df["outcome"].isna(), ["paper_id", "home", "away", "market", "selection", "line", "odds"]]
        if pending.empty:
            return
        st.subheader("Anular o liquidar a mano")
        st.caption("Anula una señal si tecleaste mal la cuota, o marca si el partido se aplazó o canceló "
                   "(las tres quedan como nulas y no cuentan). No se borra: queda con tu motivo, y al recalcular la ficha se guarda la correcta.")
        names = {r.paper_id: f"{r.paper_id} · {r.home} – {r.away} · "
                             f"{opportunities.bet_name(r.market, r.selection, r.line)} @ {r.odds:.2f}"
                 for r in pending.itertuples(index=False)}
        c1, c2, c3 = st.columns([3, 1, 2])
        chosen = c1.selectbox("Señal pendiente", list(names), format_func=names.get)
        outcome = c2.selectbox("Resultado", ["void", "postponed", "cancelled", "win", "loss"],
                               format_func={"void": "Anular (error mío)", "postponed": "Aplazada",
                                            "cancelled": "Cancelada", "win": "Ganada",
                                            "loss": "Perdida"}.get)
        note = c3.text_input("Motivo (obligatorio para anular)")
        if st.button("Guardar resultado"):
            try:
                paper.settle_manual(conn, int(chosen), outcome, utc_now(), note)
            except ValueError as exc:
                st.error(str(exc))
            else:
                st.session_state["paper_notice"] = f"Señal {chosen} actualizada."
                st.rerun()
    finally:
        conn.close()


def _pct(x) -> str:
    return "" if x is None or pd.isna(x) else f"{x:+.1%}"


def _paper_table(table: pd.DataFrame, labels: dict[str, str]) -> pd.DataFrame:
    view = table.copy()
    view["grupo"] = view["grupo"].map(lambda g: labels.get(g, g))
    for col in ("EV previsto", "EV encogido previsto", "yield real", "acierto", "CLV sharp"):
        view[col] = view[col].map(_pct if col != "acierto"
                                  else lambda x: "" if pd.isna(x) else f"{x:.1%}")
    for col in ("yield IC", "CLV IC"):
        view[col] = view[col].map(
            lambda t: "" if any(v is None for v in t) else f"{_pct(t[0])} a {_pct(t[1])}")
    return view


def page_risk(config, run_id):
    conn = _conn()
    try:
        st.header("Riesgo")
        now = utc_now()
        led = ledger_state(conn, config, now)
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Bankroll", f"{led.bankroll:,.2f} €")
        c2.metric("Máximo", f"{led.peak_bankroll:,.2f} €")
        c3.metric("P&L hoy / semana", f"{led.pnl_today:+.2f} €", f"{led.pnl_week:+.2f} €")
        c4.metric("Apostado hoy", f"{led.staked_today:.2f} €")
        for b in config.bookmakers.operating:
            acc = account_state(conn, b.id, now)
            blocks = evaluate_blocks(conn, config, led, now, acc, record=False)
            st.write(f"Cuenta **{b.name}**: {acc.status}"
                     + (f" (máx. {acc.max_stake:.2f} €)" if acc.max_stake else ""))
            if blocks:
                for x in blocks:
                    st.error(x.reason)
            else:
                st.success("Sin bloqueos activos")
        st.subheader("Kill switch")
        reason = st.text_input("Motivo")
        k1, k2 = st.columns(2)
        if k1.button("ACTIVAR kill switch", type="primary", disabled=not reason.strip()):
            set_kill(conn, True, reason, now, run_id)
            st.warning("Kill switch activado.")
        if k2.button("Desactivar", disabled=not reason.strip()):
            set_kill(conn, False, reason, now, run_id)
            st.success("Kill switch desactivado.")
        st.subheader("Estado de la cuenta")
        a1, a2, a3 = st.columns(3)
        bm = a1.selectbox("Casa", [b.id for b in config.bookmakers.operating])
        status = a2.selectbox("Estado", ["normal", "limited", "closed"])
        max_stake = a3.number_input("Stake máximo (si limitada)", min_value=0.0, step=1.0)
        note = st.text_input("Nota")
        if st.button("Registrar estado de la cuenta"):
            try:
                set_account(conn, bm, status, max_stake or None, now, note or None, now)
                st.success("Estado registrado.")
            except ValueError as exc:
                st.error(str(exc))
    finally:
        conn.close()


def _alert_badge():
    conn = _conn()
    try:
        n = alerts.unseen(conn, utc_now())
    finally:
        conn.close()
    if n:
        st.sidebar.warning(f"{n} aviso(s) sin ver: página «Avisos»")


def _page_extra(config, run_id, page):
    conn = _conn()
    try:
        if page == "Oportunidades":
            opportunities.page(config, conn, opportunities.referee_lookup(
                config, conn, lambda: _fixtures(config_version(config))))
        elif page == "En directo":
            extra.page_live(config, conn, lambda: _fixtures(config_version(config)))
        elif page == "Escáner":
            def models_for(league: str):
                return _models(league, date.today() + timedelta(days=1), config_version(config),
                               str(config.database.path), _data_stamp())

            extra.page_scanner(config, conn, run_id, models_for)
        else:
            extra.page_alerts(config, conn)
    finally:
        conn.close()


def main():
    st.set_page_config(page_title="footvalue", page_icon="⚽", layout="wide")
    config, run_id = _config()
    if not extra.gate(config):
        return
    st.sidebar.title("footvalue")
    page = st.sidebar.radio("Página", ["Ficha de partido", "Oportunidades", "Radar", "Señales en papel", "Historial",
                                       "Evaluación", "Validación", "Riesgo", *EXTRA_PAGES])
    st.sidebar.caption(f"Modelo {config.model.version} · config {config_version(config)[:8]} · "
                       f"run {run_id}")
    _alert_badge()
    if page == "Ficha de partido":
        page_sheet(config, run_id)
    elif page == "Radar":
        page_radar(config)
    elif page == "Señales en papel":
        page_paper(config)
    elif page == "Historial":
        page_history(config)
    elif page == "Evaluación":
        page_evaluation(config, run_id)
    elif page == "Validación":
        conn = _conn()
        try:
            validation_page.page(config, conn)
        finally:
            conn.close()
    elif page == "Riesgo":
        page_risk(config, run_id)
    elif page == "Acceso":
        extra.page_access(config)
    elif page == "Tenis":
        extra.page_tennis(config)
    else:
        _page_extra(config, run_id, page)


main()
