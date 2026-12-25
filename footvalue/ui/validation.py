"""Página «Validación»: ¿funciona el detector? Histórico simulado y señales reales, por separado."""

from __future__ import annotations

import altair as alt
import pandas as pd
import streamlit as st

from footvalue.ingest.clock import parse_iso, utc_now
from footvalue.models import derived
from footvalue.validation import history, live, report
from footvalue.validation.report import LEVEL_LABEL, METHOD_LABEL, house_label

MARKETS = {"match_odds_1x2": "1X2", "total_goals": "Goles 2,5", "total_cards": "Tarjetas",
           "total_corners": "Córners"} | {m: s.label for m, s in derived.MARKETS.items()}
SPORTS = {"football": "Fútbol", "tennis": "Tenis"}
ICON = {"rentable": "🟢", "prometedor": "🔵", "sin_demostrar": "🟡", "insuficiente": "⚪",
        "sin_datos": "⚪", "pierde": "🔴"}
# Colores fijos por método, comprobados para daltonismo en claro y en oscuro.
PALETTE = {"light": ("#257de0", "#f47230", "#00b894"), "dark": ("#338ced", "#e76624", "#00a888")}
INK = {"light": ("#666666", "#d9d9d9"), "dark": ("#9c9c9c", "#444444")}
METHOD_ORDER = ("pinnacle", "propio", "mercado")
LEVEL_HELP = """
- 🟢 **Rentable**: al menos {big} apuestas y todo el margen por encima de cero.
- 🔵 **Prometedor**: consigue mejor cuota que la de cierre de forma clara, pero la ganancia aún puede ser suerte.
- 🟡 **Sin demostrar**: hay muestra, pero nada claro.
- ⚪ **Insuficiente**: menos de {small} apuestas liquidadas. **Sin datos**: ninguna.
- 🔴 **Pierde**: todo el margen por debajo de cero.

Con {big} apuestas el margen todavía es de unos ±9 puntos en goles y ±13 en 1X2: por eso no basta
con llegar a {big}. Cuando se comparan muchos grupos a la vez se exige más, porque alguno siempre
sale bien por azar.
"""


def _es(x, digits: int = 1) -> str:
    return "" if x is None or pd.isna(x) else f"{x:,.{digits}f}".translate(str.maketrans(",.", ".,"))


def _pct(x, signed: bool = True) -> str:
    return "" if x is None or pd.isna(x) else f"{'+' if signed and x > 0 else ''}{_es(x * 100)} %"


def _range(lo, hi) -> str:
    return "muy pocas" if pd.isna(lo) else f"{_pct(lo)} a {_pct(hi)}"


def _level(level: str) -> str:
    return f"{ICON[level]} {LEVEL_LABEL[level]}"


def _theme() -> str:
    return "dark" if getattr(st.context.theme, "type", None) == "dark" else "light"


def table(rows: list[dict], first: str, column: str, labels, edge: float = 0.03) -> pd.DataFrame:
    return pd.DataFrame([{
        first: labels(r[column]), "apuestas": r["apuestas"], "evidencia": _level(r["evidencia"]),
        "rentabilidad": _pct(r["yield"]), "margen": _range(r["yield_lo"], r["yield_hi"]),
        "ganancia (u)": _es(r["beneficio_u"]), "EV previsto": _pct(r["ev_previsto"]),
        "EV al cierre (CLV)": _pct(r["clv"]), "aciertos": _pct(r["aciertos"], False),
        "aciertos previstos": _pct(r["aciertos_previstos"], False),
        "caída máxima (u)": _es(r["drawdown_u"]),
        f"apuestas para confirmar un {edge:.0%}": _es(r["apuestas_necesarias"], 0)} for r in rows])


def _show(rows, first, column, labels=lambda x: x) -> None:
    st.dataframe(table(rows, first, column, labels), hide_index=True, width="stretch")


