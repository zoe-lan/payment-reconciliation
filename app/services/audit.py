"""Writing to the audit trail. Entries are added to the caller's transaction, so an action
and its audit record are committed (or rolled back) together."""

from __future__ import annotations

from typing import Any

from flask import has_request_context, request
from flask_login import current_user

from app.extensions import db
from app.models import AuditLog, Run, User

LABELS = {
    "run_run_matching": "Matching result saved",
    "run_finalise": "Run back in progress",
    "run_run_close": "Close result saved",
    "run_submit": "Submitted for review",
    "run_approve": "Approved and locked",
    "run_return": "Returned to maker",
    "run_created": "Run created",
    "input_uploaded": "File uploaded",
    "input_removed": "File removed",
    "matching_requested": "Matching started",
    "matching_finished": "Matching finished",
    "matching_failed": "Matching failed",
    "closing_requested": "Close started",
    "closing_finished": "Close finished",
    "closing_failed": "Close failed",
    "final_decision_changed": "Final status",
    "late_payment_decided": "Late payment",
    "outstanding_final_uploaded": "Final Outstanding uploaded",
    "outstanding_final_edited": "Final Outstanding saved in the browser",
    "outstanding_reasons_saved": "Outstanding reasons",
    "outstanding_official_created": "Official Outstanding",
    "result_imported": "Result imported",
}


def label(action: str) -> str:
    return LABELS.get(action, action.replace("_", " ").capitalize())


def for_run(run: Run, action: str | None = None, user_id: int | None = None) -> list[AuditLog]:
    """The audit trail of one SD, newest first (US-21)."""
    from sqlalchemy import select

    stmt = select(AuditLog).where(AuditLog.run_id == run.id)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if user_id:
        stmt = stmt.where(AuditLog.user_id == user_id)
    return list(db.session.scalars(stmt.order_by(AuditLog.id.desc())))


def record(
    action: str,
    object_type: str,
    object_id: str | int | None = None,
    *,
    run: Run | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    reason: str | None = None,
    user: User | None = None,
) -> AuditLog:
    if user is None and has_request_context() and current_user.is_authenticated:
        user = current_user._get_current_object()
    entry = AuditLog(
        user_id=user.id if user is not None else None,
        action=action,
        object_type=object_type,
        object_id=str(object_id) if object_id is not None else None,
        run_id=run.id if run is not None else None,
        before=before,
        after=after,
        reason=reason,
        ip_address=request.remote_addr if has_request_context() else None,
    )
    db.session.add(entry)
    return entry
