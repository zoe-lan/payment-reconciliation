"""Sign-in rules (US-01): lockout after repeated failures, inactive accounts, password policy."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

from flask import current_app
from sqlalchemy import func, select
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db
from app.models import User, utcnow
from app.services import audit
from app.services.errors import ValidationFailed

_dummy_hash: str | None = None


def _dummy_check(password: str) -> None:
    """Spend the same time as a real check when the username does not exist,
    so the response time does not reveal which usernames are valid."""
    global _dummy_hash
    if _dummy_hash is None:
        method = current_app.config.get("PASSWORD_HASH_METHOD")
        _dummy_hash = generate_password_hash("unused", method=method) if method else generate_password_hash("unused")
    check_password_hash(_dummy_hash, password)


class LoginOutcome(StrEnum):
    OK = "ok"
    INVALID = "invalid"
    LOCKED = "locked"


@dataclass
class LoginResult:
    outcome: LoginOutcome
    user: User | None = None


def find_user(username: str) -> User | None:
    name = (username or "").strip().lower()
    if not name:
        return None
    return db.session.scalars(select(User).where(func.lower(User.username) == name)).first()


def authenticate(username: str, password: str) -> LoginResult:
    """Check credentials and apply the lockout rule. Commits the attempt."""
    user = find_user(username)
    now = utcnow()

    if user is None:
        _dummy_check(password or "")
        audit.record("login_failed", "user", None, after={"username": (username or "")[:64]})
        db.session.commit()
        return LoginResult(LoginOutcome.INVALID)

    if user.locked_until and user.locked_until > now:
        audit.record("login_blocked", "user", user.id, user=user)
        db.session.commit()
        return LoginResult(LoginOutcome.LOCKED, user)

    if not user.check_password(password or "") or not user.is_active:
        if user.is_active:
            user.failed_attempts += 1
            if user.failed_attempts >= current_app.config["LOGIN_MAX_ATTEMPTS"]:
                user.locked_until = now + timedelta(minutes=current_app.config["LOGIN_LOCK_MINUTES"])
                user.failed_attempts = 0
                audit.record("account_locked", "user", user.id, user=user)
        audit.record("login_failed", "user", user.id, user=user)
        db.session.commit()
        return LoginResult(LoginOutcome.INVALID)

    user.failed_attempts = 0
    user.locked_until = None
    user.last_login_at = now
    audit.record("login", "user", user.id, user=user)
    db.session.commit()
    return LoginResult(LoginOutcome.OK, user)


def validate_password(password: str, username: str = "") -> None:
    """Raise ValidationFailed if the password breaks the policy."""
    min_length = current_app.config["PASSWORD_MIN_LENGTH"]
    problems = []
    if len(password or "") < min_length:
        problems.append(f"at least {min_length} characters")
    if not re.search(r"[A-Za-z]", password or ""):
        problems.append("a letter")
    if not re.search(r"\d", password or ""):
        problems.append("a digit")
    if problems:
        raise ValidationFailed("Password needs " + ", ".join(problems) + ".")
    if username and username.lower() in (password or "").lower():
        raise ValidationFailed("Password must not contain the username.")


def change_password(user: User, current_password: str, new_password: str) -> None:
    if not user.check_password(current_password or ""):
        raise ValidationFailed("Current password is incorrect.")
    if current_password == new_password:
        raise ValidationFailed("New password must be different.")
    validate_password(new_password, user.username)
    user.set_password(new_password)
    user.must_change_password = False
    user.session_version += 1
    audit.record("password_changed", "user", user.id, user=user)
    db.session.commit()