def _cards(total: dict) -> None:
    st.markdown(f"#### Evidencia: {_level(total['evidencia'])}")
    c = st.columns(4)
    c[0].metric("Apuestas", _es(total["apuestas"], 0))
    c[1].metric("Rentabilidad", _pct(total["yield"]) or "—")
    c[1].caption(f"Margen: {_range(total['yield_lo'], total['yield_hi'])}")
    c[2].metric("EV previsto", _pct(total["ev_previsto"]) or "—")
    c[3].metric("EV al cierre (CLV)", _pct(total["clv"]) or "—")
    c[3].caption(f"Margen: {_range(total['clv_lo'], total['clv_hi'])}")


# ------------------------------------------------------------------ gráficas
def _base(chart: alt.Chart, height: int = 300) -> alt.Chart:
    ink, grid = INK[_theme()]
    return (chart.properties(height=height).configure_view(strokeWidth=0)
            .configure_axis(labelColor=ink, titleColor=ink, gridColor=grid, gridOpacity=0.6,
                            domain=False, ticks=False)
            .configure_legend(labelColor=ink, titleColor=ink, orient="top"))


def bankroll_chart(curves: dict[str, list], start: float) -> alt.Chart:
    """Una línea por serie, con guía vertical y valores al pasar el ratón."""
    df = pd.DataFrame([{"fecha": d, "bankroll": v, "serie": name}
                       for name, points in curves.items() for d, v in points])
    df["fecha"] = pd.to_datetime(df["fecha"])
    names = list(curves)
    colors = dict(zip((METHOD_LABEL[m] for m in METHOD_ORDER), PALETTE[_theme()]))
    scale = alt.Scale(domain=names, range=[colors.get(n, PALETTE[_theme()][0]) for n in names])
    near = alt.selection_point(nearest=True, on="pointerover", fields=["fecha"], empty=False)
    x = alt.X("fecha:T", title=None, axis=alt.Axis(format="%m/%Y", labelOverlap=True))
    y = alt.Y("bankroll:Q", title="Bankroll simulado (€)",
              axis=alt.Axis(labelExpr="replace(format(datum.value, ',.0f'), ',', '.')"))
    color = alt.Color("serie:N", scale=scale, title=None, sort=names,
                      legend=alt.Legend() if len(names) > 1 else None)
    lines = alt.Chart(df).mark_line(strokeWidth=2, interpolate="step-after").encode(x, y, color)
    hit = alt.Chart(df).mark_point(size=80, filled=True).encode(
        x, y, color, opacity=alt.condition(near, alt.value(1), alt.value(0)),
        tooltip=[alt.Tooltip("fecha:T", format="%d/%m/%Y"), "serie:N",
                 alt.Tooltip("bankroll:Q", title="bankroll €", format=",.0f")]).add_params(near)
    guide = alt.Chart(df).mark_rule(color=INK[_theme()][0], strokeWidth=1).encode(
        x="fecha:T").transform_filter(near)
    zero = alt.Chart(pd.DataFrame({"y": [start]})).mark_rule(
        color=INK[_theme()][0], strokeDash=[4, 4]).encode(y="y:Q")
    return _base(zero + lines + guide + hit)


def interval_chart(rows: list[dict], names: list[str]) -> alt.Chart:
    """Rentabilidad y su margen por grupo. Si la barra cruza el cero, puede ser suerte."""
    df = pd.DataFrame([{"grupo": n, "yield": r["yield"], "lo": r["yield_lo"], "hi": r["yield_hi"],
                        "previsto": r["ev_previsto"], "apuestas": r["apuestas"]}
                       for n, r in zip(names, rows)]).dropna(subset=["lo"])
    y = alt.Y("grupo:N", title=None, sort=names, axis=alt.Axis(labelLimit=220))
    tip = ["grupo:N", "apuestas:Q", alt.Tooltip("yield:Q", title="rentabilidad", format="+.1%"),
           alt.Tooltip("lo:Q", title="desde", format="+.1%"), alt.Tooltip("hi:Q", title="hasta", format="+.1%"),
           alt.Tooltip("previsto:Q", title="EV previsto", format="+.1%")]
    color = PALETTE[_theme()][0]
    base = alt.Chart(df)
    bar = base.mark_rule(strokeWidth=2, color=color).encode(
        alt.X("lo:Q", title="Rentabilidad y margen del 95 %", axis=alt.Axis(format="+.0%")),
        y, x2="hi:Q", tooltip=tip)
    dot = base.mark_point(size=90, filled=True, opacity=1, color=color).encode(x="yield:Q", y=y, tooltip=tip)
    tick = base.mark_tick(thickness=2, size=16, color=PALETTE[_theme()][1]).encode(
        x="previsto:Q", y=y, tooltip=tip)
    zero = alt.Chart(pd.DataFrame({"x": [0]})).mark_rule(color=INK[_theme()][0]).encode(x="x:Q")
    return _base(zero + bar + dot + tick, 60 + 34 * len(df))


