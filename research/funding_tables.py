"""Read bounded public ledger tables without evaluating formulas or following file references."""
import csv
import io
import re
import zipfile
from datetime import date, timedelta
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET

MAX_INPUT = 4_000_000
MAX_XML = 8_000_000
MAX_CELLS = 75_000
MAX_ROWS = 12_000
MAX_COLS = 100
SS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PARTY_HEADERS = {"vendor", "vendor name", "recipient", "recipient name", "payee", "payee name", "organization"}


class TableLimit(ValueError):
    pass


def xml(doc, name):
    raw = doc.read(name).decode("utf-8-sig")
    if "<!DOCTYPE" in raw.upper() or "<!ENTITY" in raw.upper() or "\0" in raw:
        raise TableLimit("Workbook XML contains unsupported declarations.")
    return ET.fromstring(raw)


def worksheet_rows(doc, path, shared):
    previous = 0
    for r in xml(doc, path).iterfind(f"{SS}sheetData/{SS}row"):
        num = int(r.get("r", str(previous + 1)))
        if not previous < num <= 1_048_576:
            raise TableLimit("Workbook row numbers are ambiguous.")
        previous = num
        cells = []
        for c in r.findall(SS + "c"):
            ref = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", c.get("r", ""))
            if not ref or int(ref[2]) != num:
                raise TableLimit("Workbook cells have ambiguous locations.")
            col = 0
            for letter in ref[1]:
                col = col * 26 + ord(letter) - 64
            if col <= len(cells) or col > MAX_COLS:
                raise TableLimit("Workbook columns exceed the reading limit or repeat.")
            cells.extend([""] * (col - len(cells) - 1))
            if c.find(SS + "f") is not None:
                raise TableLimit("Workbook contains formula cells. A values-only export or manual review is needed.")
            kind = c.get("t")
            value = c.findtext(SS + "v") or ""
            if kind == "s":
                idx = int(value)
                if not 0 <= idx < len(shared):
                    raise TableLimit("Workbook text references could not be resolved.")
                value = shared[idx]
            elif kind == "inlineStr":
                value = "".join(t.text or "" for t in c.iter(SS + "t"))
            cells.append(value)
        yield num, cells


def xlsx_sheets(body):
    with zipfile.ZipFile(io.BytesIO(body)) as doc:
        members = doc.infolist()
        names = set(doc.namelist())
        if (len(members) > 256 or len(names) != len(members)
                or sum(x.file_size for x in members) > MAX_XML
                or any(x.flag_bits & 1 or ".." in PurePosixPath(x.filename).parts for x in members)):
            raise TableLimit("Workbook exceeds the archive limits or has ambiguous members.")
        if any(n.lower().endswith(".bin") or n.lower().startswith(("xl/externallinks/", "xl/embeddings/")) for n in names):
            raise TableLimit("Embedded binaries or external workbook links require manual review.")
        for n in names:
            if n.endswith(".rels"):
                if any(el.get("TargetMode", "").lower() == "external" for el in xml(doc, n)):
                    raise TableLimit("Workbook contains external relationships. A self-contained copy is needed.")
        shared = []
        if "xl/sharedStrings.xml" in names:
            shared = ["".join(t.text or "" for t in item.iter(SS + "t"))
                      for item in xml(doc, "xl/sharedStrings.xml").findall(SS + "si")]
        rels = {r.get("Id"): r for r in xml(doc, "xl/_rels/workbook.xml.rels")}
        book = xml(doc, "xl/workbook.xml")
        sheets = book.findall(f"{SS}sheets/{SS}sheet")
        if not 1 <= len(sheets) <= 12:
            raise TableLimit("The workbook has no readable sheets or exceeds the 12-sheet limit.")
        properties = book.find(SS + "workbookPr")
        epoch = date(1904, 1, 1) if properties is not None and properties.get("date1904") in {"true", "1"} else date(1899, 12, 30)
        for number, sheet in enumerate(sheets, 1):
            rel = rels[sheet.get(REL + "id")]
            path = rel.get("Target", "")
            if not rel.get("Type", "").endswith("/worksheet") or not re.fullmatch(r"(?:/xl/)?worksheets/sheet[0-9]+\.xml", path):
                raise TableLimit("A sheet reference is unsupported. The workbook needs manual review.")
            path = path.lstrip("/") if path.startswith("/") else "xl/" + path
            yield f"Worksheet {number}", worksheet_rows(doc, path, shared), epoch


