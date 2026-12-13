"""Decisions a maker takes in the system.

* Final status of a trade: one of the three allowed for its tab, a bank reference or note for Remarks, and a
  reason if the maker gives one. Changing a final the program or the P&R record already gave is an
  override, and the checker sees it.
* Late payments: a green late payment (a later trade has the same amount) is confirmed as the late payment,
  or marked as not it; a held-back redemption the program could not decide is confirmed with the debit that
  paid it. The close writes the confirmations into that earlier SD's P&R copy, as the team does by hand.

Decisions belong to the SD, not to one matching result, so they stay when matching is run again; the screen
flags a decision when the program's result has changed since it was taken.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import select

from app.extensions import db
from app.models import (
    DecisionSource,
    EngineRun,
    FinalDecision,
    LatePaymentDecision,
    Run,
    RunStatus,
    TradeResult,
    User,
    utcnow,
)
from app.services import audit, edit_lock, finals, inputs, matching, results, run_workflow
from app.services.errors import ConflictError, ValidationFailed
from app.services.run_workflow import Action

MAX_REASON = 2000
MAX_REF = 64
REJECTION_REMARK = "Rejection"
# A Bank Statement debit reference, as the close expects it for a held-back redemption
DEBIT_REF = re.compile(r"^\d{7}[A-Z][0-9A-Z]{3,7}$")


def _clean(value: str | None) -> str:
    return " ".join((value or "").split())


def _same(a: str | None, b: str | None) -> bool:
    return _clean(a).upper() == _clean(b).upper()


def _prepare(run: Run, user: User) -> EngineRun:
    """Checks for any decision: a maker, a run open for changes, no engine running, a matching result."""
    run_workflow.ensure_editable(run)
    run_workflow.check(run, Action.FINALISE, user)
    edit_lock.touch(run, user)
    if matching.active(run) is not None:
        raise ConflictError("The engine is running for this SD; try again when it has finished.")
    engine_run = results.current_match(run)
    if engine_run is None:
        raise ValidationFailed("Run matching first.")
    return engine_run


def _after_change(run: Run, user: User) -> None:
    """A decision after the close makes the close out of date; after a return the run is back in progress."""
    if run.status in {RunStatus.CLOSED.value, RunStatus.RETURNED.value}:
        run_workflow.perform(run, Action.FINALISE, user)


# ---------------------------------------------------------------- final status of a trade


def _trade(engine_run: EngineRun, side: str, trans_number: str) -> TradeResult:
    trade = db.session.scalars(
        select(TradeResult).where(
            TradeResult.engine_run_id == engine_run.id,
            TradeResult.side == side,
            TradeResult.trans_number == trans_number,
        )
    ).first()
    if trade is None:
        raise ValidationFailed(f"Trade {trans_number} is not in the current result.")
    return trade


def _final_dict(final: finals.Final | None) -> dict[str, Any] | None:
    if final is None:
        return None
    return {"status": final.status, "remarks": final.remarks, "source": final.source}


def save_final(
    run: Run,
    side: str,
    trans_number: str,
    *,
    status: str,
    bank_ref: str | None,
    reason: str | None,
    user: User,
    version: int | None = None,
) -> FinalDecision:
    """Record the maker's final status for one trade. The caller commits."""
    engine_run = _prepare(run, user)
    if side not in finals.SHEET:
        raise ValidationFailed("Unknown tab.")
    trade = _trade(engine_run, side, trans_number)
    if status not in finals.ALLOWED[side]:
        allowed = ", ".join(finals.ALLOWED[side])
        raise ValidationFailed(f"Final status must be one of: {allowed}.")
    reason = (reason or "").strip()
    if len(reason) > MAX_REASON:
        raise ValidationFailed(f"The reason is too long (at most {MAX_REASON} characters).")
    ref = _clean(bank_ref)
    if len(ref) > MAX_REF:
        raise ValidationFailed(f"Remarks are too long (at most {MAX_REF} characters).")
    if not ref and status == "Rejected":
        ref = REJECTION_REMARK

    current = finals.for_trades(run, engine_run).get(trade.id)
    base = finals.base_final(run, engine_run, trade)
    decision = finals.decisions(run).get((side, trans_number))
    if decision is not None and version is not None and decision.version != version:
        raise ConflictError("Someone else changed this trade's final status; reload to see it.")
    override = base is not None and (base.status != status or not _same(base.remarks, ref))

    before = _final_dict(current)
    if decision is None:
        decision = FinalDecision(run_id=run.id, side=side, trans_number=trans_number)
        db.session.add(decision)
    decision.final_status = status
    decision.bank_ref = ref or None
    decision.reason = reason or None
    decision.source = DecisionSource.MAKER.value
    decision.is_override = override
    decision.program_status_at_decision = trade.program_status
    decision.decided_by_id = user.id
    decision.decided_at = utcnow()
    db.session.flush()
    audit.record(
        "final_decision_changed",
        "trade",
        f"{side}:{trans_number}",
        run=run,
        before=before,
        after={"status": status, "remarks": ref, "source": "maker", "override": override},
        reason=reason or None,
        user=user,
    )
    _after_change(run, user)
    return decision


