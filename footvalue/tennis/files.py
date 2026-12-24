"""Lectura de los ficheros anuales de tennis-data.co.uk (.xlsx o .csv).

La web rechaza las descargas automáticas (HTTP 403), así que los descarga el usuario con su
navegador en data/manual/tennis. Los nombres de columna son los que usa esa web hasta donde
sabemos, sin haberlos podido comprobar: si falta alguna, se dice cuál y no se sigue.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from footvalue.schemas.config import AppConfig
from footvalue.tennis.xlsx import excel_dates, read_first_sheet

REQUIRED = ("Date", "Surface", "Best of", "Winner", "Loser", "Comment")
ODDS = (("AvgW", "AvgL"), ("PSW", "PSL"))   # media del mercado; si falta, Pinnacle
SURFACES = {"hard": "Dura", "clay": "Tierra", "grass": "Hierba", "carpet": "Moqueta"}
MARGIN = (0.97, 1.25)                       # suma de 1/cuota creíble en un mercado de dos
COLUMNS = ["tour", "date", "surface", "best_of", "winner", "loser", "completed", "odds_w", "odds_l"]


class TennisDataError(ValueError):
    pass


@dataclass
class TennisData:
    matches: pd.DataFrame
    files: list[str] = field(default_factory=list)
    invalid: int = 0
    duplicated: int = 0


def folder(config: AppConfig) -> Path:
    return config.paths.manual_dir / config.tennis.folder


def load(config: AppConfig) -> TennisData:
    root = folder(config)
    # «~$» son los ficheros temporales que Excel deja mientras tiene uno abierto.
    paths = sorted(p for p in root.rglob("*") if p.suffix.lower() in (".xlsx", ".csv", ".xls")
                   and not p.name.startswith("~$")) if root.exists() else []
    if not paths:
        raise TennisDataError(f"no hay ficheros de tenis en {root}")
    parts, out = [], TennisData(pd.DataFrame(columns=COLUMNS))
    for path in paths:
        frame, bad = read_file(path, config.ingest.max_invalid_row_share)
        parts.append(frame)
        out.files.append(path.relative_to(root).as_posix())
        out.invalid += bad
    df = pd.concat(parts, ignore_index=True)
    unique = df.drop_duplicates(["tour", "date", "winner", "loser"])
    out.duplicated = len(df) - len(unique)
    out.matches = unique.sort_values(["tour", "date"], kind="mergesort").reset_index(drop=True)
    return out


def read_file(path: Path, max_invalid_share: float) -> tuple[pd.DataFrame, int]:
    if path.suffix.lower() == ".xls":
        raise TennisDataError(f"{path.name}: es un Excel antiguo; ábrelo y guárdalo como .xlsx")
    try:
        if path.suffix.lower() == ".csv":
            raw, since_1904 = pd.read_csv(path, encoding="utf-8-sig"), False
        else:
            raw, since_1904 = read_first_sheet(path)
    except Exception as exc:  # noqa: BLE001 - cualquier fichero dañado acaba en el mismo aviso
        raise TennisDataError(f"{path.name}: no se puede leer ({type(exc).__name__})") from exc
    raw.columns = [str(c).strip() for c in raw.columns]
    if missing := [c for c in REQUIRED if c not in raw.columns]:
        raise TennisDataError(f"{path.name}: faltan las columnas {', '.join(missing)}")
    tours = [t for t in ("ATP", "WTA") if t in raw.columns]
    if len(tours) != 1:
        raise TennisDataError(f"{path.name}: no se sabe si es ATP o WTA (falta esa columna)")
    raw = raw.dropna(how="all")
    if raw["Date"].astype(str).str.match(r"\d{4}-").all():
        dates = pd.to_datetime(raw["Date"], errors="coerce", format="ISO8601")
    else:
        dates = excel_dates(raw["Date"], since_1904)
    text = raw["Winner"].astype("string").str.strip(), raw["Loser"].astype("string").str.strip()
    df = pd.DataFrame({
        "tour": tours[0],
        "date": dates.dt.normalize(),
        "surface": raw["Surface"].astype("string").str.strip().str.lower(),
        "best_of": pd.to_numeric(raw["Best of"], errors="coerce"),
        "winner": text[0], "loser": text[1],
        "completed": raw["Comment"].astype("string").str.strip().str.lower().eq("completed").fillna(False),
    })
    odds = np.full((len(raw), 2), np.nan)
    for w, l in ODDS:
        if w in raw.columns and l in raw.columns:
            pair = raw[[w, l]].apply(pd.to_numeric, errors="coerce").to_numpy(float)
            with np.errstate(divide="ignore", invalid="ignore"):
                total = (1 / pair).sum(axis=1)
            fine = (pair > 1).all(axis=1) & (total >= MARGIN[0]) & (total <= MARGIN[1])
            odds = np.where((np.isnan(odds[:, 0]) & fine)[:, None], pair, odds)
    df["odds_w"], df["odds_l"] = odds[:, 0], odds[:, 1]
    ok = (df["date"].notna() & df["surface"].isin(list(SURFACES)) & df["best_of"].isin([3, 5])
          & df["winner"].fillna("").ne("") & df["loser"].fillna("").ne("") & (df["winner"] != df["loser"]).fillna(False))
    bad = int((~ok).sum())
    if len(df) == 0 or bad / len(df) > max_invalid_share:
        raise TennisDataError(f"{path.name}: {bad} de {len(df)} filas no se entienden; no se usa el fichero")
    return df[ok].astype({"winner": str, "loser": str, "surface": str, "best_of": int})[COLUMNS], bad
