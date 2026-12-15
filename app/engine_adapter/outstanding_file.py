"""Reading a Daily Outstanding Report with the close's own reader.

Used for the final report a maker uploads after adjusting the draft in Excel: the format check, the balance
check against the Bank Statement closing balance (the same sum the close makes for the draft), the yellow cells that
still need a value, and the differences from the draft row by row.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd
from openpyxl import load_workbook
from openpyxl.styles import PatternFill

import app.engine_adapter  # noqa: F401  (makes the engine importable)
from recon import readers  # noqa: E402
from recon.close import osfile  # noqa: E402
from recon.close import outstanding as engine_outstanding  # noqa: E402
from recon.text_utils import clean_spaces  # noqa: E402

CURRENCIES = ("SGD", "USD")
SECTIONS = (osfile.CNR, osfile.DNR)
COMPARED = ["Post Date", "Fund", "Transaction Nb", "TD", "SD", "Amount", "Type", "Description", "Comments"]
YELLOW = "FFFF00"
CLOSING_CODE = 15  # Bank Statement summary line of the closing balance, as the close uses it


class OutstandingFileError(ValueError):
    """The file is not a Daily Outstanding Report the close can read."""


@dataclass
class Row:
    currency: str
    section: str
    excel_row: int
    values: dict[str, Any]  # COMPARED fields, normalised for comparison and display
    amount: Decimal

    @property
    def identity(self) -> str:
        tr = self.values.get("TR")
        if tr:
            return f"TR {tr}"
        number = str(self.values.get("Transaction Nb") or "")
        if any(ch.isalnum() for ch in number):
            return number
        return str(self.values.get("Description") or "")[:80] or f"row {self.excel_row}"


@dataclass
class ParsedReport:
    rows: list[Row]
    statement_dates: dict[str, date | None]
    to_fill: list[tuple[str, str, int, str]] = field(default_factory=list)  # currency, section, row, column

    def totals(self) -> dict[str, Decimal]:
        found = {c: Decimal("0.00") for c in CURRENCIES}
        for r in self.rows:
            found[r.currency] = found.get(r.currency, Decimal("0.00")) + r.amount
        return found


def _text(value: Any) -> str:
    try:
        if value is None or pd.isna(value):  # empty cells come back as None, NaN or NaT
            return ""
    except (TypeError, ValueError):
        pass
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value != value:
        return ""
    return clean_spaces(value)


def _amount(row: dict) -> tuple[str, Decimal]:
    """The Amount as the close counts it, and the text to compare (a typed formula the close cannot work
    out is compared as typed)."""
    value = row.get("Amount")
    if value is not None and value == value:
        number = Decimal(str(engine_outstanding.r2(value)))
        return f"{number:,.2f}", number
    typed = row.get("Amount Typed")
    return clean_spaces(typed), Decimal("0.00")


def read(path: Path) -> ParsedReport:
    try:
        table = osfile.read_rows(Path(path))
        headers = osfile.balances(Path(path))
        wb = load_workbook(Path(path))
    except Exception as err:  # noqa: BLE001  (openpyxl and pandas raise many kinds)
        raise OutstandingFileError(f"The file cannot be read as an Outstanding Report ({err}).") from err
    tabs = osfile.currency_tabs(wb)
    if "SGD" not in tabs:
        raise OutstandingFileError("The file has no (SGD) tab.")
    for currency, ws in tabs.items():
        for title in SECTIONS:
            if osfile.find_section(ws, title) is None:
                raise OutstandingFileError(f"The ({currency}) tab has no '{title}' section.")

    rows: list[Row] = []
    for _, r in table.iterrows() if len(table) else []:
        record = r.to_dict()
        shown, number = _amount(record)
        values = {name: _text(record.get(name)) for name in COMPARED}
        values["Amount"] = shown
        values["TR"] = _text(record.get("TR"))
        rows.append(Row(record["Currency"], record["Section"], int(record["Row"]), values, number))

    to_fill = []
    for currency, ws in tabs.items():
        for title in SECTIONS:
            section = osfile.find_section(ws, title)
            for excel_row in section.rows:
                for name, column in section.columns.items():
                    if name in {"Age", "Error", "Name Error", "Action"}:
                        continue
                    cell = ws.cell(excel_row, column)
                    colour = cell.fill.fgColor.rgb if cell.fill and cell.fill.fill_type == "solid" else None
                    if isinstance(colour, str) and colour.upper().endswith(YELLOW) and cell.value in (None, ""):
                        to_fill.append((currency, title, excel_row, name))
    return ParsedReport(rows, {c: v[2] for c, v in headers.items()}, to_fill)


def closing_balances(bank_statement_path: Path, sd: date) -> dict[str, Decimal | None]:
    table = readers.read_bank_statement(Path(bank_statement_path))
    found = {}
    for currency in CURRENCIES:
        value = engine_outstanding._balance(table, sd, currency, CLOSING_CODE)
        found[currency] = Decimal(str(value)) if value is not None else None
    return found


@dataclass
class Difference:
    key: str
    section: str
    change: str  # added | removed | changed
    draft: dict[str, Any] | None
    final: dict[str, Any] | None


def _keyed(rows: list[Row]) -> dict[tuple[str, str], Row]:
    found: dict[tuple[str, str], Row] = {}
    seen: dict[tuple[str, str], int] = {}
    for r in rows:
        section = f"{r.currency} · {r.section}"
        base = (section, r.identity)
        seen[base] = seen.get(base, 0) + 1
        key = r.identity if seen[base] == 1 else f"{r.identity} #{seen[base]}"
        found[(section, key)] = r
    return found


def differences(draft: ParsedReport, final: ParsedReport) -> list[Difference]:
    """Every row added, removed or changed between the draft and the final report. Rows are matched by
    currency, section and TR (else bank reference, else description); others count as removed and added."""
    a, b = _keyed(draft.rows), _keyed(final.rows)
    found = []
    for (section, key), row in a.items():
        other = b.get((section, key))
        if other is None:
            found.append(Difference(key, section, "removed", _shown(row.values), None))
            continue
        changed = [n for n in COMPARED if row.values.get(n, "") != other.values.get(n, "")]
        if changed:
            found.append(
                Difference(
                    key,
                    section,
                    "changed",
                    {n: row.values.get(n, "") for n in changed},
                    {n: other.values.get(n, "") for n in changed},
                )
            )
    for (section, key), row in b.items():
        if (section, key) not in a:
            found.append(Difference(key, section, "added", None, _shown(row.values)))
    order = {s: i for i, s in enumerate(f"{c} · {t}" for c in CURRENCIES for t in SECTIONS)}
    found.sort(key=lambda d: (order.get(d.section, 99), d.key))
    return found


def _shown(values: dict[str, Any]) -> dict[str, Any]:
    return {n: values.get(n, "") for n in COMPARED if values.get(n, "")}


# ---------------------------------------------------------------- edited in the browser (5.6, US-33)

EDITABLE = ["Post Date", "Fund", "Transaction Nb", "TD", "SD", "Amount", "Type", "Description", "Comments"]
DATE_FIELDS = {"Post Date", "TD", "SD"}


def editor_rows(path: Path) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """{currency: {"cnr"|"dnr": [{"src": excel row, "values": {field: text}, "yellow": [fields]}]}} for the
    browser editor; values are shown as typed (a formula keeps its text)."""
    wb = load_workbook(Path(path))
    found: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for currency, ws in osfile.currency_tabs(wb).items():
        found[currency] = {}
        for key, title in (("cnr", osfile.CNR), ("dnr", osfile.DNR)):
            section = osfile.find_section(ws, title)
            rows = []
            for excel_row in section.rows if section else []:
                values, yellow = {}, []
                for name in EDITABLE:
                    column = section.columns.get(name)
                    if column is None:
                        continue
                    cell = ws.cell(excel_row, column)
                    values[name] = _editor_text(cell.value)
                    colour = cell.fill.fgColor.rgb if cell.fill and cell.fill.fill_type == "solid" else None
                    if isinstance(colour, str) and colour.upper().endswith(YELLOW):
                        yellow.append(name)
                rows.append({"src": excel_row, "values": values, "yellow": yellow})
            found[currency][key] = rows
    return found


def _editor_text(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def _cell_value(name: str, value: Any) -> Any:
    """A value typed in the browser, as the cell should hold it."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, int | float):
        return value
    text = str(value).strip()
    if name in DATE_FIELDS:
        try:
            d = date.fromisoformat(text[:10])
            return datetime(d.year, d.month, d.day)
        except ValueError:
            for fmt in ("%d/%m/%Y", "%d %b %Y", "%d-%b-%Y", "%d-%b-%y"):
                try:
                    return datetime.strptime(text, fmt)
                except ValueError:
                    continue
            return text  # the team writes notes such as "-" in date cells
    if name == "Amount":
        if text.startswith("="):
            return text
        try:
            return float(text.replace(",", ""))
        except ValueError:
            if text in {"-", "TBC"}:
                return text
            raise OutstandingFileError(f"Amount '{text}' is not a number.") from None
    return text