# ------------------------------------------------------------------ histórico
def _verdict(doc: dict, config) -> None:
    real = [r for r in doc["resumen"] if r["house"] in config.validation.houses]
    names = {lv: [f"{METHOD_LABEL[r['method']]} en {house_label(r['house'], config)} ({MARKETS[r['market']]})"
                  for r in real if r["evidencia"] == lv] for lv in ("rentable", "prometedor")}
    if names["rentable"]:
        st.success("En la simulación histórica ha sido rentable: " + "; ".join(names["rentable"])
                   + ". Falta confirmarlo con señales reales.")
    else:
        extra = f" Prometedor: {'; '.join(names['prometedor'])}." if names["prometedor"] else ""
        st.warning("**Hoy no está demostrado que ninguna combinación gane dinero en una casa concreta.**"
                   + extra)


def _alerts(doc: dict) -> None:
    st.subheader("Alertas")
    n = 0
    for market, rows in doc["calibracion"].items():
        for r in rows:
            if r["metodo"] in METHOD_LABEL and r["problema"]:
                n += 1
                st.warning(f"**{METHOD_LABEL[r['metodo']]} · {MARKETS[market]}**: mal calibrado, "
                           f"{r['problema']}.")
    for r in doc["por_metodo"]:
        if r["evidencia"] == "pierde" and r["house"] == history.BEST:
            n += 1
            st.error(f"**{METHOD_LABEL[r['method']]}**: pierde incluso con la mejor cuota del mercado "
                     f"({_pct(r['yield'])} en {_es(r['apuestas'], 0)} apuestas). No apuestes solo con él.")
    if not n:
        st.success("Ninguna alerta de calibración.")


def _ranking(doc: dict) -> None:
    st.subheader("Ranking de fiabilidad")
    st.caption("Ordenados por acierto de sus probabilidades en los mismos partidos: cuanto menor el "
               "error (log loss y Brier), mejor. No dice si ganan dinero. El cierre de Pinnacle es "
               "el listón: solo se conoce cuando el partido empieza.")
    for market, rows in doc["calibracion"].items():
        st.markdown(f"**{MARKETS[market]}** · {_es(rows[0]['partidos'], 0)} partidos" if rows else "")
        reference = rows[0]["referencia"] if rows else ""
        shown = METHOD_LABEL.get(reference, reference)
        st.dataframe(pd.DataFrame([{
            "puesto": i, "método": METHOD_LABEL.get(r["metodo"], r["metodo"][0].upper() + r["metodo"][1:]),
            "log loss": _es(r["log_loss"], 4), "Brier": _es(r["brier"], 4),
            f"frente a {shown}": "—" if r["vs_referencia"] is None else
            ("igual" if r["vs_referencia"][1] <= 0 <= r["vs_referencia"][2]
             else "mejor" if r["vs_referencia"][0] < 0 else "peor"),
            "error de calibración": _pct(r["ece"], False),
            "pendiente (ideal 1)": f"{_es(r['pendiente'], 2)} ({_es(r['pendiente_lo'], 2)} a "
                                   f"{_es(r['pendiente_hi'], 2)})",
            "calibración": f"⚠️ {r['problema']}" if r["problema"] else "correcta"}
            for i, r in enumerate(rows, 1)]), hide_index=True, width="stretch")
    st.caption("Tarjetas y córners: no hay cuotas históricas, así que se puede medir si aciertan, "
               "pero **no** si serían rentables.")


