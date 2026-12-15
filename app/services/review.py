"""Submit, review, approve and lock, return (US-17–US-20, US-29).

The maker submits when every condition of US-17 holds. The checker, who cannot be the maker of the SD,
sees what changed by hand, the balance check, the Outstanding rows deleted automatically, the differences
between the draft and the final Outstanding Report with their reasons, and whether the reference files
differ from the previous SD; then approves and locks, or returns with a comment. Locking makes the official
Outstanding Report.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from app.extensions import db
from app.models import (
    EngineRun,
    FinalDecision,
    LatePaymentDecision,
    MappingVersion,
    OutstandingKind,
    OutstandingVersion,
    Role,
    Run,
    RunStatus,
    User,
)
from app.services import audit, decisions, edit_lock, finals, inputs, outstanding, results, run_workflow
from app.services.errors import PermissionDenied, ServiceError, ValidationFailed
from app.services.matching import VERSION_FIELDS
from app.services.run_workflow import Action

ZERO = Decimal("0.00")
REFERENCE_LABELS = {
    "dealer_mapping": "Dealer Mapping",
    "fund_matrix": "Fund Matrix",
    "fund_holiday": "Fund Holiday",
}


@dataclass
class Condition:
    label: str
    ok: bool
    detail: str = ""
    tab: str = "review"  # workspace page where it is fixed


def conditions(run: Run) -> list[Condition]:
    """US-17: what must hold before the maker can submit."""
    match = results.current_match(run)
    if match is None:
        return [Condition("Matching result", False, "Run matching first", "inputs")]
    found = []
    open_trades = len(finals.not_final(run, match))
    found.append(Condition("Every trade has a final status", not open_trades, f"{open_trades} not final", "results"))
    open_late = len(decisions.open_late(run, match))
    found.append(Condition("Late payments confirmed", not open_late, f"{open_late} to confirm", "late"))
    close = results.current_close(run)
    close_ok = close is not None and not run.close_stale and run.status != RunStatus.PROCESSED.value
    found.append(
        Condition("Close up to date", close_ok, "Run the close" if close is None else "Run the close again", "close")
    )
    final = outstanding.latest_final(run)
    current = outstanding.is_current(final, run)
    detail = "Upload it" if final is None else "Upload it again (the close was run again)"
    found.append(Condition("Final Outstanding Report uploaded", current, "" if current else detail, "outstanding"))
    if current and final is not None:
        balanced = final.sgd_difference == ZERO and final.usd_difference == ZERO
        found.append(
            Condition(
                "SGD and USD balance differences are 0.00",
                balanced,
                f"SGD {_money(final.sgd_difference)} · USD {_money(final.usd_difference)}",
                "outstanding",
            )
        )
        to_fill = len((final.validation or {}).get("to_fill", []))
        found.append(Condition("Yellow cells filled", not to_fill, f"{to_fill} empty", "outstanding"))
        missing = outstanding.missing_reasons(final)
        found.append(
            Condition(
                "Every difference from the draft has a reason",
                not missing,
                f"{missing} missing",
                "outstanding",
            )
        )
    return found


def _money(value: Decimal | None) -> str:
    return "—" if value is None else f"{value:,.2f}"


def can_submit(run: Run, user: User) -> bool:
    try:
        run_workflow.check(run, Action.SUBMIT, user)
    except ServiceError:
        return False
    return all(c.ok for c in conditions(run)) and edit_lock.held_by_other(run, user) is None


def submit(run: Run, user: User) -> None:
    run_workflow.ensure_editable(run)
    if not user.has_role(Role.MAKER):
        raise PermissionDenied("Only a maker can submit.")
    failed = [c for c in conditions(run) if not c.ok]
    if failed:
        raise ValidationFailed("Cannot submit yet: " + "; ".join(f"{c.label} ({c.detail})" for c in failed) + ".")
    run_workflow.check(run, Action.SUBMIT, user)
    edit_lock.touch(run, user)
    run_workflow.perform(run, Action.SUBMIT, user)
    edit_lock.release(run)


def approve(run: Run, user: User) -> OutstandingVersion:
    """Approve and lock; the final Outstanding Report becomes the official one (US-29)."""
    run_workflow.check(run, Action.APPROVE, user)
    final = outstanding.latest_final(run)
    if final is None or not outstanding.is_current(final, run):
        raise ValidationFailed("The final Outstanding Report is not the current one.")
    run_workflow.perform(run, Action.APPROVE, user)
    name = official_name(run)
    official = OutstandingVersion(
        run_id=run.id,
        kind=OutstandingKind.OFFICIAL.value,
        input_file_id=final.input_file_id,
        engine_run_id=final.engine_run_id,
        sgd_difference=final.sgd_difference,
        usd_difference=final.usd_difference,
        validation={"name": name, "final_version": final.id},
        created_by_id=user.id,
    )
    db.session.add(official)
    db.session.flush()
    audit.record(
        "outstanding_official_created",
        "outstanding_version",
        official.id,
        run=run,
        after={"name": name, "final_version": final.id},
        user=user,
    )
    return official


def return_run(run: Run, user: User, comment: str | None) -> None:
    run_workflow.perform(run, Action.RETURN, user, comment=(comment or "").strip()[:2000])


def official_name(run: Run) -> str:
    return inputs.outstanding_report_name(run)


def official(run: Run) -> OutstandingVersion | None:
    if run.status != RunStatus.LOCKED.value:
        return None
    found = outstanding.versions(run, OutstandingKind.OFFICIAL)
    return found[0] if found else None


# ---------------------------------------------------------------- what the checker sees (US-18)


@dataclass
class Checklist:
    manual: list[dict[str, Any]] = field(default_factory=list)
    late: list[dict[str, Any]] = field(default_factory=list)
    deleted: list[dict[str, Any]] = field(default_factory=list)
    final: OutstandingVersion | None = None
    references: list[dict[str, Any]] = field(default_factory=list)

    @property
    def overrides(self) -> int:
        return sum(1 for m in self.manual if m["override"])


def _previous_match(run: Run) -> EngineRun | None:
    earlier = db.session.scalars(select(Run).where(Run.sd < run.sd).order_by(Run.sd.desc()).limit(10)).all()
    for r in earlier:
        match = results.current_match(r)
        if match is not None:
            return match
    return None


def _version_no(version_id: int | None) -> int | None:
    version = db.session.get(MappingVersion, version_id) if version_id else None
    return version.version_no if version else None


def checklist(run: Run) -> Checklist:
    found = Checklist(final=outstanding.latest_final(run))
    match = results.current_match(run)
    if match is None:
        return found
    trades = {(t.side, t.trans_number): t for side in ("RED", "SUB") for t in results.trades(match, side)}
    made = db.session.scalars(select(FinalDecision).where(FinalDecision.run_id == run.id)).all()
    for d in sorted(made, key=lambda d: (not d.is_override, d.side, d.trans_number)):
        t = trades.get((d.side, d.trans_number))
        found.manual.append(
            {
                "side": d.side,
                "trans_number": d.trans_number,
                "dealer": t.dealer_name if t else "",
                "program": t.program_status if t else d.program_status_at_decision,
                "status": d.final_status,
                "remarks": d.bank_ref or "",
                "reason": d.reason,
                "override": d.is_override,
                "by": d.decided_by.display_name if d.decided_by else "",
                "at": d.decided_at,
            }
        )
    for late in db.session.scalars(select(LatePaymentDecision).where(LatePaymentDecision.run_id == run.id)):
        found.late.append(
            {
                "key": late.item_key,
                "decision": "Confirmed" if late.decision == "confirm" else "Not this trade",
                "bank_ref": late.bank_ref or "",
                "reason": late.reason or "",
            }
        )
    close = results.current_close(run)
    sheet = results.sheet(close, "outstanding_changes") if close else None
    if sheet:
        meta, rows = sheet
        columns = meta.get("columns", [])
        for row in rows:
            values = dict(zip(columns, row.data.get("values", []), strict=False))
            action = next((str(v) for k, v in values.items() if k.lower() == "action" and v), "")
            if action.lower().startswith("deleted"):
                found.deleted.append(values)
    previous = _previous_match(run)
    for kind, column in VERSION_FIELDS.items():
        now = _version_no(getattr(match, column))
        before = _version_no(getattr(previous, column)) if previous else None
        found.references.append(
            {
                "label": REFERENCE_LABELS.get(kind.value, kind.value),
                "version": now,
                "previous": before,
                "previous_sd": previous.run.sd if previous else None,
                "changed": previous is not None and now != before,
            }
        )
    return found


def can_review(run: Run, user: User) -> dict[str, bool]:
    allowed = {}
    for action in (Action.APPROVE, Action.RETURN):
        try:
            run_workflow.check(run, action, user, comment="-")
            allowed[action.value] = True
        except ServiceError:
            allowed[action.value] = False
    allowed["reviewer"] = user.has_role(Role.CHECKER)
    return allowed
