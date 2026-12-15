"""Recognising an uploaded input file by its content (US-08), with the engine's own readers and file-name
patterns, so a file the web accepts is a file the engine can read.

identify() never trusts the file name alone: a P&R record is a workbook with Redemption and Subscription
sheets, a Bank Statement report has an "As of Date" header, and so on. Names are used where the engine itself
relies on them (the VD of an Outstanding Report, the export time of a transaction extract).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
from openpyxl import load_workbook

import app.engine_adapter  # noqa: F401  (makes the engine importable)
from app.models import FileType
from recon import readers  # noqa: E402
from recon.close import final as engine_final  # noqa: E402
from recon.ext import sources, tee  # noqa: E402
from recon.text_utils import clean_spaces  # noqa: E402

EXCEL = {".xlsx", ".xlsm", ".xls"}
ALLOWED = EXCEL | {".pdf"}

LABELS = {
    FileType.PNR: "P&R record",
    FileType.BANK_STATEMENT: "Bank Statement report",
    FileType.PREV_OUTSTANDING: "Previous Outstanding Report",
    FileType.TEE: "Transaction extract",
    FileType.PLATFORM_A: "Platform A breakdown",
    FileType.PLATFORM_B: "Platform B breakdown",
    FileType.CPF_LISTING: "CPF / SRS listing",
    FileType.REJECTION: "Rejection advice",
    FileType.BROKER_FEE: "Broker Fee Accumulation",
    FileType.DEALER_MAPPING: "Dealer Mapping",
    FileType.FUND_MATRIX: "Fund Matrix",
    FileType.FUND_HOLIDAY: "Fund Holiday",
}
REFERENCE = {FileType.DEALER_MAPPING, FileType.FUND_MATRIX, FileType.FUND_HOLIDAY}
MONTH_IN_NAME = re.compile(r"\b([A-Za-z]{3})[a-z]*\s+(\d{4})\b")
VD_IN_NAME = re.compile(r"VD\s*(\d{8})")
TD_IN_NAME = re.compile(r"TD\s*(\d{8})")
BROKER_FEE_NAME = re.compile(r"Broker\s*Fee\s*Accumulation\s*-\s*([A-Za-z]{3})", re.I)
TRADE_DATE_TEXT = re.compile(r"Trade\s*Date:\s*([0-9]{1,2}\s*\w+\s*\d{4})")
DAY_SHEET = re.compile(r"^\s*\d{1,2}\s+[A-Za-z]{3}\b")


class NotRecognised(ValueError):
    """The file is not one of the inputs, or cannot be read."""


@dataclass
class Identified:
    kind: FileType
    business_date: date | None
    summary: str
    info: dict[str, Any] = field(default_factory=dict)


def _iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def _fmt(d: date) -> str:
    return d.strftime("%d %b %Y")


def _count(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _month(year: int, abbrev: str) -> date | None:
    try:
        return datetime.strptime(f"1 {abbrev.title()} {year}", "%d %b %Y").date()
    except ValueError:
        return None


def _sheet_names(path: Path) -> list[str]:
    if path.suffix.lower() == ".xls":
        return [str(name) for name in pd.ExcelFile(path).sheet_names]
    wb = load_workbook(path, read_only=True)
    try:
        return list(wb.sheetnames)
    finally:
        wb.close()


def _first_rows_text(path: Path, rows: int = 20) -> set[str]:
    raw = pd.read_excel(path, header=None, nrows=rows)
    return {clean_spaces(v) for v in raw.to_numpy().ravel() if not pd.isna(v)}


# ------------------------------------------------------------------ each kind


def _pnr(path: Path) -> Identified:
    sheets = readers.read_pr_sheets(path, ["Redemption", "Subscription"])
    counts: dict[str, dict[str, int]] = {}
    earliest: dict[str, str | None] = {}
    for name, sheet in sheets.items():
        trades = sheet.trades
        counts[name] = {
            _iso(d) or "blank": int(n) for d, n in trades["Settlement Date"].value_counts(dropna=False).items()
        }
        tds = [d for d in trades["Trade Date"] if isinstance(d, date)]
        earliest[name] = _iso(min(tds)) if tds else None
    all_sds = [d for name in sheets for d in sheets[name].trades["Settlement Date"] if isinstance(d, date)]
    if not all_sds:
        raise NotRecognised("The P&R record has no trades.")
    sd = max(set(all_sds), key=all_sds.count)
    red, sub = (sum(counts[n].values()) for n in ("Redemption", "Subscription"))
    finals = {}
    for name, sheet in sheets.items():
        table, _ = engine_final.read_final(sheet, name)
        finals[name] = {
            str(int(row["excel_row"])): [row["Final Status"], row["Final Remarks"] or ""]
            for _, row in table.iterrows()
            if row["Final Status"]
        }
    return Identified(
        FileType.PNR,
        sd,
        f"SD {_fmt(sd)} · {red} redemptions · {sub} subscriptions",
        {
            "sd_counts": counts,
            "earliest_td": earliest,
            "trades": {"Redemption": red, "Subscription": sub},
            "finals": finals,
        },
    )


def _bank_statement(path: Path) -> Identified:
    data = readers.read_bank_statement(path)
    dates = sorted({d for d in data["As of Date"] if isinstance(d, date)})
    if not dates:
        raise NotRecognised("The Bank Statement report has no dated rows.")
    return Identified(
        FileType.BANK_STATEMENT,
        dates[-1],
        f"As of {_fmt(dates[0])} – {_fmt(dates[-1])}",
        {"dates": [d.isoformat() for d in dates], "rows": len(data)},
    )


def _outstanding(path: Path, vd: date) -> Identified:
    _sheet_names(path)  # opens the workbook: a damaged file is refused here, not during the run
    return Identified(FileType.PREV_OUTSTANDING, vd, f"VD {_fmt(vd)}", {"vd": vd.isoformat()})


def _tee(path: Path, exported: datetime) -> Identified | None:
    data = tee.read_tee_file(path)
    if data is None:
        return None  # a time stamp in the name but not an extract: try the other kinds
    return Identified(
        FileType.TEE,
        exported.date(),
        f"Exported {exported:%d %b %Y %H:%M} · {_count(len(data), 'row')}",
        {"exported": exported.isoformat(), "rows": len(data)},
    )


def _platform_b(path: Path, vd: date) -> Identified:
    lines, problems = sources._platform_b_file(path, vd)
    if problems and not lines:
        raise NotRecognised("The breakdown has no header row with TransDate.")
    summary = f"VD {_fmt(vd)} · {_count(len(lines), 'line')}"
    return Identified(FileType.PLATFORM_B, vd, summary, {"lines": len(lines)})


def _platform_a(path: Path, sheets: list[str]) -> Identified | None:
    match = MONTH_IN_NAME.search(path.stem)
    day_sheets = [s for s in sheets if DAY_SHEET.match(s)]
    if not match or not day_sheets:
        return None
    month = _month(int(match.group(2)), match.group(1))
    if month is None:
        return None
    return Identified(
        FileType.PLATFORM_A,
        month,
        f"{month:%b %Y} · {_count(len(day_sheets), 'day')} (last {day_sheets[-1].strip()})",
        {"month": month.isoformat(), "days": len(day_sheets), "last_sheet": day_sheets[-1].strip()},
    )


def _broker_fee(path: Path, run_sd: date | None) -> Identified:
    match = BROKER_FEE_NAME.search(path.stem)
    year = (run_sd or date.today()).year
    month = _month(year, match.group(1)) if match else None
    if month is not None and run_sd is not None and month.month > run_sd.month + 1:
        month = month.replace(year=year - 1)  # December's file seen in January
    label = f"{month:%b %Y}" if month else "month not in the file name"
    return Identified(FileType.BROKER_FEE, month, label, {"month": _iso(month)})


def _pdf(path: Path) -> Identified:
    text = sources._rejection_text(path)
    if text.startswith("ERROR"):
        raise NotRecognised("The PDF cannot be read.")
    if re.search(r"REJECTION\s*ADVICE", text, re.I):
        advices = len(re.findall(r"Transaction\s*Number:", text))
        found = TRADE_DATE_TEXT.search(text)
        td = pd.to_datetime(found.group(1), errors="coerce") if found else pd.NaT
        name_td = TD_IN_NAME.search(path.name)
        if pd.isna(td) and name_td:
            td = pd.to_datetime(name_td.group(1), format="%d%m%Y", errors="coerce")
        trade_date = None if pd.isna(td) else td.date()
        label = f"TD {_fmt(trade_date)}" if trade_date else "trade date not found"
        return Identified(
            FileType.REJECTION, trade_date, f"{label} · {_count(advices, 'advice')}", {"advices": advices}
        )
    rows, _, problems = sources.parse_listing_pdf(path)
    banks = sorted({str(r.get("bank")) for r in rows if r.get("bank")})
    if not banks:
        raise NotRecognised("The PDF is neither a CPF / SRS listing nor a rejection advice.")
    tds = sorted({d for d in (sources._dmy(r.get("td")) for r in rows) if isinstance(d, date)})
    last = tds[-1] if tds else None
    label = f"{', '.join(banks)} · TD {_fmt(last)}" if last else ", ".join(banks)
    return Identified(
        FileType.CPF_LISTING,
        last,
        f"{label} · {_count(len(rows), 'row')}",
        {"banks": banks, "tds": [d.isoformat() for d in tds], "rows": len(rows), "problems": problems[:5]},
    )


def _reference(sheets: list[str], fund_matrix_sheets: list[str]) -> FileType | None:
    if "Dealer_Master" in sheets:
        return FileType.DEALER_MAPPING
    if "Holiday_List" in sheets:
        return FileType.FUND_HOLIDAY
    if fund_matrix_sheets and set(fund_matrix_sheets) <= set(sheets):
        return FileType.FUND_MATRIX
    return None


def identify(
    path: Path, original_name: str, *, run_sd: date | None = None, fund_matrix_sheets: Sequence[str] = ()
) -> Identified:
    """Work out which input a file is. Raises NotRecognised with a short reason."""
    path = Path(path)
    name = Path(original_name).name
    suffix = Path(name).suffix.lower()
    if suffix not in ALLOWED:
        raise NotRecognised("Only Excel (.xlsx, .xls) and PDF files are accepted.")
    try:
        if suffix == ".pdf":
            return _pdf(path)

        sheets = _sheet_names(path)
        reference = _reference(sheets, list(fund_matrix_sheets))
        if reference is not None:
            return Identified(reference, None, LABELS[reference])
        if {"Redemption", "Subscription"} <= set(sheets):
            return _pnr(path)
        outstanding = readers.OUTSTANDING_NAME.search(name)
        if outstanding:
            vd = datetime.strptime(outstanding.group(1), "%d%m%Y").date()
            return _outstanding(path, vd)
        if BROKER_FEE_NAME.search(name):
            return _broker_fee(Path(name), run_sd)
        exported = tee.snapshot_time(Path(name))
        found = _tee(path, exported) if exported is not None else None
        if found is not None:
            return found
        vd_match = VD_IN_NAME.search(name)
        if vd_match:
            vd = datetime.strptime(vd_match.group(1), "%Y%m%d").date()
            return _platform_b(path, vd)
        found = _platform_a(Path(name), sheets)
        if found is not None:
            return found
        if "As of Date" in _first_rows_text(path):
            return _bank_statement(path)
    except NotRecognised:
        raise
    except Exception as err:  # noqa: BLE001  (any reader error means the engine could not use the file)
        raise NotRecognised(f"The file cannot be read ({type(err).__name__}).") from err
    raise NotRecognised("This file is not one of the inputs.")
