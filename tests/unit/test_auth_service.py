"""Sign-in rules (US-01) and password policy."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.extensions import db
from app.models import AuditLog, Role, utcnow
from app.services import auth
from app.services.errors import ValidationFailed
from tests.conftest import PASSWORD

OK, INVALID, LOCKED = auth.LoginOutcome.OK, auth.LoginOutcome.INVALID, auth.LoginOutcome.LOCKED


def test_correct_password_signs_in(make_user):
    user = make_user("alex.tan", [Role.MAKER])
    result = auth.authenticate("ALEX.TAN", PASSWORD)
    assert result.outcome == OK and result.user is user
    assert user.last_login_at is not None


def test_five_failures_lock_the_account_for_fifteen_minutes(make_user):
    user = make_user("alex.tan", [Role.MAKER])
    for _ in range(4):
        assert auth.authenticate("alex.tan", "wrong").outcome == INVALID
    assert user.locked_until is None
    assert auth.authenticate("alex.tan", "wrong").outcome == INVALID
    assert user.locked_until is not None
    assert timedelta(minutes=14) < user.locked_until - utcnow() <= timedelta(minutes=15)
    assert auth.authenticate("alex.tan", PASSWORD).outcome == LOCKED


def test_lock_expires(make_user):
    user = make_user("alex.tan", [Role.MAKER])
    user.locked_until = utcnow() - timedelta(seconds=1)
    db.session.commit()
    assert auth.authenticate("alex.tan", PASSWORD).outcome == OK
    assert user.locked_until is None


def test_inactive_account_cannot_sign_in(make_user):
    user = make_user("alex.tan", [Role.MAKER], active=False)
    assert auth.authenticate("alex.tan", PASSWORD).outcome == INVALID
    assert user.failed_attempts == 0


def test_unknown_user_is_audited(app):
    assert auth.authenticate("nobody", "x").outcome == INVALID
    entry = db.session.scalars(select(AuditLog).where(AuditLog.action == "login_failed")).one()
    assert entry.after == {"username": "nobody"}


@pytest.mark.parametrize(
    "password",
    ["short1", "onlyletterspassword", "123456789012345"],
)
def test_weak_passwords_are_refused(app, password):
    with pytest.raises(ValidationFailed):
        auth.validate_password(password)


def test_password_must_not_contain_username(app):
    with pytest.raises(ValidationFailed, match="username"):
        auth.validate_password("alex.tan-2026-pw", "alex.tan")


def test_change_password(make_user):
    user = make_user("alex.tan", [Role.MAKER], must_change=True)
    with pytest.raises(ValidationFailed):
        auth.change_password(user, "wrong", "New-passw0rd-2026")
    version = user.session_version
    auth.change_password(user, PASSWORD, "New-passw0rd-2026")
    assert user.check_password("New-passw0rd-2026")
    assert user.must_change_password is False
    assert user.session_version == version + 1