def row_date(value, epoch):
    try:
        if re.fullmatch(r"\d{4}-\d\d-\d\d(?:T00:00:00)?", value):
            return date.fromisoformat(value[:10]).isoformat()
        m = re.fullmatch(r"(\d\d?)/(\d\d?)/(\d{4})", value)
        if m:
            return date(int(m[3]), int(m[1]), int(m[2])).isoformat()
        if epoch and re.fullmatch(r"\d{5}(?:\.0+)?", value):
            return (epoch + timedelta(days=int(float(value)))).isoformat()
    except (ValueError, OverflowError):
        pass
    return None


def read_rows(body, ext):
    if len(body) > MAX_INPUT:
        raise TableLimit("The table exceeds the 4 MB download-to-reader limit.")
    try:
        if ext == ".xlsx":
            sheets = xlsx_sheets(body)
        else:
            raw = body.decode("utf-8-sig")
            if "\0" in raw or raw.lstrip().startswith(("<", "%PDF", "PK")):
                raise TableLimit("The table did not return a readable UTF-8 delimited file.")
            reader = csv.reader(io.StringIO(raw, newline=""), delimiter="\t" if ext == ".tsv" else ",", strict=True)
            sheets = [("Delimited table", enumerate(reader, 1), None)]
        output = []
        count = 0
        row_count = 0
        for label, rows, epoch in sheets:
            headings = {}
            for number, cells in rows:
                count += len(cells)
                row_count += 1
                if (row_count > MAX_ROWS or count > MAX_CELLS or len(cells) > MAX_COLS
                        or any(len(c) > 4096 for c in cells)):
                    raise TableLimit("The table exceeds the bounded row, column or cell limits.")
                cells = [c.strip() for c in cells]
                labels = [re.sub(r"[^a-z0-9]+", " ", c.lower()).strip() for c in cells]
                if any(h in PARTY_HEADERS for h in labels):
                    headings = dict(enumerate(labels))
                    continue
                parts, dates = [], []
                parties = [cells[i] if i < len(cells) else "" for i, h in headings.items() if h in PARTY_HEADERS]
                listed_amount = False
                for i, value in enumerate(cells):
                    if not value:
                        continue
                    if re.match(r"^(?:=|@|[+-][a-zA-Z]+\()", value):
                        raise TableLimit("The delimited table has formula-like cells. A values-only copy is needed.")
                    header = headings.get(i, "")
                    if header in {"amount", "total", "payment amount", "check amount", "amount paid"} and re.fullmatch(r"[()$,.\d +\-]+", value) and re.search(r"\d", value):
                        listed_amount = True
                    if re.fullmatch(r"(?:(?:check|payment|invoice|filing|posted|transaction|receipt) )?date", header):
                        dt = row_date(value, epoch)
                        if dt:
                            dates.append(dt)
                    parts.append(header + " " + value if header and header not in PARTY_HEADERS else value)
                if parts:
                    output.append((label, number, " | ".join(parts), tuple(dict.fromkeys(dates)), listed_amount, parties))
        if not output:
            raise TableLimit("No readable data rows were located in the table.")
        return output
    except TableLimit:
        raise
    except (ValueError, KeyError, OverflowError, UnicodeError, ET.ParseError, RuntimeError, NotImplementedError,
            zipfile.BadZipFile, csv.Error, OSError) as exc:
        raise TableLimit("The official table could not be decoded safely.") from exc
