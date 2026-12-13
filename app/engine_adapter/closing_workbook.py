"""Reading the engine's Closing workbook (run_close.py) into the database, like the result workbook:
the figures on the Close page are the figures in the file.

Sheets that list investors (the Commission pages) are stored without national ID numbers, addresses or
joint-holder details; the downloadable file is the engine's own.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

from app.engine_adapter.result_workbook import (
    ResultFileError,
    SheetRecord,
    _note_formats,
    _read_sections,
    _read_summary,
    _read_table,
    _row_record,
)

TABLE_SHEETS = {
    "Bank Credits (Final) - SGD": "final_bank_statement_sgd",
    "Bank Credits (Final) - USD": "final_bank_statement_usd",
    "Changes": "outstanding_changes",
    "CPF Listing": "final_cpf_listing",
    "Platform A Breakdown": "final_platform_a_breakdown",
    "Platform B Breakdown": "final_platform_b_breakdown",
}
SECTION_SHEETS = {"Platform A Settlement": "platform_a_settlement", "Late Payments": "closing_late"}
# Commission pages: their titles carry the month, e.g. "Broker A - Comms-Fees (Nov 2026)"
COMMISSION_PAGES = [
    ("BROKER A", "commission_broker_a"),
    ("PLATFORM B", "commission_platform_b"),
    ("BROKER C", "commission_broker_c"),
    ("BROKER D", "commission_broker_d"),
    ("", "commission_main"),
]
PRIVATE_COLUMNS = re.compile(r"national id|nric|passport|address|joint", re.I)
DIFFERENCE = re.compile(r"difference\s+(-?[\d,]+\.\d{2})")
DELETED = re.compile(r"Deleted automatically today:\s*(\d+)")


@dataclass
class Balance:
    currency: str
    text: str
    difference: Decimal | None
    balanced: bool


@dataclass
class ParsedClosing:
    sheets: dict[str, SheetRecord]
    balances: dict[str, Balance] = field(default_factory=dict)
    deleted: int = 0
    deleted_detail: str | None = None
    please_check: list[str] = field(default_factory=list)


def _commission_key(title: str) -> str:
    upper = title.upper()
    return next(key for prefix, key in COMMISSION_PAGES if upper.startswith(prefix))


def _read_commission(ws, key: str) -> SheetRecord:
    """A Commission page: header in the first row, the same 42 columns as the Broker Fee file."""
    rows = list(ws.iter_rows())
    header = [c.value for c in rows[0]] if rows else []
    while header and header[-1] is None:
        header.pop()
    keep = [i for i, h in enumerate(header) if h is None or not PRIVATE_COLUMNS.search(str(h))]
    sheet = SheetRecord(key=key, title=ws.title.strip(), columns=[str(header[i] or "") for i in keep], rows=[])
    for cells in rows[1:]:
        if not any(c.value is not None for c in cells):
            continue
        picked = tuple(cells[i] for i in keep if i < len(cells))
        sheet.rows.append(_row_record(picked, len(keep)))
        _note_formats(sheet, picked)
    return sheet


def _summary_facts(summary: SheetRecord, parsed: ParsedClosing) -> None:
    checking = False
    for row in summary.rows:
        first = str(row.values[0]) if row.values and row.values[0] is not None else ""
        second = str(row.values[1]) if len(row.values) > 1 and row.values[1] is not None else ""
        found = DELETED.search(first)
        if found:
            parsed.deleted = int(found.group(1))
            parsed.deleted_detail = second if second and second != "none" else None
        if first in {"SGD", "USD"} and "difference" in second:
            amount = DIFFERENCE.search(second)
            value = Decimal(amount.group(1).replace(",", "")) if amount else None
            parsed.balances[first] = Balance(first, second, value, value == Decimal("0.00"))
        if first == "Please check":
            checking = True
            continue
        if checking:
            if first:
                checking = False
            elif second:
                parsed.please_check.append(second)


def read_closing_workbook(path: str | Path) -> ParsedClosing:
    path = Path(path)
    try:
        wb = load_workbook(path, data_only=True)
    except Exception as exc:  # noqa: BLE001
        raise ResultFileError(f"{path.name} is not a readable Excel workbook.") from exc
    if "Summary" not in wb.sheetnames:
        raise ResultFileError(f"{path.name} is not a Closing file.")
    summary = _read_summary(wb["Summary"])
    summary.key = "closing_summary"
    if "Platform A Settlement" not in wb.sheetnames:
        title = str(wb["Summary"]["A2"].value or wb["Summary"]["A1"].value or "")
        raise ResultFileError(title or "The close did not finish: trades are not final.")
    parsed = ParsedClosing(sheets={summary.key: summary})
    _summary_facts(summary, parsed)
    for ws in wb.worksheets:
        title = ws.title.strip()
        if title in TABLE_SHEETS:
            parsed.sheets[TABLE_SHEETS[title]] = _read_table(ws, TABLE_SHEETS[title])
        elif title in SECTION_SHEETS:
            parsed.sheets[SECTION_SHEETS[title]] = _read_sections(ws, SECTION_SHEETS[title])
        elif "Comms-Fees" in title:
            key = _commission_key(title)
            parsed.sheets[key] = _read_commission(ws, key)
    return parsed
