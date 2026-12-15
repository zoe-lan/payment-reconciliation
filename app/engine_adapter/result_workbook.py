"""Reads the engine's result workbook ("Recon Result - SD dd Mmm yyyy.xlsx") into plain records.

No database access here: the records are written to the database by app.services.results.
Trades and match groups become typed records; the source sheets (Bank Statement credits, listings, breakdowns,
late payments) are kept row by row with their colours, exactly as they appear in Excel (ADR-006).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.cell import Cell

HEADER_FILL = "1F3864"
TRADE_SHEETS = {"Redemption": "RED", "Subscription": "SUB"}
GROUP_SHEETS = {"Redemption - Groups": "RED", "Subscription - Groups": "SUB"}
# Result-file sheet name -> key used in the database and in URLs
SOURCE_SHEETS = {
    "Bank Credits - SGD": "bank_credits_sgd",
    "Bank Credits - USD": "bank_credits_usd",
    "CPF Listing": "cpf_listing",
    "Platform A Breakdown": "platform_a_breakdown",
    "Platform B Breakdown": "platform_b_breakdown",
}
SECTION_SHEETS = {"Late Payments": "late_payments"}
GROUP_DISPLAY_KEYS = {"RED": "redemption_groups", "SUB": "subscription_groups"}
SUMMARY_KEY = "summary"

CENT = Decimal("0.01")
NO_GROUP = {"", "—", "-"}


class ResultFileError(ValueError):
    """The workbook is not an engine result file, or a required sheet or column is missing."""


@dataclass
class CheckRecord:
    name: str
    expected: str | None
    actual: str | None
    result: str  # pass / fail / skip


@dataclass
class GroupRecord:
    side: str
    group_key: str
    status: str
    reason_code: str | None
    bank_ref: str | None
    total: Decimal | None
    checks: list[CheckRecord] = field(default_factory=list)


@dataclass
class TradeRecord:
    side: str
    pr_row: int
    trans_number: str
    dealer_account: str | None
    dealer_name: str | None
    fund: str | None
    td: date | None
    sd: date | None
    currency: str | None
    gross: Decimal | None
    net: Decimal | None
    program_status: str
    reason_code: str | None
    reason: str | None
    remarks: str | None
    suggested_refs: list[str] | None
    pr_status: str | None
    group_key: str | None


@dataclass
class SheetRow:
    values: list[Any]
    colour: str | None = None  # fill of the first cell, e.g. "FFFF00"
    fill_row: bool = False  # True when the whole row carries the fill
    section: int | None = None  # index into SheetRecord.sections (sheets with several tables)


@dataclass
class SheetRecord:
    key: str
    title: str
    columns: list[str]
    rows: list[SheetRow]
    note: str | None = None
    money_columns: list[str] = field(default_factory=list)
    date_columns: list[str] = field(default_factory=list)
    sections: list[dict[str, Any]] = field(default_factory=list)

    def meta(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "columns": self.columns,
            "note": self.note,
            "money_columns": self.money_columns,
            "date_columns": self.date_columns,
            "sections": self.sections,
        }


@dataclass
class ParsedResult:
    sd: date
    trades: list[TradeRecord]
    groups: list[GroupRecord]
    sheets: dict[str, SheetRecord]


# ---------------------------------------------------------------- value helpers


def _fill(cell: Cell) -> str | None:
    """Solid fill colour of a cell as six hex digits, or None (no fill, theme or indexed colour)."""
    fill = cell.fill
    if fill is None or fill.fill_type != "solid" or fill.fgColor is None or fill.fgColor.type != "rgb":
        return None
    rgb = fill.fgColor.rgb
    return rgb[-6:].upper() if isinstance(rgb, str) and len(rgb) >= 6 else None


def json_value(value: Any) -> Any:
    """A cell value as stored in JSON: dates as ISO text, numbers and text unchanged."""
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == datetime.min.time() else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value != value:  # NaN
        return None
    if isinstance(value, (int, float, str)) or value is None:
        return value
    return str(value)


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _money(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return Decimal(str(round(number, 2))).quantize(CENT, rounding=ROUND_HALF_UP)


def _date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d %b %Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text[:11].strip(), fmt).date()
        except ValueError:
            continue
    return None


def _trans_number(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _fmt_money(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:,.2f}"


def _fmt_date(value: Any) -> str | None:
    d = _date(value)
    return d.strftime("%d %b %Y") if d else _text(value)


# ---------------------------------------------------------------- trades and groups


def _header_index(rows: list[tuple], marker: str, sheet: str) -> int:
    for i, row in enumerate(rows[:10]):
        if row and marker in row:
            return i
    raise ResultFileError(f"Sheet '{sheet}' has no '{marker}' column.")


def _read_trades(ws, side: str) -> list[TradeRecord]:
    rows = list(ws.iter_rows(values_only=True))
    h = _header_index(rows, "Trans Number", ws.title)
    col = {name: i for i, name in enumerate(rows[h]) if name}
    for required in ("Status", "Trans Number", "Net Amount"):
        if required not in col:
            raise ResultFileError(f"Sheet '{ws.title}' has no '{required}' column.")

    def get(row: tuple, name: str) -> Any:
        i = col.get(name)
        return row[i] if i is not None and i < len(row) else None

    trades = []
    for offset, row in enumerate(rows[h + 1 :], start=h + 2):
        trans_number = _trans_number(get(row, "Trans Number"))
        if trans_number is None:
            continue
        group = _text(get(row, "Group ID"))
        refs = _text(get(row, "Suggested Bank Ref"))
        trades.append(
            TradeRecord(
                side=side,
                pr_row=offset,
                trans_number=trans_number,
                dealer_account=_text(get(row, "Dealer Account Number")),
                dealer_name=_text(get(row, "Dealer Name")),
                fund=_text(get(row, "Fund")),
                td=_date(get(row, "Trade Date")),
                sd=_date(get(row, "Settlement Date")),
                currency=_text(get(row, "Currency")),
                gross=_money(get(row, "Gross Amount")),
                net=_money(get(row, "Net Amount")),
                program_status=_text(get(row, "Status")) or "",
                reason_code=_text(get(row, "Reason Code")),
                reason=_text(get(row, "Reason")),
                remarks=_text(get(row, "Remarks (Net amount)")),
                suggested_refs=[r.strip() for r in refs.split("/") if r.strip()] if refs else None,
                pr_status=_text(get(row, "P&R Status")),
                group_key=None if group is None or group in NO_GROUP else group,
            )
        )
    return trades


_PAYER = re.compile(r"Payer:\s*([^|]+)")


def derive_checks(side: str, g: dict[str, Any]) -> list[CheckRecord]:
    """Evidence shown in the match detail (US-04). Values come from the group row; the pass / fail
    result follows the engine's own verdict (status and reason code), it is not recalculated here."""
    status = _text(g.get("Status")) or ""
    code = _text(g.get("Reason Code")) or ""
    reason = _text(g.get("Reason")) or ""
    total = _money(g.get("Group Net Total"))
    cash = _money(g.get("Bank Statement Amount"))
    found = cash is not None
    checks = [
        CheckRecord(
            "Amount",
            _fmt_money(total),
            _fmt_money(cash),
            "pass" if found and cash == total else "fail",
        )
    ]
    name_failed = status == "Name Mismatch" or code == "Mapping Missing"
    if status == "Matched - Pending Review":
        # Redemption: an individual's name that differs slightly; Subscription: when the payer is in doubt
        name_failed = side == "RED" or "payer" in reason.lower()
    name_result = "skip" if not found else ("fail" if name_failed else "pass")
    if side == "RED":
        keyword = _text(g.get("Mapping Keyword"))
        if keyword == "(none)":
            keyword = "Not in Dealer Mapping"
        checks.append(
            CheckRecord("Beneficiary", keyword, _text(g.get("Bank Statement Beneficiary (BNF)")), name_result)
        )
        return checks

    match = _PAYER.search(_text(g.get("Rule")) or "")
    if match:
        checks.append(CheckRecord("Payer", match.group(1).strip(), _text(g.get("Payer (ORG)")), name_result))
    arrival = _text(g.get("Expected Arrival"))
    if arrival:
        checks.append(
            CheckRecord("Arrival", arrival, _fmt_date(g.get("Bank Statement As of Date")), "pass" if found else "skip")
        )
    outstanding = _text(g.get("Outstanding Check"))
    if outstanding:
        checks.append(
            CheckRecord(
                "Previous Outstanding",
                None,
                outstanding,
                "fail" if "advance payment –" in reason else "pass",
            )
        )
    return checks


