"""Pre-run checks (US-09): the engine's start-up checks, shown before the run instead of during it.

The rules are the engine's own (engine/recon/checks.py): the P&R and Bank Statement checks stop the run; the
previous working day's Outstanding Report and the Fund Holiday coverage only stop Subscription, so
Redemption still runs and the result's Summary says why Subscription did not.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from flask import current_app

import app.engine_adapter  # noqa: F401  (makes the engine importable)
from app.engine_adapter.inputs import LABELS
from app.models import FileType, MappingKind, MappingVersion, Run
from app.services import inputs, storage
from app.services.inputs import FileUse
from recon import readers  # noqa: E402
from recon.workdays import previous_business_day  # noqa: E402

READY, CHECK, MISSING, NONE = "ready", "check", "missing", "none"
STATUS_LABELS = {READY: "Ready", CHECK: "To check", MISSING: "Missing", NONE: "Not provided"}
REQUIRED = {FileType.PNR, FileType.BANK_STATEMENT}
REFERENCE_LABELS = {
    MappingKind.DEALER_MAPPING: "Dealer Mapping",
    MappingKind.FUND_MATRIX: "Fund Matrix",
    MappingKind.FUND_HOLIDAY: "Fund Holiday",
}
# The engine needs holidays from this many days before the SD (checks.check_holiday_coverage)
HOLIDAY_LOOKBACK = timedelta(days=21)


@dataclass
class Row:
    key: str
    label: str
    status: str
    note: str = ""
    required: bool = False
    uses: list[FileUse] = field(default_factory=list)
    version: MappingVersion | None = None

    @property
    def status_label(self) -> str:
        return STATUS_LABELS[self.status]


@dataclass
class Checks:
    rows: list[Row]
    reference: list[Row]
    blockers: list[str]
    warnings: list[str]

    @property
    def ready(self) -> bool:
        return not self.blockers


def _fmt(d: date) -> str:
    return d.strftime("%d %b %Y")


@lru_cache(maxsize=8)
def _holidays(path: str, sha256: str) -> readers.Holidays:
    return readers.read_fund_holidays([Path(path)])


def holidays_of(version: MappingVersion | None) -> readers.Holidays | None:
    if version is None:
        return None
    f = version.input_file
    try:
        return _holidays(str(storage.resolve(f.stored_path)), f.sha256)
    except Exception:  # noqa: BLE001  (an unreadable file is reported by the row, not raised)
        return None


def _info(use: FileUse) -> dict[str, Any]:
    return use.file.parse_info or {}


def _pnr_row(run: Run, uses: list[FileUse], blockers: list[str], warnings: list[str]) -> Row:
    row = Row(FileType.PNR.value, LABELS[FileType.PNR], MISSING, required=True, uses=uses)
    if not uses:
        blockers.append("P&R record missing")
        return row
    info = _info(uses[0])
    counts = info.get("sd_counts") or {}
    sd = run.sd.isoformat()
    other = sum(n for sheet in counts.values() for d, n in sheet.items() if d != sd)
    red = sum((counts.get("Redemption") or {}).values())
    sub = sum((counts.get("Subscription") or {}).values())
    if other:
        row.status, row.note = CHECK, f"{other} trade(s) have another SD"
        blockers.append(f"P&R record: {row.note}")
    elif red == 0:
        row.status, row.note = CHECK, "No redemption trades"
        blockers.append("P&R record: no redemption trades")
    else:
        row.status, row.note = READY, info.get("summary", "")
        if sub == 0:
            warnings.append("No subscription trades: Subscription will not run.")
    return row


def _bank_statement_row(run: Run, uses: list[FileUse], blockers: list[str]) -> Row:
    row = Row(FileType.BANK_STATEMENT.value, LABELS[FileType.BANK_STATEMENT], MISSING, required=True, uses=uses)
    if not uses:
        blockers.append("Bank Statement report missing")
        return row
    info = _info(uses[0])
    dates = info.get("dates") or []
    if run.sd.isoformat() not in dates:
        last = date.fromisoformat(dates[-1]) if dates else None
        row.status = CHECK
        row.note = f"No data for {_fmt(run.sd)}" + (f"; the report ends on {_fmt(last)}" if last else "")
        blockers.append(f"Bank Statement report: {row.note}")
    else:
        row.status, row.note = READY, info.get("summary", "")
    return row


def _outstanding_row(run: Run, uses: list[FileUse], holidays: readers.Holidays | None, warnings: list[str]) -> Row:
    kind = FileType.PREV_OUTSTANDING
    row = Row(kind.value, LABELS[kind], MISSING, uses=uses)
    expected = previous_business_day(run.sd, holidays.public if holidays else set())
    if not uses:
        row.note = f"VD {_fmt(expected)} needed for Subscription"
        warnings.append("Previous Outstanding Report missing: Subscription will not run.")
        return row
    vd = uses[0].file.business_date
    if vd != expected:
        shown = _fmt(vd) if vd else "unknown"
        row.status, row.note = CHECK, f"VD {shown}; the previous working day is {_fmt(expected)}"
        warnings.append(f"Previous Outstanding Report is VD {shown}: Subscription will not run.")
    else:
        row.status, row.note = READY, f"VD {_fmt(vd)}"
    return row


MONTHLY = {FileType.PLATFORM_A, FileType.BROKER_FEE}


def _span(kind: FileType, dates: list[date]) -> str:
    if not dates:
        return ""
    first, last = min(dates), max(dates)
    if kind in MONTHLY:
        return f"{first:%b %Y}" if first == last else f"{first:%b} – {last:%b %Y}"
    return _fmt(first) if first == last else f"{first:%d %b} – {_fmt(last)}"


def _shared_row(kind: FileType, uses: list[FileUse]) -> Row:
    row = Row(kind.value, LABELS[kind], NONE, uses=uses)
    if uses:
        span = _span(kind, [u.file.business_date for u in uses if u.file.business_date])
        count = len(uses)
        row.status = READY
        row.note = f"{count} file{'s' if count != 1 else ''}" + (f" · {span}" if span else "")
    return row


def _reference_rows(
    run: Run,
    versions: dict[MappingKind, MappingVersion | None],
    pnr_uses: list[FileUse],
    holidays: readers.Holidays | None,
    blockers: list[str],
    warnings: list[str],
) -> list[Row]:
    rows = []
    for kind, label in REFERENCE_LABELS.items():
        version = versions.get(kind)
        row = Row(kind.value, label, MISSING, required=True, version=version)
        if version is None:
            row.note = "No active version: upload one on the Mapping page"
            blockers.append(f"{label}: no active version")
        else:
            row.status, row.note = READY, f"v{version.version_no} · {version.input_file.original_name}"
        rows.append(row)
    holiday_row = rows[-1]
    if versions.get(MappingKind.FUND_HOLIDAY) is not None:
        if holidays is None:
            holiday_row.status, holiday_row.note = CHECK, "The file cannot be read"
            blockers.append("Fund Holiday: the file cannot be read")
        else:
            first = run.sd - HOLIDAY_LOOKBACK
            earliest = ((_info(pnr_uses[0]).get("earliest_td") or {}).get("Subscription")) if pnr_uses else None
            if earliest:
                first = min(first, date.fromisoformat(earliest))
            missing = sorted(set(range(first.year, run.sd.year + 1)) - set(holidays.years))
            covered = ", ".join(str(y) for y in sorted(holidays.years))
            if missing:
                years = ", ".join(str(y) for y in missing)
                holiday_row.status = CHECK
                holiday_row.note = f"Does not cover {years}"
                warnings.append(f"Fund Holiday does not cover {years}: Subscription will not run.")
            else:
                holiday_row.note += f" · covers {covered}"
    return rows


def run_checks(run: Run) -> Checks:
    blockers: list[str] = []
    warnings: list[str] = []
    uses = inputs.files_for(run)
    versions = inputs.reference_versions()
    holidays = holidays_of(versions.get(MappingKind.FUND_HOLIDAY))
    rows = [
        _pnr_row(run, uses[FileType.PNR], blockers, warnings),
        _bank_statement_row(run, uses[FileType.BANK_STATEMENT], blockers),
        _outstanding_row(run, uses[FileType.PREV_OUTSTANDING], holidays, warnings),
    ]
    rows += [_shared_row(kind, uses[kind]) for kind in inputs.SHARED]
    reference = _reference_rows(run, versions, uses[FileType.PNR], holidays, blockers, warnings)
    if not Path(current_app.config["ENGINE_CONFIG"]).exists():
        blockers.append("Engine settings file not found")
    return Checks(rows=rows, reference=reference, blockers=blockers, warnings=warnings)