def _history(doc: dict | None, config) -> None:
    if doc is None:
        st.info("Aún no se ha calculado. Ejecuta `make backtest` y después `make validate`.")
        return
    seasons = doc["periodos"]["prueba"]
    st.caption(f"Simulación con cuotas previas reales de {seasons[0]} a {seasons[-1]}, 1 unidad por "
               f"apuesta. Calculada el {parse_iso(doc['created_at']):%d/%m/%Y}. Los modelos y sus "
               "ajustes de cada temporada solo usan partidos anteriores. **No incluye Winamax**: no "
               "existen sus cuotas históricas.")
    try:
        if history.latest_backtest_id(config) != doc["backtest"]["run_id"]:
            st.warning("Hay un backtest más reciente: ejecuta `make validate` para actualizar.")
    except history.NoBacktest:
        pass
    _verdict(doc, config)
    with st.expander("Qué significa cada nivel de evidencia"):
        st.markdown(LEVEL_HELP.format(big=config.evaluation.min_bets_per_market,
                                      small=config.validation.min_signals))
    c1, c2 = st.columns(2)
    method = c1.selectbox("Método", METHOD_ORDER, format_func=METHOD_LABEL.get, key="val_method")
    options = [h for h in (*config.validation.houses, history.BEST, history.AVERAGE)
               if any(r["house"] == h for r in doc["por_metodo"])]
    house = c2.selectbox("Cuota", options, format_func=lambda h: house_label(h, config), key="val_house")

    def pick(key):
        return [r for r in doc[key] if r["method"] == method and r["house"] == house]

    if house == history.BEST:
        st.info("«Mejor cuota del mercado» es la más alta entre muchas casas. Sirve de techo: con una "
                "sola casa no la consigues siempre.")
    total = pick("por_metodo")
    if not total:
        st.info("Este método no habría dado ninguna señal con esa cuota.")
    else:
        _cards(total[0])
        priced = max(r["partidos_con_cuota"] for r in pick("resumen"))
        st.caption(f"Una señal cada {_es(priced / total[0]['apuestas'], 0)} partidos con cuota. "
                   f"Caída máxima: {_es(total[0]['drawdown_u'])} unidades.")
        st.markdown("**Por mercado**")
        _show(pick("resumen"), "mercado", "market", MARKETS.get)
        st.markdown("**Por competición**")
        _show(sorted(pick("por_liga"), key=lambda r: -r["apuestas"]), "liga", "league",
              lambda code: config.league(code).name)
        st.markdown("**Por temporada**")
        _show(pick("por_temporada"), "temporada", "season")
    st.caption("Por deporte: todo es fútbol. Tenis: ⚪ sin datos (aún no hay ficheros de tenis cargados).")

    st.subheader("Evolución del bankroll simulado")
    curves = {METHOD_LABEL[m]: next((b["curva"] for b in doc["bankroll"]
                                     if b["method"] == m and b["house"] == house), None)
              for m in METHOD_ORDER}
    curves = {k: v for k, v in curves.items() if v}
    st.caption(f"{house_label(house, config)}. Empieza con {_es(config.bankroll.initial, 0)} € y usa tus "
               "reglas de stake. Una curva que sube con pocas apuestas puede ser suerte. La línea del escáner "
               "acaba cuando la fuente deja de traer cuotas de Pinnacle.")
    if curves:
        st.altair_chart(bankroll_chart(curves, config.bankroll.initial), width="stretch")
        ends = [b for m in METHOD_ORDER for b in doc["bankroll"] if b["method"] == m and b["house"] == house]
        st.dataframe(pd.DataFrame([{"método": METHOD_LABEL[b["method"]], "final (€)": _es(b["final"], 0),
                                    "ROI": _pct(b["roi"]), "total apostado (€)": _es(b["apostado"], 0),
                                    "caída máxima": _pct(b["drawdown_pct"], False)} for b in ends]),
                     hide_index=True, width="stretch")

    st.subheader("Previsto frente a obtenido, por casa")
    st.caption("Punto y línea azules: rentabilidad obtenida y su margen. Marca naranja: EV previsto. "
               "Si la línea cruza el cero, el resultado puede ser suerte. No salen las casas con menos "
               "de 30 apuestas.")
    rows = [r for h in options for r in doc["por_metodo"] if r["method"] == method and r["house"] == h
            and not pd.isna(r["yield_lo"])]
    if rows:
        st.altair_chart(interval_chart(rows, [house_label(r["house"], config) for r in rows]),
                        width="stretch")
    _alerts(doc)
    _ranking(doc)
    with st.expander("Límites de esta prueba"):
        st.markdown(
            "- Las cuotas previas se recogen días antes del partido y sin hora exacta. Las de cada casa "
            "y las de Pinnacle pueden no ser del mismo momento: parte del valor aparente puede venir "
            "de una cuota ya caducada.\n"
            "- Se supone que la apuesta se acepta siempre, sin límites ni cambios de cuota.\n"
            "- El peso del modelo salió del backtest: es 0 en 1X2 y goles, así que el escáner y la "
            "ficha se basan en el mercado, no en tu modelo.\n"
            "- Rentabilidad simulada no es rentabilidad demostrada: eso lo dicen las señales reales.")


