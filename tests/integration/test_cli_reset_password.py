"""flask reset-password: forgotten password or lockout, from the command line."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.extensions import db
from app.models import AuditLog, User, utcnow
from tests.conftest import login


def test_reset_password_unlocks_and_forces_a_new_password(app, client, users):
    user = db.session.scalars(select(User).where(User.username == "alex.tan")).one()
    user.failed_attempts = 5
    user.locked_until = utcnow() + timedelta(minutes=15)
    old_version = user.session_version
    db.session.commit()

    out = app.test_cli_runner().invoke(args=["reset-password", "--username", "Alex.Tan"])
    assert out.exit_code == 0, out.output
    temporary = out.output.split("Temporary password for alex.tan: ")[1].split()[0]

    db.session.refresh(user)
    assert user.failed_attempts == 0 and user.locked_until is None
    assert user.must_change_password and user.session_version == old_version + 1
    assert db.session.scalars(select(AuditLog).where(AuditLog.action == "password_reset")).first()

    assert login(client, "alex.tan", temporary).status_code == 302  # signed in
    response = client.get("/")
    assert response.status_code == 302 and "/account/password" in response.headers["Location"]


def test_reset_password_unknown_user(app, users):
    out = app.test_cli_runner().invoke(args=["reset-password", "--username", "nobody"])
    assert out.exit_code != 0 and "No account" in out.output
