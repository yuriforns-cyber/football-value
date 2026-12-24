"""Lector mínimo de la primera hoja de un .xlsx (un zip con XML), sin instalar nada más.

Devuelve las celdas como texto o número. Las fechas de Excel son números de día: quien llama
las convierte con `excel_dates`.
"""

from __future__ import annotations

import re
from pathlib import Path
from posixpath import join, normpath
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pandas as pd

_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
MAX_BYTES = 200_000_000  # un año de tenis ocupa pocos MB: por encima, el fichero no es normal


def _name(el) -> str:
    return el.tag.rsplit("}", 1)[-1]


def _children(el, name: str):
    return [c for c in el if _name(c) == name]


def _text(el) -> str:
    """Texto de una cadena, sin las guías fonéticas (rPh)."""
    return "".join(t.text or "" for part in el for t in ([part] if _name(part) == "t" else
                                                          _children(part, "t") if _name(part) == "r" else []))


def _column(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group():
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_first_sheet(path: Path) -> tuple[pd.DataFrame, bool]:
    """(tabla con la primera fila como cabecera, True si las fechas cuentan desde 1904)."""
    with ZipFile(path) as z:
        if sum(i.file_size for i in z.infolist()) > MAX_BYTES:
            raise ValueError("fichero demasiado grande")
        book = ET.fromstring(z.read("xl/workbook.xml"))
        sheet = next(s for part in _children(book, "sheets") for s in _children(part, "sheet"))
        rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
        target = rels[sheet.get(_REL)]
        target = target.lstrip("/") if target.startswith("/") else normpath(join("xl", target))
        shared = ([_text(si) for si in ET.fromstring(z.read("xl/sharedStrings.xml"))]
                  if "xl/sharedStrings.xml" in z.namelist() else [])
        data = ET.fromstring(z.read(target))
    props = _children(book, "workbookPr")
    since_1904 = bool(props) and props[0].get("date1904") in ("1", "true")
    rows = []
    for row in (r for part in _children(data, "sheetData") for r in _children(part, "row")):
        cells = {}
        for i, c in enumerate(_children(row, "c")):
            value = _value(c, shared)
            if value is not None:
                cells[_column(c.get("r")) if c.get("r") else i] = value
        if cells:
            rows.append(cells)
    if not rows:
        return pd.DataFrame(), since_1904
    head = rows[0]
    return (pd.DataFrame([{name: r.get(i) for i, name in head.items()} for r in rows[1:]],
                         columns=list(dict.fromkeys(head.values()))), since_1904)


def _value(cell, shared: list[str]):
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        return _text(_children(cell, "is")[0])
    v = _children(cell, "v")
    if not v or v[0].text is None or kind == "e":
        return None
    if kind == "s":
        return shared[int(v[0].text)]
    return float(v[0].text) if kind == "n" else v[0].text


def excel_dates(values: pd.Series, since_1904: bool) -> pd.Series:
    """Números de día -> fecha. Lo que venga como texto se lee como día/mes/año."""
    days = pd.to_numeric(values, errors="coerce")
    out = pd.to_datetime(days, unit="D", origin="1904-01-01" if since_1904 else "1899-12-30", errors="coerce")
    return out.fillna(pd.to_datetime(values.where(days.isna()), errors="coerce", dayfirst=True, format="mixed"))
