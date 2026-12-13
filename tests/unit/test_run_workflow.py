"""Run status workflow: allowed transitions, roles, segregation of duties."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.extensions import db
from app.models import AuditLog, Role, Run, RunStatus
from app.services import run_workflow as wf
from app.services.errors import PermissionDenied, ValidationFailed, WorkflowError

A = wf.Action


@pytest.fixture
def run(app):
    r = Run(sd=date(2026, 11, 25))
    db.session.add(r)
    db.session.commit()
    return r


def _do(run, action, user, comment=None):
    status = wf.perform(run, action, user, comment)
    db.session.commit()
    return status


def _closed_with_zero_balance(run, maker):
    _do(run, A.RUN_MATCHING, maker)
    _do(run, A.RUN_CLOSE, maker)
    run.sgd_difference = Decimal("0.00")
    run.usd_difference = Decimal("0.00")
    db.session.commit()


def test_maker_runs_matching_from_draft(run, users):
    assert _do(run, A.RUN_MATCHING, users["maker"]) == RunStatus.PROCESSED
    assert run.maker_id == users["maker"].id
    entry = db.session.scalars(select(AuditLog).where(AuditLog.action == "run_run_matching")).one()
    assert entry.before == {"status": "draft"} and entry.after == {"status": "processed"}


@pytest.mark.parametrize("role", ["checker", "viewer", "admin"])
def test_only_makers_run_matching(run, users, role):
    with pytest.raises(PermissionDenied):
        wf.perform(run, A.RUN_MATCHING, users[role])


def test_submit_needs_closed_run(run, users):
    _do(run, A.RUN_MATCHING, users["maker"])
    with pytest.raises(WorkflowError):
        wf.perform(run, A.SUBMIT, users["maker"])


def test_submit_needs_zero_balances(run, users):
    _do(run, A.RUN_MATCHING, users["maker"])
    _do(run, A.RUN_CLOSE, users["maker"])
    run.sgd_difference = Decimal("0.00")
    run.usd_difference = Decimal("12.50")
    with pytest.raises(WorkflowError, match="balance"):
        wf.perform(run, A.SUBMIT, users["maker"])


def test_changing_a_final_after_close_requires_new_close(run, users):
    maker = users["maker"]
    _closed_with_zero_balance(run, maker)
    assert _do(run, A.FINALISE, maker) == RunStatus.PROCESSED
    assert run.close_stale is True
    with pytest.raises(WorkflowError):
        wf.perform(run, A.SUBMIT, maker)
    _do(run, A.RUN_CLOSE, maker)
    assert run.close_stale is False
    assert _do(run, A.SUBMIT, maker) == RunStatus.SUBMITTED


def test_checker_approves_and_locks(run, users):
    _closed_with_zero_balance(run, users["maker"])
    _do(run, A.SUBMIT, users["maker"])
    assert _do(run, A.APPROVE, users["checker"]) == RunStatus.LOCKED
    assert run.checker_id == users["checker"].id and run.locked_at is not None


def test_maker_with_checker_role_cannot_review_own_run(run, make_user):
    both = make_user("dual.role", [Role.MAKER, Role.CHECKER])
    _closed_with_zero_balance(run, both)
    _do(run, A.SUBMIT, both)
    with pytest.raises(PermissionDenied, match="maker"):
        wf.perform(run, A.APPROVE, both)
    with pytest.raises(PermissionDenied):
        wf.perform(run, A.RETURN, both, comment="self review")


def test_return_requires_comment(run, users):
    _closed_with_zero_balance(run, users["maker"])
    _do(run, A.SUBMIT, users["maker"])
    with pytest.raises(ValidationFailed):
        wf.perform(run, A.RETURN, users["checker"], comment="  ")
    assert _do(run, A.RETURN, users["checker"], comment="Check trade 123") == RunStatus.RETURNED
    assert run.return_comment == "Check trade 123"


def test_locked_run_refuses_changes_until_returned(run, users):
    maker, checker = users["maker"], users["checker"]
    _closed_with_zero_balance(run, maker)
    _do(run, A.SUBMIT, maker)
    _do(run, A.APPROVE, checker)
    for action in (A.RUN_MATCHING, A.FINALISE, A.RUN_CLOSE, A.SUBMIT):
        with pytest.raises(WorkflowError):
            wf.perform(run, action, maker)
    with pytest.raises(WorkflowError):
        wf.ensure_editable(run)
    _do(run, A.RETURN, checker, comment="Reopen")
    assert run.locked_at is None
    assert _do(run, A.RUN_MATCHING, maker) == RunStatus.PROCESSED


def test_available_actions(run, users):
    assert wf.available_actions(run, users["maker"]) == [A.RUN_MATCHING]
    assert wf.available_actions(run, users["checker"]) == []
    assert wf.available_actions(run, users["viewer"]) == []