class _TabWriter:
    """Rewrites the data rows of one currency tab, as the close does when it writes the draft."""

    def __init__(self, ws, cnr, dnr) -> None:
        self.ws, self.cnr, self.dnr = ws, cnr, dnr
        self.stmt = engine_outstanding._statement_cell(ws)
        self.width = osfile.COLS
        self.styles = {r: engine_outstanding._snap(ws, r) for r in range(1, ws.max_row + 1)}
        self.keep = {r: [ws.cell(r, c).value for c in range(1, self.width + 1)] for r in range(1, ws.max_row + 1)}
        first_cnr = self.styles[cnr.rows[0]] if cnr.rows else self.styles[cnr.header_row]
        self.template = {"cnr": first_cnr, "dnr": self.styles[dnr.rows[0]] if dnr.rows else first_cnr}
        self.columns = dnr.columns
        self.known = set(cnr.rows) | set(dnr.rows)
        self.last_old = ws.max_row
        self.r = cnr.header_row + 1

    def _style(self, style) -> None:
        engine_outstanding._put(self.ws, self.r, style)

    def _copy(self, source_row: int) -> None:
        self._style(self.styles[source_row])
        for c, v in enumerate(self.keep[source_row], 1):
            self.ws.cell(self.r, c).value = v

    def put(self, row: dict[str, Any], key: str) -> None:
        src, columns = row.get("src"), self.columns
        if isinstance(src, int) and src in self.known:
            self._style(self.styles[src])
            values = list(self.keep[src])
        else:
            self._style(self.template[key])
            values = [None] * self.width
        original = list(values)
        filled = []
        for name, value in (row.get("values") or {}).items():
            if name in EDITABLE and name in columns:
                index = columns[name] - 1
                if _editor_text(original[index]) != value:  # cells not changed keep exactly what they held
                    values[index] = _cell_value(name, value)
                    if values[index] is not None:
                        filled.append(columns[name])
        for c in range(1, self.width + 1):
            self.ws.cell(self.r, c).value = engine_outstanding._xl(values[c - 1])
        for c in filled:  # a yellow cell filled in the browser is no longer yellow
            cell = self.ws.cell(self.r, c)
            colour = cell.fill.fgColor.rgb if cell.fill and cell.fill.fill_type == "solid" else None
            if isinstance(colour, str) and colour.upper().endswith(YELLOW):
                cell.fill = PatternFill(fill_type=None)
        if "Age" in columns:
            age = values[columns["Age"] - 1]
            if src not in self.known or (isinstance(age, str) and age.startswith("=")):
                formula = f"=A{self.r}-{self.stmt}" if isinstance(age, str) and age.startswith("=A") else None
                self.ws.cell(self.r, columns["Age"]).value = formula or f"=E{self.r}-{self.stmt}"
        self.r += 1

    def subtotal(self, section, first: int) -> None:
        self._copy(section.sub_row)
        total = f"=SUM(F{first}:F{self.r - 1})" if self.r > first else 0
        self.ws.cell(self.r, section.columns.get("Amount", 6)).value = total

    def write(self, spec: dict[str, list[dict[str, Any]]]) -> None:
        cnr, dnr = self.cnr, self.dnr
        self.ws.delete_rows(cnr.header_row + 1, self.ws.max_row - cnr.header_row)
        first = self.r
        for row in spec.get("cnr", []):
            self.put(row, "cnr")
        self.subtotal(cnr, first)
        self.r += 1
        for k in range(cnr.sub_row + 1, dnr.header_row + 1):
            self._copy(k)
            self.r += 1
        first = self.r
        for row in spec.get("dnr", []):
            self.put(row, "dnr")
        self.subtotal(dnr, first)
        for k in range(dnr.sub_row + 1, self.last_old + 1):
            self.r += 1
            self._copy(k)
        for rr in range(self.r + 1, self.last_old + 1):
            self.ws.row_dimensions[rr].height = None


def write_edited(base: Path, target: Path, edited: dict[str, dict[str, list[dict[str, Any]]]]) -> Path:
    """Write the report from the browser editor: the base report's file (draft or earlier final) with each
    section's rows replaced by the edited list, laid out as the close writes the draft (row styles kept, new
    rows styled like the first row of their section, Age formulas and sub totals rewritten)."""
    wb = load_workbook(Path(base))
    for currency, ws in osfile.currency_tabs(wb).items():
        spec = edited.get(currency)
        if spec is None:
            continue
        cnr, dnr = osfile.find_section(ws, osfile.CNR), osfile.find_section(ws, osfile.DNR)
        if cnr is None or dnr is None:
            raise OutstandingFileError(f"The ({currency}) tab of the base report has no sections.")
        _TabWriter(ws, cnr, dnr).write(spec)
    target.parent.mkdir(parents=True, exist_ok=True)
    wb.save(target)
    return target
