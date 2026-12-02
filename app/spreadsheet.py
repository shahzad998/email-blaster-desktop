"""Spreadsheet reading and writing with the standard library only.

An .xlsx file is a zip of XML parts, so both directions are plain
zipfile plus xml.etree work. No pip package is needed, which keeps the
app dependency free apart from tzdata.

read_rows accepts .csv (utf-8-sig) and .xlsx (first sheet only).
write_xlsx writes a minimal valid workbook: one sheet, all values as
shared strings. Callers sanitise formula cells before writing, the
same way the CSV export does.
"""
from __future__ import annotations

import csv
import re
import zipfile
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WS_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"
SS_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings"

_COL_RE = re.compile(r"^([A-Z]+)([0-9]+)$")


def _col_to_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - ord("A") + 1
    return n - 1


def _index_to_col(idx: int) -> str:
    letters = ""
    n = idx + 1
    while n:
        n, rem = divmod(n - 1, 26)
        letters = chr(ord("A") + rem) + letters
    return letters


def _text_of(elem) -> str:
    return "".join(t.text or "" for t in elem.iter(f"{{{NS}}}t"))


def _number_text(raw: str) -> str:
    try:
        return str(int(raw))
    except ValueError:
        pass
    try:
        value = float(raw)
    except ValueError:
        return raw
    if value == int(value):
        return str(int(value))
    return str(value)


def _read_xlsx(path: str) -> list[list[str]]:
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        if "xl/workbook.xml" not in names:
            raise ValueError("Not a valid .xlsx file (no workbook part).")
        workbook = ET.fromstring(zf.read("xl/workbook.xml"))
        sheets = workbook.find(f"{{{NS}}}sheets")
        if sheets is None or len(sheets) == 0:
            raise ValueError("Not a valid .xlsx file (no sheets).")
        first = sheets[0]
        rid = first.get(f"{{{REL_NS}}}id")
        sheet_path = "xl/worksheets/sheet1.xml"
        if rid and "xl/_rels/workbook.xml.rels" in names:
            rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rels:
                if rel.get("Id") == rid and rel.get("Type") == WS_TYPE:
                    target = rel.get("Target", "")
                    sheet_path = target[1:] if target.startswith("/") else "xl/" + target.lstrip("/")
                    break
        if sheet_path not in names:
            raise ValueError("Not a valid .xlsx file (sheet part missing).")
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            sst = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            shared = [_text_of(si) for si in sst.findall(f"{{{NS}}}si")]
        sheet = ET.fromstring(zf.read(sheet_path))
        data = sheet.find(f"{{{NS}}}sheetData")
        rows: list[list[str]] = []
        if data is None:
            return rows
        for row_el in data.findall(f"{{{NS}}}row"):
            cells: dict[int, str] = {}
            pos = 0
            for cell in row_el.findall(f"{{{NS}}}c"):
                ref = cell.get("r") or ""
                match = _COL_RE.match(ref)
                col = _col_to_index(match.group(1)) if match else pos
                pos = col + 1
                kind = cell.get("t")
                value_el = cell.find(f"{{{NS}}}v")
                is_el = cell.find(f"{{{NS}}}is")
                if kind == "s":
                    idx = int(value_el.text) if value_el is not None and value_el.text else -1
                    cells[col] = shared[idx] if 0 <= idx < len(shared) else ""
                elif kind == "inlineStr":
                    cells[col] = _text_of(is_el) if is_el is not None else ""
                elif kind == "str":
                    cells[col] = value_el.text if value_el is not None else ""
                elif kind == "b":
                    cells[col] = "TRUE" if (value_el is not None and value_el.text == "1") else "FALSE"
                elif kind == "e":
                    cells[col] = ""
                else:
                    cells[col] = _number_text(value_el.text) if value_el is not None and value_el.text else ""
            if cells:
                last = max(cells)
                rows.append([cells.get(i, "") for i in range(last + 1)])
            else:
                rows.append([])
        # Trailing empty cells are not stored in the file, so pad every
        # row to the widest row: columns must line up with the header.
        width = max((len(r) for r in rows), default=0)
        return [r + [""] * (width - len(r)) for r in rows]


def read_rows(path: str) -> list[list[str]]:
    """Read the first sheet of a .csv or .xlsx file as rows of text."""
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    if ext == "csv":
        with open(path, newline="", encoding="utf-8-sig") as handle:
            return [list(row) for row in csv.reader(handle)]
    if ext == "xlsx":
        return _read_xlsx(path)
    raise ValueError("Only .csv and .xlsx files are accepted.")


def write_xlsx(path: str, headers: list[str], rows: list[list[str]]) -> None:
    """Write headers plus rows to a minimal .xlsx workbook."""
    strings: list[str] = []
    lookup: dict[str, int] = {}

    def string_id(value: str) -> int:
        if value not in lookup:
            lookup[value] = len(strings)
            strings.append(value)
        return lookup[value]

    grid = [list(headers)] + [list(row) for row in rows]
    for row in grid:
        for value in row:
            string_id("" if value is None else str(value))

    def sheet_xml() -> str:
        parts = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
                 f'<worksheet xmlns="{NS}"><sheetData>']
        for r, row in enumerate(grid, start=1):
            parts.append(f"<row r=\"{r}\">")
            for c, value in enumerate(row):
                text = "" if value is None else str(value)
                if text == "":
                    continue
                ref = f"{_index_to_col(c)}{r}"
                parts.append(f"<c r=\"{ref}\" t=\"s\"><v>{string_id(text)}</v></c>")
            parts.append("</row>")
        parts.append("</sheetData></worksheet>")
        return "".join(parts)

    sst = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
           f'<sst xmlns="{NS}" count="{sum(len(r) for r in grid)}" uniqueCount="{len(strings)}">']
    for text in strings:
        sst.append(f"<si><t>{escape(text)}</t></si>")
    sst.append("</sst>")

    content_types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                     '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                     '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Default Extension="xml" ContentType="application/xml"/>'
                     '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                     '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                     '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
                     '</Types>')
    root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                 '</Relationships>')
    workbook = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<workbook xmlns="{NS}" xmlns:r="{REL_NS}">'
                '<sheets><sheet name="Contacts" sheetId="1" r:id="rId1"/></sheets></workbook>')
    workbook_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                     '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                     f'<Relationship Id="rId1" Type="{WS_TYPE}" Target="worksheets/sheet1.xml"/>'
                     f'<Relationship Id="rId2" Type="{SS_TYPE}" Target="sharedStrings.xml"/>'
                     '</Relationships>')

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml())
        zf.writestr("xl/sharedStrings.xml", "".join(sst))
