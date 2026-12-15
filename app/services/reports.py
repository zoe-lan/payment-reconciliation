"""Reports (5.6, US-34–US-37): CNR and DNR trades, matching trend, dealer exceptions and control figures.

Everything is read from what the system already keeps: the Outstanding Report of each SD (official, or the
latest final), the current matching result of each SD, the late payments sheet, the decisions and the audit
trail. Each report covers the SDs in a date range and can be exported as CSV.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

import app.engine_adapter  # noqa: F401  (makes the engine importable)
from app.engine_adapter import outstanding_file
from app.extensions import db
from app.models import (
    AuditLog,
    EngineRun,
    MappingKind,
    OutstandingKind,
    OutstandingVersion,
    Run,
    RunStatus,
    TradeResult,
)
from app.services import decisions, mapping, outstanding, prerun, results
from recon.workdays import business_days_between  # noqa: E402

MANUAL_ACTIONS = ("final_decision_changed", "late_payment_decided")
PRESETS = [("20", "Last 20 days"), ("30", "Last 30 days"), ("90", "Last 90 days")]
DEFAULT_PRESET = "20"
ZERO = Decimal("0.00")
CNR, DNR = "CNR", "DNR"
# Rows of the Outstanding Report that stand for one trade
CNR_DESCRIPTION = re.compile(r"\bTR\s*(\d{6,8})\b", re.I)
DNR_DESCRIPTION = re.compile(r"Payment for Trade ref\s*(\d{6,8})\s*withheld", re.I)
REJECTION = re.compile(r"rejection", re.I)
# Exceptions in the trend tooltip: program results grouped as the team talks about them
RESULT_GROUPS = [
    ("Unmatched", ("Unmatched",)),
    ("Name Mismatch", ("Name Mismatch",)),
    ("Pending Review", ("Matched - Pending Review",)),
    ("Manual", ("Manual", "Manual - CPF/SRS", "Manual - Breakdown Dealer")),
    ("Credit Not Received", ("Credit Not Received",)),
    ("Rejected", ("Rejected",)),
]


@dataclass
class Period:
    start: date | None
    end: date | None
    preset: str = ""

    @property
    def label(self) -> str:
        if self.start and self.end:
            return f"{self.start:%d %b %Y} – {self.end:%d %b %Y}"
        if self.start:
            return f"From {self.start:%d %b %Y}"
        if self.end:
            return f"Until {self.end:%d %b %Y}"
        return "All SDs"


def period(start: str | None, end: str | None, preset: str | None, today: date) -> Period:
    """The date range picked on the page: a preset, or SD from / to."""

    def parse(text: str | None) -> date | None:
        try:
            return date.fromisoformat(text or "")
        except ValueError:
            return None

    first, last = parse(start), parse(end)
    if preset not in dict(PRESETS) and (first or last):
        if first and last and first > last:
            first, last = last, first
        return Period(first, last)
    days = int(preset if preset in dict(PRESETS) else DEFAULT_PRESET)
    return Period(today - timedelta(days=days - 1), today, str(days))


def preset_end(today: date) -> date:
    """Where the presets end: the latest SD on or before today, so "Last 20 days" counts back from the latest
    work, also in a system opened some time after its last SD (the demo); today when there is no SD yet."""
    latest = db.session.scalar(select(func.max(Run.sd)).where(Run.sd <= today))
    return latest or today


def runs_in(p: Period) -> list[Run]:
    stmt = select(Run).order_by(Run.sd)
    if p.start:
        stmt = stmt.where(Run.sd >= p.start)
    if p.end:
        stmt = stmt.where(Run.sd <= p.end)
    return list(db.session.scalars(stmt))


# ---------------------------------------------------------------- US-34 CNR and DNR trades


@dataclass
class TradeDelay:
    """A subscription whose money had not come (CNR) or a redemption whose payment was held back (DNR), as the
    Outstanding Report carries it."""

    kind: str
    trans_number: str
    currency: str
    fund: str
    amount: Decimal
    td: date | None
    sd: date | None
    comments: str
    dealer: str = ""
    dealer_name: str = ""
    resolved_on: date | None = None  # the SD of the first report without it
    days_late: int | None = None  # business days from the trade's SD to the report's SD (or to resolved_on)


@dataclass
class Delays:
    report_run: Run | None = None
    report: OutstandingVersion | None = None
    open: list[TradeDelay] = field(default_factory=list)
    resolved: list[TradeDelay] = field(default_factory=list)

    @property
    def source(self) -> str:
        if self.report is None:
            return ""
        return "Official" if self.report.kind == OutstandingKind.OFFICIAL.value else "Final"

    def count(self, kind: str) -> int:
        return sum(1 for d in self.open if d.kind == kind)

    @property
    def longest(self) -> int | None:
        days = [d.days_late for d in self.open if d.days_late is not None]
        return max(days) if days else None

    @property
    def average_resolved(self) -> float | None:
        days = [d.days_late for d in self.resolved if d.days_late is not None]
        return round(statistics.mean(days), 1) if days else None


def _report_of(run: Run) -> OutstandingVersion | None:
    """The SD's Outstanding Report: the official one once locked, otherwise the latest final of the current
    close."""
    if run.status == RunStatus.LOCKED.value:
        found = outstanding.versions(run, OutstandingKind.OFFICIAL)
        if found:
            return found[0]
    latest = outstanding.latest_final(run)
    if latest is not None and outstanding.is_current(latest, run):
        return latest
    return None


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


@lru_cache(maxsize=64)
def _trade_rows(path: str) -> tuple[TradeDelay, ...]:
    """The CNR and DNR trades of one Outstanding Report file (files are stored by content, so the path is a
    safe cache key)."""
    report = outstanding_file.read(Path(path))
    found = []
    for row in report.rows:
        values = row.values
        description = str(values.get("Description") or "")
        if row.section == outstanding_file.SECTIONS[0]:
            if REJECTION.search(description):
                continue
            number = str(values.get("Transaction Nb") or "").strip()
            match = CNR_DESCRIPTION.search(description)
            trans_number = match.group(1) if match else number if number.isdigit() else ""
            kind = CNR
        else:
            match = DNR_DESCRIPTION.search(description)
            trans_number, kind = (match.group(1) if match else ""), DNR
        if not trans_number:
            continue
        found.append(
            TradeDelay(
                kind=kind,
                trans_number=trans_number,
                currency=row.currency,
                fund=str(values.get("Fund") or ""),
                amount=abs(row.amount),
                td=_date(values.get("TD")),
                sd=_date(values.get("SD")) or _date(values.get("Post Date")),
                comments=str(values.get("Comments") or ""),
            )
        )
    return tuple(found)


def _trades_of(version: OutstandingVersion) -> dict[tuple[str, str], TradeDelay]:
    located = outstanding.file_of(version)
    if located is None:
        return {}
    path, _ = located
    try:
        rows = _trade_rows(str(path))
    except outstanding_file.OutstandingFileError:
        return {}
    return {(d.kind, d.trans_number): d for d in rows}


def _public_holidays() -> set[date]:
    found = prerun.holidays_of(mapping.active_version(MappingKind.FUND_HOLIDAY))
    return set(found.public) if found else set()


def _late(sd: date | None, until: date, holidays: set[date]) -> int | None:
    if sd is None:
        return None
    return max(int(business_days_between(sd, until, holidays)), 0)


def _copy(d: TradeDelay, **changes: Any) -> TradeDelay:
    return TradeDelay(**{**d.__dict__, **changes})


def delays(p: Period) -> Delays:
    """US-34: every CNR and DNR trade — open on the last report of the range, or resolved within the range —
    with its SD and how many business days late it is (or was when it left the report)."""
    in_range = [(r, v) for r in runs_in(p) if (v := _report_of(r)) is not None]
    if not in_range:
        return Delays()
    before = None
    if p.start:
        for run in db.session.scalars(select(Run).where(Run.sd < p.start).order_by(Run.sd.desc())):
            version = _report_of(run)
            if version is not None:
                before = (run, version)
                break
    holidays = _public_holidays()
    chain = ([before] if before else []) + in_range
    reports = [(run.sd, _trades_of(version)) for run, version in chain]
    resolved = []
    for (_, earlier), (sd, later) in zip(reports, reports[1:], strict=False):
        for key, d in earlier.items():
            if key not in later:
                resolved.append(_copy(d, resolved_on=sd, days_late=_late(d.sd, sd, holidays)))
    last_run, last_version = in_range[-1]
    open_ = [_copy(d, days_late=_late(d.sd, last_run.sd, holidays)) for d in reports[-1][1].values()]
    _add_dealers(open_ + resolved)
    open_.sort(key=lambda d: (-(d.days_late or 0), d.kind, d.trans_number))
    resolved.sort(key=lambda d: (d.resolved_on, d.kind, d.trans_number), reverse=True)
    return Delays(last_run, last_version, open_, resolved)


def _add_dealers(items: list[TradeDelay]) -> None:
    numbers = {d.trans_number for d in items}
    if not numbers:
        return
    dealer_of: dict[str, tuple[str, str]] = {}
    stmt = (
        select(TradeResult.trans_number, TradeResult.dealer_account, TradeResult.dealer_name)
        .where(TradeResult.trans_number.in_(numbers))
        .order_by(TradeResult.id)
    )
    for trans_number, account, name in db.session.execute(stmt):
        dealer_of[trans_number] = ((account or "").strip(), (name or "").strip())  # the latest result wins
    for d in items:
        d.dealer, d.dealer_name = dealer_of.get(d.trans_number, ("", ""))


# ---------------------------------------------------------------- US-35 matching rate and exceptions


@dataclass
class TrendPoint:
    run: Run
    trades: int
    reconciled: int
    rate: float | None
    exceptions: int
    late: int
    sgd_difference: Decimal | None
    usd_difference: Decimal | None
    by_result: dict[str, int] = field(default_factory=dict)


def _grouped(by_status: dict[str, int]) -> dict[str, int]:
    found: dict[str, int] = {}
    named = {s for _, statuses in RESULT_GROUPS for s in statuses}
    for label, statuses in RESULT_GROUPS:
        found[label] = sum(by_status.get(s, 0) for s in statuses)
    found["Other"] = sum(n for s, n in by_status.items() if s not in named and s != results.RECONCILED)
    return {label: n for label, n in found.items() if n}


def trend(p: Period) -> list[TrendPoint]:
    """US-35: per SD with a matching result, the auto-match rate, the exceptions (program result other than
    Reconciled) by result, late payments found, and the balance differences of the close."""
    runs = runs_in(p)
    figures = results.figures_for(runs)
    points = []
    for run in runs:
        f = figures[run.id]
        if not f.total:
            continue
        engine_run = db.session.get(EngineRun, f.engine_run_id)
        late = sum(1 for i in decisions.late_items(run, engine_run) if i.kind == "late")
        points.append(
            TrendPoint(
                run=run,
                trades=f.total,
                reconciled=f.reconciled,
                rate=f.auto_match_rate,
                exceptions=f.total - f.reconciled,
                late=late,
                sgd_difference=run.sgd_difference,
                usd_difference=run.usd_difference,
                by_result=_grouped(f.by_status),
            )
        )
    return points


# ---------------------------------------------------------------- US-36 dealer exceptions


@dataclass
class DealerRow:
    account: str
    name: str
    trades: int = 0
    exceptions: int = 0
    late: int = 0
    by_status: Counter[str] = field(default_factory=Counter)
    delayed: list[int] = field(default_factory=list)  # business days late of its CNR / DNR trades

    @property
    def total(self) -> int:
        return self.exceptions + self.late

    @property
    def average_late(self) -> float | None:
        return round(statistics.mean(self.delayed), 1) if self.delayed else None

    @property
    def share(self) -> float | None:
        return round(100 * self.exceptions / self.trades, 1) if self.trades else None


def dealers(p: Period, found_delays: Delays | None = None) -> list[DealerRow]:
    """US-36: per dealer, the trades the program did not reconcile, the late payments and how late its CNR and
    DNR trades are, most exceptions first."""
    runs = runs_in(p)
    match_ids = results._current_match_ids([r.id for r in runs])
    rows: dict[str, DealerRow] = {}

    def row_for(account: str | None, name: str | None) -> DealerRow:
        key = (account or "").strip() or "(no dealer)"
        if key not in rows:
            rows[key] = DealerRow(key, (name or "").strip())
        elif name and not rows[key].name:
            rows[key].name = name.strip()
        return rows[key]

    if match_ids:
        stmt = (
            select(
                TradeResult.dealer_account,
                TradeResult.dealer_name,
                TradeResult.program_status,
                func.count(TradeResult.id),
            )
            .where(TradeResult.engine_run_id.in_(list(match_ids.values())))
            .group_by(TradeResult.dealer_account, TradeResult.dealer_name, TradeResult.program_status)
        )
        for account, name, status, count in db.session.execute(stmt):
            row = row_for(account, name)
            row.trades += count
            if status != results.RECONCILED:
                row.exceptions += count
                row.by_status[status] += count

    by_id = {r.id: r for r in runs}
    late_trs: list[str] = []
    for run_id, engine_run_id in match_ids.items():
        for item in decisions.late_items(by_id[run_id], db.session.get(EngineRun, engine_run_id)):
            if item.kind == "late" and item.trs:
                late_trs.append(item.trs[0])
    if late_trs:
        dealer_of = {}
        dealer_stmt = (
            select(TradeResult.trans_number, TradeResult.dealer_account, TradeResult.dealer_name)
            .where(TradeResult.trans_number.in_(set(late_trs)))
            .order_by(TradeResult.id)
        )
        for trans_number, account, name in db.session.execute(dealer_stmt):
            dealer_of[trans_number] = (account, name)  # the latest result wins
        for tr in late_trs:
            row_for(*dealer_of.get(tr, (None, None))).late += 1
    found_delays = found_delays if found_delays is not None else delays(p)
    for d in found_delays.open + found_delays.resolved:
        if d.days_late is not None:
            row_for(d.dealer, d.dealer_name).delayed.append(d.days_late)
    found = [r for r in rows.values() if r.total or r.delayed]
    return sorted(found, key=lambda r: (-r.total, -r.exceptions, r.account))


# ---------------------------------------------------------------- US-37 control figures


@dataclass
class ControlRow:
    run: Run
    manual_changes: int
    overrides: int
    returns: int
    outstanding_changes: int | None
    started_at: datetime | None

    @property
    def hours_to_lock(self) -> float | None:
        if self.started_at is None or self.run.locked_at is None:
            return None
        return round((self.run.locked_at - self.started_at).total_seconds() / 3600, 1)


@dataclass
class Controls:
    rows: list[ControlRow]

    @property
    def manual_changes(self) -> int:
        return sum(r.manual_changes for r in self.rows)

    @property
    def overrides(self) -> int:
        return sum(r.overrides for r in self.rows)

    @property
    def returns(self) -> int:
        return sum(r.returns for r in self.rows)

    @property
    def locked(self) -> int:
        return sum(1 for r in self.rows if r.run.locked_at is not None)

    @property
    def median_hours(self) -> float | None:
        hours = [r.hours_to_lock for r in self.rows if r.hours_to_lock is not None]
        return round(statistics.median(hours), 1) if hours else None


def controls(p: Period) -> Controls:
    """US-37: per SD, the final statuses and late payments decided by hand, the overrides (a final the
    program or the P&R record already gave, changed by hand), the returns by the checker, the changes from
    the Outstanding draft, and the hours from the first matching to the lock."""
    runs = runs_in(p)
    ids = [r.id for r in runs]
    manual: Counter[int] = Counter()
    overrides: Counter[int] = Counter()
    returns: Counter[int] = Counter()
    started: dict[int, datetime] = {}
    if ids:
        for run_id, action, after, at in db.session.execute(
            select(AuditLog.run_id, AuditLog.action, AuditLog.after, AuditLog.at)
            .where(AuditLog.run_id.in_(ids))
            .order_by(AuditLog.id)
        ):
            if action in MANUAL_ACTIONS:
                manual[run_id] += 1
                if action == "final_decision_changed" and (after or {}).get("override"):
                    overrides[run_id] += 1
            elif action == "run_return":
                returns[run_id] += 1
            elif action == "matching_requested" and run_id not in started:
                started[run_id] = at
    rows = []
    for run in runs:
        version = outstanding.latest_final(run)  # the official report is a copy of it, with no differences
        rows.append(
            ControlRow(
                run=run,
                manual_changes=manual[run.id],
                overrides=overrides[run.id],
                returns=returns[run.id],
                outstanding_changes=len(version.diffs) if version is not None else None,
                started_at=started.get(run.id),
            )
        )
    return Controls(rows)


# ---------------------------------------------------------------- CSV and chart data


def _money(value: Decimal | None) -> str:
    return "" if value is None else f"{value:.2f}"


def _local(value: datetime | None, zone: ZoneInfo) -> str:
    return value.replace(tzinfo=UTC).astimezone(zone).strftime("%Y-%m-%d %H:%M") if value else ""


def csv_rows(name: str, p: Period, zone: ZoneInfo) -> tuple[list[str], list[list[Any]]] | None:
    if name == "cnr-dnr":
        found = delays(p)
        header = ["Status", "Type", "Transaction Nb", "Dealer", "Dealer name", "Fund", "Currency", "Amount",
                  "TD", "SD", "Report SD / Resolved SD", "Business days late", "Comments"]  # fmt: skip

        def line(d: TradeDelay, status: str, on: date | None) -> list[Any]:
            return [
                status, d.kind, d.trans_number, d.dealer, d.dealer_name, d.fund, d.currency,
                _money(d.amount), d.td.isoformat() if d.td else "", d.sd.isoformat() if d.sd else "",
                on.isoformat() if on else "", "" if d.days_late is None else d.days_late, d.comments,
            ]  # fmt: skip

        report_sd = found.report_run.sd if found.report_run else None
        return header, [line(d, "Open", report_sd) for d in found.open] + [
            line(d, "Resolved", d.resolved_on) for d in found.resolved
        ]
    if name == "trend":
        header = ["SD", "Status", "Trades", "Auto-matched", "Auto-match %", "Exceptions",
                  "Exceptions by program result", "Late payments", "SGD difference",
                  "USD difference"]  # fmt: skip
        return header, [
            [
                t.run.sd.isoformat(),
                t.run.status,
                t.trades,
                t.reconciled,
                "" if t.rate is None else t.rate,
                t.exceptions,
                "; ".join(f"{k}: {n}" for k, n in t.by_result.items()),
                t.late,
                _money(t.sgd_difference),
                _money(t.usd_difference),
            ]  # fmt: skip
            for t in trend(p)
        ]
    if name == "dealers":
        header = ["Dealer", "Name", "Trades", "Exceptions", "Exception %", "Late payments",
                  "CNR / DNR trades", "Average business days late",
                  "Exceptions by program result"]  # fmt: skip
        return header, [
            [
                d.account,
                d.name,
                d.trades,
                d.exceptions,
                "" if d.share is None else d.share,
                d.late,
                len(d.delayed),
                "" if d.average_late is None else d.average_late,
                "; ".join(f"{s}: {n}" for s, n in d.by_status.most_common()),
            ]  # fmt: skip
            for d in dealers(p)
        ]
    if name == "controls":
        header = ["SD", "Status", "Manual changes", "Overrides", "Returns", "Outstanding changes",
                  "Matching started", "Locked", "Hours to lock"]  # fmt: skip
        return header, [
            [
                r.run.sd.isoformat(),
                r.run.status,
                r.manual_changes,
                r.overrides,
                r.returns,
                "" if r.outstanding_changes is None else r.outstanding_changes,
                _local(r.started_at, zone),
                _local(r.run.locked_at, zone),
                "" if r.hours_to_lock is None else r.hours_to_lock,
            ]  # fmt: skip
            for r in controls(p).rows
        ]
    return None


def _short(label: str, size: int = 30) -> str:
    return label if len(label) <= size else label[: size - 1].rstrip() + "…"


def chart_data(points: list[TrendPoint], ranked: list[DealerRow]) -> dict[str, Any]:
    top = [d for d in ranked if d.total][:10]
    return {
        "trend": {
            "labels": [t.run.sd.strftime("%d %b") for t in points],
            "exceptions": [t.exceptions for t in points],
            "by_result": [t.by_result for t in points],
        },
        "dealers": {
            "labels": [_short(f"{d.account} {d.name}".strip()) for d in top],
            "titles": [f"{d.account} {d.name}".strip() for d in top],
            "series": [
                {"name": "Exceptions", "values": [d.exceptions for d in top]},
                {"name": "Late payments", "values": [d.late for d in top]},
            ],
        },
    }
