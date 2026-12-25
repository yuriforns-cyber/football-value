"""Páginas nuevas: directo, tenis, escáner, avisos y acceso. Solo formularios y presentación."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from footvalue import access, alerts
from footvalue.calibration.devig import devig
from footvalue.ingest.clock import iso, parse_iso, utc_now
from footvalue.ingest.http import FetchError
from footvalue.ingest.parsers.base import ParseError
from footvalue.models import inplay
from footvalue.scan import factory, runner
from footvalue.schemas.enums import MarketId
from footvalue.tennis import files as tennis_files
from footvalue.tennis import model as tennis
from footvalue.ui import radar


def _es(x: float, digits: int = 2) -> str:
    return f"{x:.{digits}f}".replace(".", ",")


def _pct(p: float) -> str:
    return f"{_es(p * 100, 1)} %"


def _when(value: str | None, config) -> str:
    return "" if not value else f"{parse_iso(value).astimezone(ZoneInfo(config.risk.timezone)):%d/%m %H:%M}"


def _odd(col, label: str, key: str, value: float = 0.0) -> float:
    return col.number_input(label, min_value=0.0, step=0.01, format="%.2f", key=key, value=value)


# ------------------------------------------------------------------ acceso
@st.cache_resource
def _attempts() -> access.Attempts:
    return access.Attempts()


def gate(config) -> bool:
    """True si se puede pasar. Sin usuario creado, la app funciona como siempre."""
    if not access.is_enabled(config):
        return True
    now = utc_now()
    seen = st.session_state.get("auth_seen")
    if seen and now - seen < timedelta(minutes=config.access.session_minutes):
        st.session_state["auth_seen"] = now
        return True
    st.title("footvalue")
    if seen:
        # Al caducar se olvida también lo calculado en esa sesión.
        for key in list(st.session_state):
            del st.session_state[key]
        st.info("La sesión ha caducado. Vuelve a entrar.")
    with st.form("login"):
        user = st.text_input("Usuario")
        password = st.text_input("Contraseña", type="password")
        sent = st.form_submit_button("Entrar", type="primary")
    if sent:
        if _check(config, user, password):
            st.session_state["auth_seen"] = now
            st.rerun()
    st.caption("¿La has olvidado? Borra el fichero `data/access.json` de la carpeta del programa y crea "
               "otra. No se pierde ningún dato.")
    return False


def _check(config, user: str, password: str) -> bool:
    now, tries = utc_now(), _attempts()
    if left := tries.seconds_left(now):
        st.error(f"Demasiados intentos. Espera {left // 60 + 1} min.")
        return False
    try:
        ok = access.verify(config, user, password)
    except ValueError as exc:
        st.error(f"No se puede comprobar: {exc}.")
        return False
    tries.record(ok, now, config)
    if not ok:
        st.error("Usuario o contraseña incorrectos.")
    return ok


def page_access(config) -> None:
    st.header("Acceso")
    enabled = access.is_enabled(config)
    if enabled:
        st.success("La app pide usuario y contraseña al abrirse.")
        if st.button("Cerrar sesión"):
            st.session_state.clear()
            st.rerun()
    else:
        st.info("Ahora la app se abre sin contraseña. Si creas un usuario, la pedirá siempre.")
    st.caption("Protege la pantalla de la app, no los ficheros del ordenador: quien use tu sesión de "
               "Windows puede abrir la carpeta. La contraseña no se guarda, solo una huella.")
    with st.form("user", clear_on_submit=True):
        st.subheader("Cambiar usuario o contraseña" if enabled else "Crear usuario")
        old_user = st.text_input("Usuario actual") if enabled else ""
        old = st.text_input("Contraseña actual", type="password") if enabled else ""
        user = st.text_input("Usuario nuevo" if enabled else "Usuario")
        new = st.text_input(f"Contraseña nueva (mínimo {access.MIN_LENGTH} caracteres)", type="password")
        again = st.text_input("Repite la contraseña nueva", type="password")
        save = st.form_submit_button("Guardar", type="primary")
        remove = st.form_submit_button("Quitar la contraseña") if enabled else False
    if not (save or remove) or (enabled and not _check(config, old_user, old)):
        return
    if remove:
        access.remove_user(config)
        st.rerun()
    if new != again:
        st.error("Las dos contraseñas nuevas no coinciden.")
        return
    try:
        access.create_user(config, user, new)
    except ValueError as exc:
        st.error(f"No se ha guardado: {exc}.")
        return
    st.session_state["auth_seen"] = utc_now()
    st.success("Guardado. La próxima vez que abras la app te pedirá el usuario.")


# ------------------------------------------------------------------ avisos
def page_alerts(config, conn) -> None:
    st.header("Avisos")
    now = utc_now()
    df = alerts.frame(conn)
    if config.alerts.telegram.enabled:
        st.caption("También se envían a tu Telegram.")
    if df.empty:
        st.info("Todavía no hay avisos. Los crea el escáner cuando encuentra una señal o cuando falla.")
        return
    if alerts.unseen(conn, now) and st.button("Marcar todos como vistos"):
        alerts.mark_all_seen(conn, now)
        st.rerun()
    old = df["expires_at"].notna() & (df["expires_at"] <= iso(now))
    for row in df[~old].itertuples():
        box = st.error if row.kind == "problem" else st.success
        text = row.body.replace("$", "\\$")
        box(f"{'' if row.seen_at else '🔵 '}**{row.title}** · {_when(row.created_at, config)}  \n{text}")
        if row.send_error:
            st.caption(f"No se ha podido enviar a Telegram ({row.send_error}).")
    if old.any():
        with st.expander(f"Partidos ya empezados ({int(old.sum())})"):
            st.dataframe(pd.DataFrame({"Cuándo": [_when(x, config) for x in df[old]["created_at"]],
                                       "Partido": df[old]["title"], "Aviso": df[old]["body"]}),
                         hide_index=True, width="stretch")


# ------------------------------------------------------------------ escáner
STATUS = {"ok": "Bien", "partial": "Incompleta", "error": "Fallida", "running": "En marcha"}


def page_scanner(config, conn, run_id, models_for: Callable) -> None:
    from footvalue.ui.opportunities import bet_name, market_name

    st.header("Escáner")
    st.write("Lee las cuotas de Winamax, las compara con las de Pinnacle en el mismo momento y guarda las "
             "señales **en papel**. Nunca apuesta.")
    why = factory.missing(config)
    if why:
        st.warning(f"Todavía no puede funcionar: {why}.")
        with st.expander("Cómo activarlo", expanded=True):
            st.markdown(
                "1. Crea tú una cuenta gratuita en `oddspapi.io` y copia tu clave.\n"
                f"2. Abre el fichero `.env` de la carpeta del programa y añade la línea "
                f"`{config.sources.oddspapi.api_key_env}=` seguida de la clave.\n"
                "3. Ejecuta `make scan-setup`: comprueba que tu plan incluye Winamax España.\n"
                "4. En `config.yaml`, apartado `scanner`, pon `enabled: true`.\n"
                "5. Ejecuta `make scan-loop` y deja esa ventana abierta.")
            st.caption("La clave no se enseña en la app ni se guarda en los registros.")
    else:
        left = factory.make_provider(conn, config).budget.left()
        st.caption(f"Quedan {left} de {config.sources.oddspapi.monthly_request_limit} peticiones este mes. "
                   f"Ligas, por orden de preferencia: {', '.join(config.scanner.leagues)}. Cada pasada lee las "
                   f"{config.scanner.max_groups_per_scan * config.sources.oddspapi.tournaments_per_request} "
                   "primeras que tengan partidos cerca.")
        if st.button("Escanear ahora", type="primary", disabled=left < runner.REQUESTS_PER_GROUP):
            with st.spinner("Leyendo cuotas…"):
                try:
                    rep = runner.run_scan(conn, config, provider=factory.make_provider(conn, config),
                                          fixtures_client=factory.fixtures_client(config),
                                          models_for=models_for, run_id=run_id)
                except runner.ScanBusy as exc:
                    st.info(f"No se escanea: {exc}.")
                else:
                    {"ok": st.success, "partial": st.warning, "error": st.error}[rep.status](rep.message())
    runs = runner.last_runs(conn)
    if not runs:
        st.info("Aún no se ha hecho ninguna pasada.")
        return
    st.subheader("Últimas pasadas")
    st.dataframe(pd.DataFrame([{
        "Cuándo": _when(r["started_at"], config), "Estado": STATUS[r["status"]],
        "Partidos": f"{r['matches_priced']} de {r['matches_expected']}", "Cuotas valoradas": r["evaluations"],
        "Señales": r["signals"], "Peticiones": r["requests"], "Detalle": r["message"] or ""} for r in runs]),
        hide_index=True, width="stretch")
    rows = runner.evaluations(conn, next((r["scan_id"] for r in runs if r["evaluations"]), -1))
    if rows:
        st.subheader("Cuotas de la última pasada con datos")
        st.dataframe(pd.DataFrame([{
            "Partido": f"{r['home']} – {r['away']}", "Mercado": market_name(r["market"]),
            "Selección": bet_name(r["market"], r["selection"], r["line"]),
            "Winamax": _es(r["odds"]), "Cuota justa": _es(1 / r["p_final"]),
            "Ventaja": f"{r['ev_shrunk']:+.1%}", "Resultado": r["discard_reason"] or "SEÑAL"} for r in rows]),
            hide_index=True, width="stretch")


# ------------------------------------------------------------------ directo
def page_live(config, conn, fixtures: Callable) -> None:
    st.header("En directo")
    st.write("Escribe las cuotas de **antes del partido**, el minuto y el marcador, y verás la "
             "probabilidad de cada resultado final. Es información: **no da señales** de apuesta.")
    loaded = inplay.load_params(config)
    if loaded is None:
        st.warning("Falta ajustarlo con tus datos: ejecuta `make inplay-backtest` (menos de un minuto).")
        return
    params, metrics = loaded
    odds = _pre_match_odds(config, conn, fixtures)
    c1, c2, c3 = st.columns(3)
    minute = c1.number_input("Minuto (descanso = 45)", min_value=0, max_value=89, value=45, step=1)
    hg = c2.number_input("Goles del local", min_value=0, max_value=15, value=0, step=1)
    ag = c3.number_input("Goles del visitante", min_value=0, max_value=15, value=0, step=1)
    red = st.checkbox("Ha habido alguna expulsión")
    if red:
        st.warning("Con expulsiones no se calcula: tus datos no dicen en qué minuto llegan las rojas, "
                   "así que no se puede medir cuánto cambian el partido.")
        return
    if min(odds.values()) <= 1:
        st.caption("Faltan cuotas previas: necesito las cinco.")
        return
    p1 = devig([odds[s] for s in inplay.SELS], "multiplicative")
    po = devig([odds["over"], odds["under"]], config.market(MarketId.TOTAL_GOALS).devig_method.value)
    lh, la = inplay.implied_rates(p1[0], p1[2], po[0])
    out = inplay.price(float(lh[0]), float(la[0]), int(minute), int(hg), int(ag), params, [1.5, 2.5, 3.5])
    rows = [("Gana el local", out.p["home"]), ("Empate", out.p["draw"]), ("Gana el visitante", out.p["away"])]
    for line, p in out.over.items():
        rows += [(f"Más de {_es(line, 1)} goles", p), (f"Menos de {_es(line, 1)} goles", 1 - p)]
    st.dataframe(pd.DataFrame([{"Resultado final": n, "Probabilidad": _pct(p),
                                "Cuota justa": _es(1 / p) if 0.001 < p < 1 else "—"} for n, p in rows]),
                 hide_index=True, width="stretch")
    st.caption(f"Goles que se esperan todavía: {_es(out.remaining[0])} del local y {_es(out.remaining[1])} "
               "del visitante. La cuota justa no es una recomendación: la casa ve el partido y tú solo "
               "metes el marcador, así que si paga más suele ser porque sabe algo que aquí falta.")
    m = metrics["1x2"]
    st.info(f"Comprobado solo **al descanso**, en {metrics['partidos']:,} partidos: error {_es(m['modelo'], 3)} "
            f"frente a {_es(m['frecuencia'], 3)} de mirar qué pasó otras veces con ese marcador (menos es "
            "mejor). En los demás minutos no hay datos para comprobarlo. No mide rentabilidad."
            .replace(f"{metrics['partidos']:,}", f"{metrics['partidos']:,}".replace(",", ".")))


def _pre_match_odds(config, conn, fixtures: Callable) -> dict[str, float]:
    """Cuotas previas: de la lista del Radar (editables) o a mano."""
    choices = {"A mano": {}}
    try:
        tz = ZoneInfo(config.risk.timezone)
        for m in radar.upcoming(fixtures().fixtures, config, conn, utc_now() - timedelta(hours=3)):
            if m.kickoff is None or m.kickoff > utc_now() + timedelta(hours=24):
                continue
            label = f"{m.kickoff.astimezone(tz):%d/%m %H:%M} · {m.fixture.home} – {m.fixture.away}"
            choices[label] = {str(sel): odd for (_, sel), odd in m.fixture.odds.items()}
    except (FetchError, ParseError):
        st.caption("No se ha podido descargar la lista de partidos: escribe las cuotas a mano.")
    chosen = st.selectbox("Partido", list(choices))
    pre, cols, out = choices[chosen], st.columns(5), {}
    names = {"home": "Local", "draw": "Empate", "away": "Visitante", "over": "Más de 2,5", "under": "Menos de 2,5"}
    for col, (sel, name) in zip(cols, names.items()):
        out[sel] = _odd(col, f"{name} (antes)", f"live-{chosen}-{sel}", float(pre.get(sel, 0.0)))
    return out


# ------------------------------------------------------------------ tenis
def page_tennis(config) -> None:
    st.header("Tenis")
    if not config.tennis.enabled:
        st.info("El tenis está apagado en config.yaml.")
        return
    state = tennis.load_state(config)
    if state is None:
        st.warning("Todavía no hay datos de tenis.")
        years = config.tennis.warmup_years + 2
        st.markdown(
            "La web de los datos no deja que un programa los descargue, así que hay que hacerlo a mano:\n\n"
            "1. Entra con tu navegador en `tennis-data.co.uk` y descarga los ficheros anuales de la ATP, la "
            f"WTA o las dos. Hacen falta al menos {years} años seguidos; mejor 8 o más.\n"
            f"2. Guárdalos en la carpeta `{tennis_files.folder(config).as_posix()}`. Si dos ficheros se llaman igual, "
            "ponlos en subcarpetas (`atp` y `wta`).\n"
            "3. Ejecuta `make tennis`. Lee los ficheros, ajusta el modelo y dice si acierta más que el mercado.")
        return
    tours = state["tours"]
    c1, c2, c3 = st.columns(3)
    tour_name = c1.selectbox("Circuito", list(tours))
    tour = tours[tour_name]
    surface = c2.selectbox("Superficie", list(tennis_files.SURFACES), format_func=tennis_files.SURFACES.get)
    best_of = c3.selectbox("Sets", [3, 5] if tour_name == "ATP" else [3], format_func="Al mejor de {}".format)
    players = sorted(p for p, v in tour["players"].items() if v["n"] >= config.tennis.min_player_matches)
    c1, c2 = st.columns(2)
    a = c1.selectbox("Jugador 1", players, index=None, placeholder="Escribe el apellido")
    b = c2.selectbox("Jugador 2", players, index=None, placeholder="Escribe el apellido")
    st.caption(f"Datos hasta el {tour['until']}. Solo salen jugadores con al menos "
               f"{config.tennis.min_player_matches} partidos.")
    if a and b and a != b:
        _tennis_price(config, tour, a, b, surface, best_of)
    elif a and a == b:
        st.error("Elige dos jugadores distintos.")
    _tennis_metrics(tour)


def _tennis_price(config, tour, a, b, surface, best_of) -> None:
    p = tennis.model_p(tour, a, b, surface, best_of)
    st.write(f"Opinión del modelo: **{a} {_pct(p)}** · {b} {_pct(1 - p)}")
    st.caption("Cuota de referencia: la media del mercado o Pinnacle, nunca la de Winamax.")
    cols = st.columns(4)
    ref = [_odd(cols[0], f"{a} · referencia", "ten-ra"), _odd(cols[1], f"{b} · referencia", "ten-rb")]
    house = [_odd(cols[2], f"{a} · Winamax", "ten-ha"), _odd(cols[3], f"{b} · Winamax", "ten-hb")]
    if min(ref) <= 1:
        st.info("Sin las dos cuotas de referencia no se calcula valor: la opinión del modelo sola no basta.")
        return
    final = tennis.final_p(tour, p, float(tennis.market_p(*ref)))
    threshold = config.tennis.ev_threshold
    st.dataframe(pd.DataFrame([{
        "Jugador": name, "Probabilidad": _pct(q), "Cuota justa": _es(1 / q),
        "Cuota mínima con valor": _es((1 + threshold) / q),
        "Winamax": _es(h) if h > 1 else "", "Ventaja teórica": f"{q * h - 1:+.1%}" if h > 1 else ""}
        for name, q, h in ((a, final, house[0]), (b, 1 - final, house[1]))]), hide_index=True, width="stretch")
    st.caption("La ventaja es teórica: en tenis no hay cuotas antiguas de Winamax con las que comprobarla. "
               "Mira antes qué hace Winamax si un jugador se retira. Estas cuentas no se guardan en papel.")


def _tennis_metrics(tour) -> None:
    m = tour["metrics"]
    if m is None:
        st.warning("No hay bastantes años con cuotas para comprobar si el modelo acierta.")
        return
    verdict = ("La mezcla del modelo y el mercado acertó más que el mercado solo, así que se usa."
               if tour["use_blend"] else
               "El modelo **no** mejora al mercado, así que la probabilidad final es la del mercado.")
    st.info(f"{verdict} Comprobado en {m['n']} partidos de {m['years'][0]} a {m['years'][1]}, usando siempre solo "
            f"años anteriores. Error: modelo {_es(m['model'], 3)}, mercado {_es(m['market'], 3)}, mezcla "
            f"{_es(m['blend'], 3)} (menos es mejor). No mide rentabilidad.")