def remove_final(run: Run, side: str, trans_number: str, *, reason: str | None, user: User) -> None:
    """Take back the maker's decision: the trade falls back to the P&R record's or the program's final."""
    engine_run = _prepare(run, user)
    decision = finals.decisions(run).get((side, trans_number))
    if decision is None:
        raise ValidationFailed("There is no decision to remove.")
    reason = (reason or "").strip()
    trade = _trade(engine_run, side, trans_number)
    before = {"status": decision.final_status, "remarks": decision.bank_ref or "", "source": "maker"}
    db.session.delete(decision)
    db.session.flush()
    audit.record(
        "final_decision_changed",
        "trade",
        f"{side}:{trans_number}",
        run=run,
        before=before,
        after=_final_dict(finals.base_final(run, engine_run, trade)),
        reason=reason or None,
        user=user,
    )
    _after_change(run, user)


# ---------------------------------------------------------------- late payments (US-14)

LATE_SECTION = "late payments received today"
DNR_REVIEW_SECTION = "held-back redemptions – a debit may be the payment"


@dataclass
class LateItem:
    key: str
    kind: str  # "late" (a credit for a trade in Credits not received) | "dnr" (a held-back redemption)
    trs: list[str]
    sd: date | None
    bank_ref: str
    amount: Any
    result: str
    values: dict[str, Any]
    decision: LatePaymentDecision | None = None

    @property
    def needs_decision(self) -> bool:
        """Green late payments must be decided before the close; held-back redemptions may be."""
        return self.kind == "late" and self.result == "review"

    @property
    def open(self) -> bool:
        return self.needs_decision and self.decision is None


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _clean(str(value or ""))
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    for fmt in ("%d %b %Y", "%d/%m/%Y", "%d-%b-%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def late_items(run: Run, engine_run: EngineRun | None = None) -> list[LateItem]:
    """Items of the matching result's Late Payments sheet that a maker can decide."""
    engine_run = engine_run or results.current_match(run)
    found = results.sheet(engine_run, "late_payments") if engine_run else None
    if not found:
        return []
    meta, rows = found
    made = {
        d.item_key: d
        for d in db.session.scalars(select(LatePaymentDecision).where(LatePaymentDecision.run_id == run.id))
    }
    items: list[LateItem] = []
    for index, section in enumerate(meta.get("sections", [])):
        title = _clean(section.get("title")).lower()
        kind = "late" if title.startswith(LATE_SECTION) else "dnr" if title.startswith(DNR_REVIEW_SECTION) else None
        if kind is None:
            continue
        columns = section.get("columns", [])
        for row in rows:
            if row.data.get("section") != index:
                continue
            values = dict(zip(columns, row.data.get("values", []), strict=False))
            trs = [t.strip() for t in str(values.get("TR") or "").split(",") if t.strip()]
            if not trs:
                continue
            ref = _clean(str(values.get("Bank Reference") or ""))
            result = _clean(str(values.get("Result") or "")).lower() if kind == "late" else "review"
            key = f"late:{','.join(trs)}:{ref}" if kind == "late" else f"dnr:{trs[0]}"
            items.append(
                LateItem(
                    key=key,
                    kind=kind,
                    trs=trs,
                    sd=_as_date(values.get("SD")),
                    bank_ref=ref,
                    amount=values.get("Amount"),
                    result=result,
                    values=values,
                    decision=made.get(key),
                )
            )
    return items


def open_late(run: Run, engine_run: EngineRun | None = None) -> list[LateItem]:
    return [i for i in late_items(run, engine_run) if i.open]


def save_late(
    run: Run, key: str, *, decision: str, bank_ref: str | None, reason: str | None, user: User
) -> LatePaymentDecision:
    """Confirm a late payment, or mark it as not the late payment. The caller commits."""
    engine_run = _prepare(run, user)
    item = next((i for i in late_items(run, engine_run) if i.key == key), None)
    if item is None:
        raise ValidationFailed("This late payment is not in the current result.")
    reason = (reason or "").strip()
    if len(reason) > MAX_REASON:
        raise ValidationFailed(f"The reason is too long (at most {MAX_REASON} characters).")
    if item.kind == "late":
        if item.result != "review":
            raise ValidationFailed("Only late payments waiting for confirmation can be decided.")
        if decision not in {"confirm", "advance"}:
            raise ValidationFailed("Choose Confirm or Not this trade.")
        ref = item.bank_ref
    else:
        if decision != "confirm":
            raise ValidationFailed("A held-back redemption can only be confirmed with the debit that paid it.")
        ref = _clean(bank_ref).upper()
        if not DEBIT_REF.match(ref):
            raise ValidationFailed("Enter the Bank Statement bank reference of the debit that paid it.")
    if decision == "confirm":
        if item.sd is None:
            raise ValidationFailed("The SD of this trade cannot be read from the result.")
        if item.sd not in inputs.earlier_pnr(run):
            raise ValidationFailed(
                f"The P&R record of SD {item.sd:%d %b %Y} is not in the system: open that SD and upload it."
            )

    found = item.decision
    before = {"decision": found.decision, "bank_ref": found.bank_ref} if found else None
    if found is None:
        found = LatePaymentDecision(run_id=run.id, item_key=key)
        db.session.add(found)
    found.decision = decision
    found.bank_ref = ref if decision == "confirm" else None
    found.reason = reason or None
    found.decided_by_id = user.id
    found.decided_at = utcnow()
    db.session.flush()
    audit.record(
        "late_payment_decided",
        "late_payment",
        key,
        run=run,
        before=before,
        after={"decision": decision, "bank_ref": found.bank_ref, "trs": item.trs},
        reason=reason or None,
        user=user,
    )
    _after_change(run, user)
    return found


def remove_late(run: Run, key: str, *, user: User) -> None:
    _prepare(run, user)
    found = db.session.scalars(
        select(LatePaymentDecision).where(LatePaymentDecision.run_id == run.id, LatePaymentDecision.item_key == key)
    ).first()
    if found is None:
        raise ValidationFailed("There is no decision to remove.")
    before = {"decision": found.decision, "bank_ref": found.bank_ref}
    db.session.delete(found)
    db.session.flush()
    audit.record("late_payment_decided", "late_payment", key, run=run, before=before, after=None, user=user)
    _after_change(run, user)


def confirmations(run: Run, engine_run: EngineRun | None = None) -> list[tuple[date, str, str, str]]:
    """(earlier SD, P&R sheet, trans number, bank ref) to write into earlier P&R copies for the close."""
    found = []
    for item in late_items(run, engine_run):
        d = item.decision
        if d is None or d.decision != "confirm" or item.sd is None or not d.bank_ref:
            continue
        sheet = "Subscription" if item.kind == "late" else "Redemption"
        found += [(item.sd, sheet, tr, d.bank_ref) for tr in item.trs]
    return found
