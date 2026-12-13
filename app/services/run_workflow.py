"""Run status workflow. Every status change goes through perform();
transitions not listed in RULES are refused."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import select

from app.extensions import db
from app.models import AuditLog, EngineRunKind, Role, Run, RunStatus, User, utcnow
from app.services import audit
from app.services.errors import PermissionDenied, ValidationFailed, WorkflowError


class Action(StrEnum):
    RUN_MATCHING = "run_matching"
    FINALISE = "finalise"
    RUN_CLOSE = "run_close"
    SUBMIT = "submit"
    APPROVE = "approve"
    RETURN = "return"


Check = Callable[[Run], str | None]  # returns a failure message, or None when satisfied


@dataclass(frozen=True)
class Rule:
    allowed_from: frozenset[RunStatus]
    to: RunStatus
    role: Role
    checks: tuple[Check, ...] = field(default=())


def _close_is_current(run: Run) -> str | None:
    return "The close must be run again after the latest changes." if run.close_stale else None


def _balances_zero(run: Run) -> str | None:
    zero = Decimal("0.00")
    if run.sgd_difference != zero or run.usd_difference != zero:
        return "SGD and USD balance differences must both be 0.00."
    return None


S = RunStatus
RULES: dict[Action, Rule] = {
    Action.RUN_MATCHING: Rule(frozenset({S.DRAFT, S.PROCESSED, S.CLOSED, S.RETURNED}), S.PROCESSED, Role.MAKER),
    Action.FINALISE: Rule(frozenset({S.PROCESSED, S.CLOSED, S.RETURNED}), S.PROCESSED, Role.MAKER),
    Action.RUN_CLOSE: Rule(frozenset({S.PROCESSED, S.RETURNED, S.CLOSED}), S.CLOSED, Role.MAKER),
    Action.SUBMIT: Rule(
        frozenset({S.CLOSED, S.RETURNED}), S.SUBMITTED, Role.MAKER, (_close_is_current, _balances_zero)
    ),
    Action.APPROVE: Rule(frozenset({S.SUBMITTED}), S.LOCKED, Role.CHECKER, (_balances_zero,)),
    Action.RETURN: Rule(frozenset({S.SUBMITTED, S.LOCKED}), S.RETURNED, Role.CHECKER),
}

MAKER_ACTIONS = {a for a, rule in RULES.items() if rule.role == Role.MAKER}
CHECKER_ACTIONS = {a for a, rule in RULES.items() if rule.role == Role.CHECKER}


def _audit_action(action: Action) -> str:
    return f"run_{action.value}"


def has_made_changes(run: Run, user: User) -> bool:
    """True if the user performed any maker action on this run (segregation of duties)."""
    if run.maker_id == user.id:
        return True
    names = [_audit_action(a) for a in MAKER_ACTIONS] + [
        "final_decision_changed",
        "input_uploaded",
        "late_payment_decided",
        "outstanding_final_uploaded",
        "outstanding_reasons_saved",
        "matching_requested",
        "closing_requested",
    ]
    stmt = select(AuditLog.id).where(AuditLog.run_id == run.id, AuditLog.user_id == user.id, AuditLog.action.in_(names))
    return db.session.scalars(stmt.limit(1)).first() is not None


def check(run: Run, action: Action, actor: User, comment: str | None = None) -> None:
    """Raise if the actor may not perform the action now."""
    rule = RULES[action]
    if not actor.has_role(rule.role):
        raise PermissionDenied(f"Only a {rule.role.value} can do this.")
    current = RunStatus(run.status)
    if current not in rule.allowed_from:
        raise WorkflowError(f"Not allowed while the run is {current.value}.")
    if action in CHECKER_ACTIONS and has_made_changes(run, actor):
        raise PermissionDenied("The maker of this run cannot review it.")
    if action == Action.RETURN and not (comment or "").strip():
        raise ValidationFailed("A comment is required when returning a run.")
    for rule_check in rule.checks:
        problem = rule_check(run)
        if problem:
            raise WorkflowError(problem)


def available_actions(run: Run, actor: User) -> list[Action]:
    allowed = []
    for action in Action:
        try:
            check(run, action, actor, comment="-")
        except (PermissionDenied, WorkflowError, ValidationFailed):
            continue
        allowed.append(action)
    return allowed


def perform(run: Run, action: Action, actor: User, comment: str | None = None) -> RunStatus:
    """Apply the transition and write the audit record. The caller commits."""
    check(run, action, actor, comment)
    rule = RULES[action]
    before = run.status
    now = utcnow()

    if action in MAKER_ACTIONS and run.maker_id is None:
        run.maker_id = actor.id
    if action == Action.FINALISE and before == RunStatus.CLOSED.value:
        run.close_stale = True
    elif action == Action.RUN_CLOSE:
        run.close_stale = False
    elif action == Action.SUBMIT:
        run.maker_id = actor.id
        run.submitted_at = now
        run.return_comment = None
    elif action == Action.APPROVE:
        run.checker_id = actor.id
        run.locked_at = now
        run.locked_by_id = actor.id
    elif action == Action.RETURN:
        run.checker_id = actor.id
        run.return_comment = comment.strip() if comment else None
        run.locked_at = None
        run.locked_by_id = None

    run.status = rule.to.value
    audit.record(
        _audit_action(action),
        "run",
        run.id,
        run=run,
        before={"status": before},
        after={"status": run.status},
        reason=comment,
        user=actor,
    )
    return rule.to


def record_matching(run: Run, user: User | None = None) -> RunStatus:
    """A matching result was saved for the run (from the engine or an imported result file). Same transition
    as Run matching; the caller has already checked who may do it (web action, or the command line)."""
    rule = RULES[Action.RUN_MATCHING]
    current = RunStatus(run.status)
    if current not in rule.allowed_from:
        raise WorkflowError(f"Not allowed while the run is {current.value}.")
    before = run.status
    if user is not None and run.maker_id is None and user.has_role(Role.MAKER):
        run.maker_id = user.id
    if run.current_engine_run(EngineRunKind.CLOSE) is not None:
        run.close_stale = True  # a new matching result: the close must be run again (US-27)
    run.status = rule.to.value
    audit.record(
        _audit_action(Action.RUN_MATCHING),
        "run",
        run.id,
        run=run,
        before={"status": before},
        after={"status": run.status},
        user=user,
    )
    return rule.to


def record_close(run: Run, user: User | None = None) -> RunStatus:
    """A close finished for the run: same transition as Run close (the caller checked who may do it)."""
    rule = RULES[Action.RUN_CLOSE]
    current = RunStatus(run.status)
    if current not in rule.allowed_from:
        raise WorkflowError(f"Not allowed while the run is {current.value}.")
    before = run.status
    run.close_stale = False
    run.status = rule.to.value
    audit.record(
        _audit_action(Action.RUN_CLOSE),
        "run",
        run.id,
        run=run,
        before={"status": before},
        after={"status": run.status},
        user=user,
    )
    return rule.to


def ensure_editable(run: Run) -> None:
    """Locked or submitted runs refuse every change (US-20)."""
    if run.status in {RunStatus.LOCKED.value, RunStatus.SUBMITTED.value}:
        raise WorkflowError(f"The run is {run.status}; changes are not allowed.")
