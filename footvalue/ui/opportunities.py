"""Página «Oportunidades»: lo que encontró el escáner, o que no hay nada. Y el análisis de cada partido."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

import pandas as pd
import streamlit as st

from footvalue import analysis
from footvalue.ingest.clock import utc_now
from footvalue.models import derived
from footvalue.scan import runner
from footvalue.ui.extra import _es, _pct, _when
from footvalue.validation import derived as measured

MAIN_MARKETS = {"match_odds_1x2": "1X2", "total_goals": "Goles 2,5", "total_cards": "Tarjetas",
                "total_corners": "Córners"}
CLOSEST = 5


def market_name(market: str) -> str:
    return derived.MARKETS[market].label if market in derived.MARKETS else MAIN_MARKETS[market]


def bet_name(market: str, selection: str, line: float | None) -> str:
    """La apuesta en palabras, para cualquier mercado."""
    line = None if pd.isna(line) else line
    if market in derived.MARKETS:
        return derived.describe(market, selection, line)
    if line is None:
        return runner.NAMES[selection]
    unit = {"total_cards": " tarjetas", "total_corners": " córners"}.get(market, " goles")
    return f"{runner.NAMES[selection]} {_es(line, 1)}{unit}"


def _signed(x: float | None) -> str:
    return "" if x is None or pd.isna(x) else f"{'+' if x > 0 else ''}{_es(x * 100, 1)} %"


def reliability(row, doc: dict | None) -> str:
    """Qué se sabe de ese tipo de apuesta. Nunca dice que gane dinero: no está demostrado."""
    if row["market"] not in derived.MARKETS:
        return "Regla validada con otras casas: prometedora, sin demostrar" if row["p_sharp"] is not None \
            and row["market"] in ("match_odds_1x2", "total_goals") else "Orientativa"
    case, _ = measured.find_case(doc, row["market"], row["selection"], row["line"])
    if case is None or not case["apta"]:
        return "Orientativa: cálculo sin comprobar"
    return f"Cálculo comprobado en {_es(case['n'], 0)} partidos; ganancia sin demostrar"


def quotes_table(rows, *, with_match: bool = True, config=None) -> pd.DataFrame:
    out = []
    for r in rows:
        first = {"Partido": f"{r['home']} – {r['away']}", "Empieza": _when(r["kickoff_utc"], config)} \
            if with_match else {}
        out.append(first | {
            "Mercado": market_name(r["market"]), "Apuesta": bet_name(r["market"], r["selection"], r["line"]),
            "Winamax": _es(r["odds"]), "Cuota justa": _es(1 / r["p_final"]),
            "Prob. según Winamax": _pct(1 / r["odds"]), "Prob. justa": _pct(r["p_final"]),
            "Diferencia (puntos)": _signed(r["p_final"] - 1 / r["odds"]).replace(" %", ""),
            "EV": _signed(r["ev"]), "Tu modelo": _pct(r["p_model"]),
            "Resultado": r["discard_reason"] or "OPORTUNIDAD"})
    return pd.DataFrame(out)


def page(config, conn, referee_for: Callable[[dict], int | None]) -> None:
    st.header("Oportunidades")
    st.write("Compara cada cuota de Winamax con la de Pinnacle, y te enseña solo las que pagan más de lo que deberían "
             "y pasan todos los filtros.")
    now = utc_now()
    rows = runner.upcoming_evaluations(conn, now)
    runs = runner.last_runs(conn, 1)
    if runs:
        st.caption(f"Última pasada: {_when(runs[0]['started_at'], config)}. Las cuotas cambian: antes de apostar, "
                   "mira en Winamax que la cuota sigue siendo la misma o mayor.")
    if not rows:
        st.info("No hay cuotas de partidos por jugar. Pulsa «Escanear ahora» en la página «Escáner», o deja "
                "funcionando `make scan-loop`.")
        return
    doc = measured.load(config)
    good = [r for r in rows if r["discard_reason"] is None]
    matches = {(r["league"], r["match_date"], r["home_team_id"], r["away_team_id"]): r for r in rows}
    c = st.columns(3)
    c[0].metric("Oportunidades", len(good))
    c[1].metric("Partidos revisados", len(matches))
    c[2].metric("Cuotas revisadas", _es(len(rows), 0))
    if good:
        table = quotes_table(good, config=config)
        table["Resultado"] = [reliability(r, doc) for r in good]
        st.dataframe(table.rename(columns={"Resultado": "Fiabilidad"}), hide_index=True, width="stretch")
        st.caption("Se guardan en papel y se liquidan solas. En los mercados nuevos no se propone importe. "
                   "La ventaja no está demostrada: puede perder.")
    else:
        st.info("**No hay oportunidades interesantes ahora mismo.** Es lo normal: la mayoría de las cuotas "
                "llevan el margen de la casa y no pagan lo suficiente.")
        near = [r for r in rows if r["p_sharp"] is not None and r["ev"] <= config.scanner.max_plausible_ev]
        with st.expander(f"Las {CLOSEST} que más se acercan (no son recomendaciones)"):
            st.dataframe(quotes_table(near[:CLOSEST], config=config), hide_index=True, width="stretch")
    _match(config, conn, matches, rows, referee_for)
    _measured(doc)


def _match(config, conn, matches: dict, rows, referee_for) -> None:
    st.subheader("Analizar un partido")
    label = {k: f"{r['home']} – {r['away']} · {_when(r['kickoff_utc'], config)} · {r['league']}"
             for k, r in matches.items()}
    order = sorted(matches, key=lambda k: (matches[k]["kickoff_utc"], label[k]))
    key = st.selectbox("Partido", order, format_func=label.get)
    _, day, home, away = key
    mine = [r for r in rows if (r["match_date"], r["home_team_id"], r["away_team_id"]) == (day, home, away)]
    st.dataframe(quotes_table(mine, with_match=False), hide_index=True, width="stretch")
    st.caption("«Prob. justa» sale de Pinnacle sin su margen; en las que Pinnacle no publica, se deduce de sus "
               "cuotas principales. «Tu modelo» es la estimación de footvalue: en el "
               "histórico acierta menos que Pinnacle, así que se enseña pero no decide.")
    rep = analysis.match_report(conn, config, home, away, date.fromisoformat(day), referee_for(matches[key]))
    st.markdown(f"**Forma** (últimos {analysis.LAST} partidos de liga)")
    f = rep.form
    st.dataframe(pd.DataFrame({
        "Equipo": f["equipo"], "Partidos": f["tramo"].str.capitalize() + " (" + f["partidos"].astype(str) + ")",
        "G-E-P": [f"{r.ganados}-{r.empatados}-{r.perdidos}" for r in f.itertuples()],
        **{title: [_num(x) for x in f[col]] for title, col in (
            ("Goles a favor", "goles_favor"), ("Goles en contra", "goles_contra"),
            ("Córners del partido", "corners"), ("Tarjetas del partido", "tarjetas"))},
        **{title: ["" if pd.isna(x) else _pct(x) for x in f[col]] for title, col in (
            ("Más de 2,5", "mas_2_5"), ("Marcan los dos", "marcan_los_dos"))}}),
        hide_index=True, width="stretch")
    st.markdown("**Enfrentamientos anteriores**")
    h = rep.head_to_head
    if h.empty:
        st.write("Ninguno en los datos guardados.")
    else:
        st.dataframe(pd.DataFrame({
            "Fecha": [f"{date.fromisoformat(d):%d/%m/%Y}" for d in h["date"]], "Partido": h["home"] + " – " + h["away"],
            "Resultado": [f"{int(a)}-{int(b)}" for a, b in zip(h["hg"], h["ag"])],
            "Córners": [_num(x, 0) for x in h["corners"]], "Tarjetas": [_num(x, 0) for x in h["cards"]]}),
            hide_index=True, width="stretch")
    rest = "; ".join(f"{t}, {'sin datos' if d is None else f'{d} días'}" for t, d in rep.rest.items())
    st.write(f"**Desde el último partido de liga:** {rest}. No cuenta copas ni competición europea.")
    st.write("**Árbitro:** " + ("sin datos." if rep.referee is None else
             f"{rep.referee['nombre']}, {_num(rep.referee['tarjetas'])} tarjetas de media en "
             f"{rep.referee['partidos']} partidos."))
    if rep.missing:
        st.warning(f"La app no tiene datos de {', '.join(rep.missing)}. Míralo tú antes de apostar: una baja "
                   "importante puede explicar una cuota rara.")


def _num(x, digits: int = 1) -> str:
    return "" if x is None or pd.isna(x) else _es(x, digits)


def _measured(doc: dict | None) -> None:
    with st.expander("¿Aciertan los cálculos en los mercados nuevos?"):
        if doc is None:
            st.write("Aún no se ha medido: ejecuta `make validate-markets`. Hasta entonces no dan señales.")
            return
        st.write(f"Comprobado con {_es(doc['partidos'], 0)} partidos ({doc['temporadas'][0]} a "
                 f"{doc['temporadas'][1]}); el examen usa solo las temporadas desde {doc['examen_desde']}, que no "
                 "sirvieron para ajustar nada. En «error», cuanto más bajo, mejor.")
        rows = []
        for key, c in doc["casos"].items():
            market, selection, line = key.split("|")
            text = derived.describe(market, selection, float(line) if line else None)
            rows.append({"Mercado": market_name(market), "Apuesta": text, "Partidos del examen": _es(c["n"], 0),
                         "Error adivinando por la media": _num(c.get("error_frecuencia"), 3),
                         "Error de tu modelo": _num(c.get("error_propio"), 3),
                         "Error del cálculo usado": _num(c.get("error_cruzado"), 3),
                         "¿Se usa?": "Sí" if c["apta"] else f"No: {c['motivo']}"})
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        h = doc["handicap"]
        st.write("Que el cálculo acierte no significa que se gane dinero. Solo hay cuotas antiguas de hándicap: con las "
                 f"reglas de aquí habrían salido {h['bet365']['apuestas']} apuestas en Bet365 y "
                 f"{h['mejor_cuota']['apuestas']} con la mejor cuota del mercado. "
                 + ("Son muy pocas para sacar conclusiones." if h["mejor_cuota"]["evidencia"] in
                    ("insuficiente", "sin_datos") else f"Rentabilidad: {_signed(h['mejor_cuota']['yield'])}."))


def referee_lookup(config, conn, fixtures: Callable) -> Callable[[dict], int | None]:
    """Árbitro designado según la lista de próximos partidos. Si no se puede descargar, None."""
    from footvalue.ingest.http import FetchError
    from footvalue.ingest.parsers.base import ParseError
    from footvalue.ui import radar

    def find(row) -> int | None:
        try:
            upcoming = radar.upcoming(fixtures().fixtures, config, conn, utc_now())
        except (FetchError, ParseError):
            return None
        return next((m.referee_id for m in upcoming if (m.league, m.home_id, m.away_id) ==
                     (row["league"], row["home_team_id"], row["away_team_id"])), None)
    return find