def _read_groups(ws, side: str) -> tuple[list[GroupRecord], SheetRecord]:
    sheet = _read_table(ws, GROUP_DISPLAY_KEYS[side])
    groups = []
    for row in sheet.rows:
        g = dict(zip(sheet.columns, row.values, strict=False))
        key = _text(g.get("Group ID"))
        if key is None or key in NO_GROUP:
            continue
        groups.append(
            GroupRecord(
                side=side,
                group_key=key,
                status=_text(g.get("Status")) or "",
                reason_code=_text(g.get("Reason Code")),
                bank_ref=_text(g.get("Remarks (Net amount)")),
                total=_money(g.get("Group Net Total")),
                checks=derive_checks(side, g),
            )
        )
    return groups, sheet


# ---------------------------------------------------------------- display sheets


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_money_format(fmt: str | None) -> bool:
    return fmt is not None and "0.00" in fmt


def _row_record(cells: tuple[Cell, ...], width: int) -> SheetRow:
    values = [json_value(c.value) for c in cells[:width]]
    values += [None] * (width - len(values))
    first = _fill(cells[0]) if cells else None
    whole = first is not None and width > 1 and all(_fill(c) == first for c in cells[:width])
    return SheetRow(values=values, colour=first, fill_row=whole)


def _note_formats(sheet: SheetRecord, cells: tuple[Cell, ...]) -> None:
    for name, cell in zip(sheet.columns, cells, strict=False):
        if cell.value is None:
            continue
        if _is_number(cell.value) and _is_money_format(cell.number_format):
            if name not in sheet.money_columns:
                sheet.money_columns.append(name)
        elif isinstance(cell.value, (datetime, date)) and name not in sheet.date_columns:
            sheet.date_columns.append(name)


