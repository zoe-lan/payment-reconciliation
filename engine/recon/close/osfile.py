"""
osfile.py — the Daily Outstanding Report workbook.

The (SGD) and (USD) tabs each have two sections, "Credits not received" and "Debits not realized": a title row,
a header row (Post Date | Fund | Transaction Nb | TD | SD | Amount | Type | Description | Comments | Age | Error |
Name Error | Action), the data rows and a "Sub Total" row. Amounts are numbers or small formulas the team types
(e.g. "=6050-200"); both are read.
"""
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import openpyxl
import pandas as pd

from ..text_utils import clean_spaces

COLS = 14                                   # columns A–N
CNR, DNR = "Credits not received", "Debits not realized"
HEADERS = {"post date": "Post Date", "fund code": "Fund", "fund": "Fund", "transaction nb": "Transaction Nb",
           "td": "TD", "sd": "SD", "amount": "Amount", "type": "Type", "description": "Description",
           "comments": "Comments", "age": "Age", "error": "Error", "name error": "Name Error", "action": "Action"}
FIELDS = ["Post Date", "Fund", "Transaction Nb", "TD", "SD", "Amount", "Type", "Description", "Comments", "Age",
          "Error", "Name Error", "Action"]
DEALER_IN_TEXT = re.compile(r"^(.*?\(([A-Z]{3}\d{7})\))")
SAFE_FORMULA = re.compile(r"^=\s*[-+]?[\d.,\s+\-*/()]+$")


def currency_tabs(wb) -> dict:
    out = {}
    for ws in wb.worksheets:
        m = re.match(r"\s*\((SGD|USD)\)", ws.title)
        if m:
            out[m.group(1)] = ws
    return out


@dataclass
class Section:
    title_row: int
    header_row: int
    rows: list            # Excel rows with data
    sub_row: int          # "Sub Total" row
    columns: dict         # field name → column number


def find_section(ws, title: str):
    title = title.lower()
    start = next((r for r in range(1, ws.max_row + 1)
                  if clean_spaces(ws.cell(r, 1).value).lower().startswith(title)), None)
    if start is None:
        return None
    hdr = next((r for r in range(start + 1, min(start + 6, ws.max_row + 1))
                if any(clean_spaces(ws.cell(r, c).value).lower().startswith("transaction nb")
                       for c in range(1, COLS + 1))), None)
    if hdr is None:
        return None
    columns = {}
    for c in range(1, COLS + 1):
        name = HEADERS.get(clean_spaces(ws.cell(hdr, c).value).split(" (")[0].lower())
        if name and name not in columns:
            columns[name] = c
    rows, r = [], hdr + 1
    while r <= ws.max_row:
        if any("sub total" in clean_spaces(ws.cell(r, c).value).lower() for c in range(1, COLS + 1)):
            break
        if any(ws.cell(r, c).value not in (None, "") for c in range(1, COLS + 1)):
            rows.append(r)
        r += 1
    return Section(start, hdr, rows, r, columns)


def to_date(v):
    if v is None or v == "" or (isinstance(v, float) and v != v):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    t = pd.to_datetime(str(v), errors="coerce", dayfirst=True)
    return None if pd.isna(t) else t.date()


def eval_amount(v):
    """A number, or a simple typed formula such as '=6050-200' → float; anything else → None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return round(float(v), 2)
    text = str(v or "").strip()
    if SAFE_FORMULA.match(text):
        try:
            return round(float(eval(text[1:].replace(",", ""), {"__builtins__": {}}, {})), 2)
        except Exception:
            return None
    try:
        return round(float(text.replace(",", "")), 2) if text else None
    except ValueError:
        return None


def tr_of(description, transaction_nb="") -> str:
    m = re.search(r"(?:TR|Trade ref)\s*(\d{6,8})", str(description or ""), re.I)
    if m:
        return m.group(1)
    t = clean_spaces(transaction_nb)
    return t if re.fullmatch(r"\d{6,8}", t.replace(".0", "")) else ""


def read_rows(path: Path) -> pd.DataFrame:
    """Every data row of both sections of both currency tabs (values, the typed Amount and the Excel row)."""
    wbf = openpyxl.load_workbook(path)                    # formulas as typed
    wbv = openpyxl.load_workbook(path, data_only=True)    # values Excel saved
    out = []
    for cur, ws in currency_tabs(wbf).items():
        wv = wbv[ws.title]
        for title in (CNR, DNR):
            sec = find_section(ws, title)
            if sec is None:
                continue
            for r in sec.rows:
                row = {"Currency": cur, "Section": title, "Row": r}
                for name in FIELDS:
                    c = sec.columns.get(name)
                    row[name] = wv.cell(r, c).value if c else None
                c = sec.columns.get("Amount")
                typed = ws.cell(r, c).value if c else None
                row["Amount Typed"] = typed
                amt = eval_amount(typed)
                row["Amount"] = amt if amt is not None else eval_amount(row["Amount"])
                for k in ("Post Date", "TD", "SD"):
                    row[k + " (date)"] = to_date(row[k])
                row["TR"] = tr_of(row["Description"], row["Transaction Nb"])
                out.append(row)
    return pd.DataFrame(out)


def balances(path: Path) -> dict:
    """{currency: (opening, closing, statement date)} as written in the report header."""
    wb = openpyxl.load_workbook(path, data_only=True)
    out = {}
    for cur, ws in currency_tabs(wb).items():
        op = cl = sd = None
        for r in range(1, 15):
            a = clean_spaces(ws.cell(r, 1).value)
            if a.lower().startswith("opening balance"):
                op = eval_amount(a.split(":")[-1])
            elif a.lower().startswith("closing balance"):
                cl = eval_amount(a.split(":")[-1])
            elif a.lower().startswith("statement date"):
                sd = to_date(ws.cell(r, 2).value)
        out[cur] = (op, cl, sd)
    return out


def dealer_names(paths: list) -> dict:
    """{dealer account code: wording the team used in Comments} from earlier reports (latest wins)."""
    names = {}
    for p in paths:
        try:
            rows = read_rows(p)
        except Exception:
            continue
        for text in rows.loc[rows["Section"] == DNR, "Comments"].dropna():
            m = DEALER_IN_TEXT.match(clean_spaces(text))
            if m:
                names[m.group(2)] = m.group(1).strip()
    return names