# ------------------------------------------------------------------ señales reales
def _live(conn, config) -> None:
    doc = live.build(conn, config, utc_now().date())
    if not doc["senales"]:
        st.info("⚪ **Sin datos.** Aún no se ha detectado ninguna señal real. Se guardan solas, sin "
                "apostar, desde el escáner y al calcular una ficha con el Dry-run apagado.")
        return
    st.caption(f"Señales detectadas antes del partido desde el {doc['desde']}, a 1 unidad y con la cuota "
               "guardada en ese momento. No se mezclan con la simulación histórica.")
    st.dataframe(pd.DataFrame([doc["estados"]]), hide_index=True)
    if doc["estados"].get("sin resultado"):
        st.warning(f"{doc['estados']['sin resultado']} señal(es) deberían tener ya resultado. Si el partido "
                   "se aplazó o canceló, márcalo en «Señales en papel».")
    _cards(doc["total"])
    if not doc["total"]["apuestas"]:
        st.info("Aún no hay ninguna liquidada.")
        return
    needed = doc["total"]["apuestas_necesarias"]
    if needed:
        st.caption(f"Para confirmar una ventaja del 3 % harían falta unas {_es(needed, 0)} apuestas. El CLV "
                   "avisa mucho antes.")
    st.markdown("**Por deporte**")
    _show(doc["por_deporte"], "deporte", "sport", lambda s: SPORTS.get(s, s))
    st.markdown("**Por mercado**")
    _show(doc["por_mercado"], "mercado", "market", MARKETS.get)
    st.markdown("**Por competición**")
    _show(doc["por_liga"], "liga", "league", lambda code: config.league(code).name)
    st.markdown("**Por versión del modelo**")
    _show(doc["por_modelo"], "versión", "model_version")
    if doc["calibracion"] and doc["calibracion"]["problema"]:
        st.warning(f"Mal calibrado en real: {doc['calibracion']['problema']}.")
    if doc["bankroll"] and doc["bankroll"]["curva"]:
        st.markdown("**Bankroll simulado con tus reglas de stake**")
        st.altair_chart(bankroll_chart({"Señales reales": doc["bankroll"]["curva"]},
                                       config.bankroll.initial), width="stretch")


def page(config, conn) -> None:
    st.header("Validación")
    past, real = st.tabs(["Histórico (simulado)", "Señales reales"])
    with past:
        _history(report.load(config), config)
    with real:
        _live(conn, config)