def _read_table(ws, key: str) -> SheetRecord:
    """One table: optional note rows, a header row (navy first cell), then data rows."""
    rows = list(ws.iter_rows())
    header_at = next((i for i, r in enumerate(rows) if r and _fill(r[0]) == HEADER_FILL), None)
    if header_at is None:
        raise ResultFileError(f"Sheet '{ws.title}' has no header row.")
    header = [c.value for c in rows[header_at]]
    while header and header[-1] is None:
        header.pop()
    columns = [str(h) if h is not None else "" for h in header]
    note = " ".join(str(c.value) for r in rows[:header_at] for c in r if c.value is not None) or None
    sheet = SheetRecord(key=key, title=ws.title, columns=columns, rows=[], note=note)
    for cells in rows[header_at + 1 :]:
        if not any(c.value is not None for c in cells):
            continue
        sheet.rows.append(_row_record(cells, len(columns)))
        _note_formats(sheet, cells)
    return sheet


def _read_sections(ws, key: str) -> SheetRecord:
    """Several tables on one sheet, each with a title row above its header (Late Payments)."""
    sheet = SheetRecord(key=key, title=ws.title, columns=[], rows=[])
    pending_title: str | None = None
    current: int | None = None
    for cells in ws.iter_rows():
        values = [c.value for c in cells]
        if not any(v is not None for v in values):
            current = None
            continue
        if _fill(cells[0]) == HEADER_FILL:
            columns = [str(v) for v in values]
            while columns and columns[-1] == "None":
                columns.pop()
            sheet.sections.append({"title": pending_title, "columns": columns, "money_columns": []})
            current = len(sheet.sections) - 1
            pending_title = None
            continue
        if current is None:
            pending_title = str(next(v for v in values if v is not None))
            continue
        if values[0] == "none" and not any(v is not None for v in values[1:]):
            continue
        section = sheet.sections[current]
        row = _row_record(cells, len(section["columns"]))
        row.section = current
        sheet.rows.append(row)
        for name, cell in zip(section["columns"], cells, strict=False):
            money = _is_number(cell.value) and _is_money_format(cell.number_format)
            if money and name not in section["money_columns"]:
                section["money_columns"].append(name)
    return sheet


def _read_summary(ws) -> SheetRecord:
    sheet = SheetRecord(key=SUMMARY_KEY, title=ws.title, columns=[], rows=[])
    for cells in ws.iter_rows():
        values = [json_value(c.value) for c in cells]
        while values and values[-1] is None:
            values.pop()
        if values:
            sheet.rows.append(SheetRow(values=values, colour=_fill(cells[0])))
    return sheet


_SD_IN_TITLE = re.compile(r"SD (\d{1,2} \w{3} \d{4})")


def _settlement_date(path: Path, wb) -> date:
    for text in [path.name] + [str(c.value) for c in wb["Summary"]["A"][:3] if c.value]:
        match = _SD_IN_TITLE.search(text) or re.search(r"Settlement Date: (\d{1,2} \w{3} \d{4})", text)
        if match:
            return datetime.strptime(match.group(1), "%d %b %Y").date()
    raise ResultFileError("The settlement date could not be read from the result file.")


def read_result_workbook(path: str | Path) -> ParsedResult:
    path = Path(path)
    try:
        wb = load_workbook(path, data_only=True)
    except Exception as exc:  # noqa: BLE001  (corrupt or not an Excel file)
        raise ResultFileError(f"{path.name} is not a readable Excel workbook.") from exc
    missing = [name for name in ("Summary", *TRADE_SHEETS, *GROUP_SHEETS) if name not in wb.sheetnames]
    if missing:
        raise ResultFileError(f"{path.name} is not a result file (missing: {', '.join(missing)}).")

    trades: list[TradeRecord] = []
    for name, side in TRADE_SHEETS.items():
        trades += _read_trades(wb[name], side)
    groups: list[GroupRecord] = []
    sheets: dict[str, SheetRecord] = {SUMMARY_KEY: _read_summary(wb["Summary"])}
    for name, side in GROUP_SHEETS.items():
        side_groups, display = _read_groups(wb[name], side)
        groups += side_groups
        sheets[display.key] = display
    for name, key in SOURCE_SHEETS.items():
        if name in wb.sheetnames:
            sheets[key] = _read_table(wb[name], key)
    for name, key in SECTION_SHEETS.items():
        if name in wb.sheetnames:
            sheets[key] = _read_sections(wb[name], key)
    return ParsedResult(sd=_settlement_date(path, wb), trades=trades, groups=groups, sheets=sheets)
