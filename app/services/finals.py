"""Final status of each trade.

A trade's final status comes, in this order, from: the maker's decision in the system; the status already
typed into the uploaded P&R record (the team's Excel way of working during the parallel run);
the program's own P&R Status in the result. A trade with none of these is not final, and the
close does not run until every trade is final.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from app.engine_adapter import engine_statuses, final_pnr
from app.extensions import db
from app.models import AuditLog, EngineRun, FileType, FinalDecision, InputFile, Run, TradeResult
from app.services import inputs, storage

SHEET = {"RED": "Redemption", "SUB": "Subscription"}
ALLOWED = {side: tuple(engine_statuses.FINAL_BY_SIDE[sheet]) for side, sheet in SHEET.items()}
SOURCE_LABELS = {"maker": "Maker", "pnr": "P&R file", "program": "Program"}


@dataclass
class Final:
    status: str
    remarks: str
    source: str  # maker | pnr | program
    decision: FinalDecision | None = None


def pnr_file_finals(file: InputFile) -> dict[str, dict[int, tuple[str, str]]]:
    """Final statuses typed into an uploaded P&R record (read once, then kept with the file's details)."""
    info = dict(file.parse_info or {})
    if "finals" not in info:
        found = final_pnr.finals_in_file(storage.resolve(file.stored_path))
        info["finals"] = {
            sheet: {str(row): list(value) for row, value in rows.items()} for sheet, rows in found.items()
        }
        file.parse_info = info
    return {
        sheet: {int(row): (value[0], value[1]) for row, value in rows.items()}
        for sheet, rows in (info.get("finals") or {}).items()
    }


def files_used(engine_run: EngineRun) -> list[dict[str, Any]]:
    """The input files a web run used (recorded when it was started); empty for imported results."""
    entry = db.session.scalars(
        select(AuditLog).where(
            AuditLog.action.in_(("matching_requested", "closing_requested")),
            AuditLog.object_type == "engine_run",
            AuditLog.object_id == str(engine_run.id),
        )
    ).first()
    return list((entry.after or {}).get("files", [])) if entry else []


def pnr_used(run: Run, engine_run: EngineRun) -> InputFile | None:
    """The P&R record behind the matching result: the run's current P&R input, if matching used it."""
    current = inputs.files_for(run)[FileType.PNR]
    if not current:
        return None
    file = current[0].file
    used = {f["sha256"] for f in files_used(engine_run) if f.get("kind") == FileType.PNR.value}
    return file if file.sha256 in used else None


def decisions(run: Run) -> dict[tuple[str, str], FinalDecision]:
    stmt = select(FinalDecision).where(FinalDecision.run_id == run.id)
    return {(d.side, d.trans_number): d for d in db.session.scalars(stmt)}


def _typed_finals(run: Run, engine_run: EngineRun) -> dict[str, dict[int, tuple[str, str]]]:
    pnr_file = pnr_used(run, engine_run)
    return pnr_file_finals(pnr_file) if pnr_file is not None else {}


def _base(trade: TradeResult, typed: dict[str, dict[int, tuple[str, str]]]) -> Final | None:
    """The final the trade has without a maker decision: typed into the P&R record, else the program's."""
    found = (typed.get(SHEET[trade.side]) or {}).get(trade.pr_row) if trade.pr_row else None
    if found and found[0] in ALLOWED[trade.side]:
        return Final(found[0], found[1], "pnr")
    if trade.pr_status and trade.pr_status in ALLOWED[trade.side]:
        return Final(trade.pr_status, trade.remarks or "", "program")
    return None


def base_final(run: Run, engine_run: EngineRun, trade: TradeResult) -> Final | None:
    return _base(trade, _typed_finals(run, engine_run))


@dataclass
class TradeFinal:
    """What the screens show about a trade's final status."""

    final: Final | None
    base: Final | None
    decision: FinalDecision | None
    # the program's result changed since the maker decided (matching was run again, US-27)
    program_changed: bool = False


def details(run: Run, engine_run: EngineRun) -> dict[int, TradeFinal]:
    """{trade_result id: final, base and decision} for every trade of the result."""
    trades = db.session.scalars(select(TradeResult).where(TradeResult.engine_run_id == engine_run.id)).all()
    typed = _typed_finals(run, engine_run)
    made = decisions(run)
    found: dict[int, TradeFinal] = {}
    for t in trades:
        base = _base(t, typed)
        decision = made.get((t.side, t.trans_number))
        final = Final(decision.final_status, decision.bank_ref or "", "maker", decision) if decision else base
        changed = decision is not None and (decision.program_status_at_decision or "") != (t.program_status or "")
        found[t.id] = TradeFinal(final, base, decision, changed)
    return found


def for_trades(run: Run, engine_run: EngineRun) -> dict[int, Final | None]:
    """{trade_result id: its final status, or None}."""
    return {tid: d.final for tid, d in details(run, engine_run).items()}


def open_by_status(run: Run, engine_run: EngineRun) -> dict[str, int]:
    """Trades without a final status, by program result (US-15)."""
    status_of = dict(
        db.session.execute(
            select(TradeResult.id, TradeResult.program_status).where(TradeResult.engine_run_id == engine_run.id)
        ).all()
    )
    counts: dict[str, int] = {}
    for tid, final in for_trades(run, engine_run).items():
        if final is None:
            counts[status_of[tid]] = counts.get(status_of[tid], 0) + 1
    return counts


def not_final(run: Run, engine_run: EngineRun) -> list[TradeResult]:
    finals = for_trades(run, engine_run)
    ids = [tid for tid, f in finals.items() if f is None]
    if not ids:
        return []
    stmt = select(TradeResult).where(TradeResult.id.in_(ids)).order_by(TradeResult.side, TradeResult.pr_row)
    return list(db.session.scalars(stmt))


def writes_for_close(run: Run, engine_run: EngineRun) -> final_pnr.Writes:
    """Cells to write into the P&R for the close: every final that is not already typed in the file."""
    trades = {
        t.id: t for t in db.session.scalars(select(TradeResult).where(TradeResult.engine_run_id == engine_run.id))
    }
    writes: final_pnr.Writes = {sheet: {} for sheet in SHEET.values()}
    for tid, final in for_trades(run, engine_run).items():
        t = trades[tid]
        if final is None or final.source == "pnr" or not t.pr_row:
            continue
        writes[SHEET[t.side]][t.pr_row] = (final.status, final.remarks)
    return writes
