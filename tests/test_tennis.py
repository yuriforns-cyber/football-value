"""Tenis con ficheros SIMULADOS (no hay ninguno real: la web rechaza las descargas automáticas)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from footvalue.schemas.config import AppConfig
from footvalue.tennis import files, model


@pytest.fixture
def cfg(raw_config, tmp_path) -> AppConfig:
    raw_config["paths"]["manual_dir"] = str(tmp_path / "manual")
    raw_config["paths"]["models_dir"] = str(tmp_path / "models")
    (tmp_path / "manual" / "tennis").mkdir(parents=True)
    return AppConfig.model_validate(raw_config)


def _season(year: int, n: int = 700, tour: str = "ATP", seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed + year)
    skill = np.random.default_rng(1).normal(0, 1, 24)
    days = np.sort(rng.integers(0, 330, n))
    rows = []
    for d in days:
        a, b = rng.choice(24, 2, replace=False)
        p = 1 / (1 + np.exp(-(skill[a] - skill[b])))
        w, l, pw = (a, b, p) if rng.random() < p else (b, a, 1 - p)
        q = 1 / (1 + np.exp(-(np.log(pw / (1 - pw)) + rng.normal(0, 0.1))))
        rows.append({tour: 1, "Date": pd.Timestamp(year, 1, 1) + pd.Timedelta(days=int(d)), "Surface": "Hard",
                     "Best of": 3, "Winner": f"Jugador {w} ", "Loser": f"Jugador {l}", "Comment": "Completed",
                     "AvgW": round(1 / (q * 1.05), 3), "AvgL": round(1 / ((1 - q) * 1.05), 3)})
    return pd.DataFrame(rows)


def _write_xlsx(path, frame: pd.DataFrame) -> None:
    """Un .xlsx como los de Excel: textos compartidos, fechas como número de día y celdas vacías omitidas."""
    from xml.sax.saxutils import escape
    from zipfile import ZipFile

    main = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    texts: list[str] = []

    def cell(r, c, v):
        ref = f"{chr(65 + c)}{r}"
        if isinstance(v, str):
            texts.append(v)
            return f'<c r="{ref}" t="s"><v>{len(texts) - 1}</v></c>'
        if v != v:
            return ""
        return f'<c r="{ref}"><v>{(v - pd.Timestamp(1899, 12, 30)).days if isinstance(v, pd.Timestamp) else v}</v></c>'

    rows = "".join(f'<row r="{i}">{"".join(cell(i, c, v) for c, v in enumerate(vals))}</row>'
                   for i, vals in enumerate([list(frame.columns), *frame.to_numpy().tolist()], 1))
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    with ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook {main} xmlns:r="{rel}"><sheets>'
                                      '<sheet name="2020" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="rId1" '
                                                 'Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet {main}><sheetData>{rows}</sheetData></worksheet>")
        z.writestr("xl/sharedStrings.xml", f"<sst {main}>" + "".join(
            f'<si><r><t xml:space="preserve">{escape(t)}</t></r></si>' for t in texts) + "</sst>")


def _frame(cfg, *frames) -> pd.DataFrame:
    for i, f in enumerate(frames):
        f.to_csv(files.folder(cfg) / f"{i}.csv", index=False)
    return files.load(cfg).matches


def test_reads_excel_and_csv_and_removes_duplicates(cfg):
    a = _season(2020, 40)
    _write_xlsx(files.folder(cfg) / "2020.xlsx", a)
    (files.folder(cfg) / "wta").mkdir()
    _season(2020, 30, "WTA").to_csv(files.folder(cfg) / "wta" / "2020.csv", index=False)
    a.head(10).to_csv(files.folder(cfg) / "copia.csv", index=False)
    (files.folder(cfg) / "~$2020.xlsx").write_bytes(b"temporal de Excel")
    data = files.load(cfg)
    assert data.matches.groupby("tour").size().to_dict() == {
        "ATP": len(a.drop_duplicates(["Date", "Winner", "Loser"])), "WTA": 30}
    first = data.matches[data.matches["tour"] == "ATP"].iloc[0]
    assert (first["date"], first["winner"]) == (a["Date"][0], a["Winner"][0].strip())
    assert first["odds_w"] == pytest.approx(a["AvgW"][0])
    assert data.duplicated >= 10 and not data.matches["winner"].str.endswith(" ").any()


def test_unusable_files_are_explained(cfg):
    with pytest.raises(files.TennisDataError, match="no hay ficheros"):
        files.load(cfg)
    folder, good = files.folder(cfg), _season(2020, 20)
    cases = {"faltan las columnas Surface": good.drop(columns="Surface"), "ATP o WTA": good.drop(columns="ATP"),
             "no se entienden": good.assign(Date="ayer")}
    for text, frame in cases.items():
        frame.to_csv(folder / "x.csv", index=False)
        with pytest.raises(files.TennisDataError, match=text):
            files.load(cfg)
    (folder / "x.csv").unlink()
    (folder / "x.xls").write_bytes(b"")
    with pytest.raises(files.TennisDataError, match="xlsx"):
        files.load(cfg)


def test_dates_and_odds_are_read_carefully(cfg):
    f = _season(2020, 3).assign(Date="05/03/2020", PSW=2.0, PSL=1.9)
    f.loc[0, ["AvgW", "AvgL"]] = [1.01, 1.01]    # imposible: se usa Pinnacle
    f.loc[1, ["AvgW", "AvgL", "PSW"]] = np.nan
    f["Winner"], f["Loser"] = ["A", "B", "C"], ["D", "E", "F"]
    df = _frame(cfg, f)
    assert (df["date"] == pd.Timestamp(2020, 3, 5)).all()  # día/mes, como en la web británica
    assert df["odds_w"].iloc[0] == 2.0 and np.isnan(df["odds_w"].iloc[1])


def test_ratings_never_see_the_same_day_or_the_future(cfg):
    df = _frame(cfg, _season(2020, 400))
    gaps, _ = model.ratings(df, 250)
    cut = df["date"].iloc[200]
    changed = df.copy()
    later = changed["date"] >= cut
    changed.loc[later, ["winner", "loser"]] = changed.loc[later, ["loser", "winner"]].to_numpy()
    other, _ = model.ratings(changed, 250)
    before, same_day = (df["date"] < cut).to_numpy(), (df["date"] == cut).to_numpy()
    assert np.allclose(gaps[before], other[before])
    assert np.allclose(gaps[same_day][:, :2], -other[same_day][:, :2])  # solo cambia el signo


def test_retirements_do_not_teach(cfg):
    df = _frame(cfg, _season(2020, 50))
    _, state = model.ratings(df.assign(completed=False), 250)
    assert state == {}


def test_measures_year_by_year_and_trusts_the_market(cfg):
    out = model.run_tour(_frame(cfg, *[_season(y) for y in range(2015, 2022)]), cfg)
    m = out["metrics"]
    assert m["years"] == [2019, 2021]  # 3 de arranque + 1 para ajustar
    assert m["model"] < np.log(2) and m["market"] < m["model"]
    assert not out["use_blend"]       # el mercado simulado ya lo sabe todo
    a, b = "Jugador 1", "Jugador 2"
    p = model.model_p(out, a, b, "hard", 3)
    assert p + model.model_p(out, b, a, "hard", 3) == pytest.approx(1)
    assert model.final_p(out, p, None) is None and model.final_p(out, p, 0.6) == 0.6
    mixed = model.final_p(out | {"use_blend": True, "blend": [0.5, 0.5]}, 0.7, 0.6)
    assert 0.6 < mixed < 0.7


def test_too_few_years_is_an_error(cfg):
    with pytest.raises(ValueError, match="más años"):
        model.build(files.TennisData(_frame(cfg, _season(2020, 100))), cfg, "2026-12-25T00:00:00+00:00")


def test_page_shows_value_only_with_reference(cfg, ingest_raw_config, tmp_path, monkeypatch):
    import yaml
    from streamlit.testing.v1 import AppTest

    from .conftest import ROOT

    data = files.TennisData(_frame(cfg, *[_season(y) for y in range(2015, 2021)]))
    model.build(data, cfg, "2026-12-25T00:00:00+00:00")
    ingest_raw_config["paths"]["models_dir"] = str(cfg.paths.models_dir)
    file = tmp_path / "config.yaml"
    file.write_text(yaml.safe_dump(ingest_raw_config, allow_unicode=True), encoding="utf-8")
    monkeypatch.setenv("FOOTVALUE_CONFIG", str(file))
    app = AppTest.from_file(str(ROOT / "footvalue" / "ui" / "app.py"), default_timeout=60).run()
    app.sidebar.radio[0].set_value("Tenis").run()
    box = {s.label: s for s in app.selectbox}
    box["Jugador 1"].set_value("Jugador 1")
    box["Jugador 2"].set_value("Jugador 2").run()
    assert not app.exception and not app.dataframe
    for key, value in (("ten-ra", 1.8), ("ten-rb", 2.1), ("ten-ha", 2.0)):
        app.number_input(key=key).set_value(value)
    app.run()
    assert not app.exception and len(app.dataframe) == 1
