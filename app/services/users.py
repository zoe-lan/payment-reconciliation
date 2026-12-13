"""Account management (US-23): create, change roles, reset password, deactivate.
Accounts are never deleted, so the audit trail keeps pointing at real people."""

from __future__ import annotations

import secrets
import string

from sqlalchemy import select

from app.extensions import db
from app.models import Role, User, UserRole
from app.services import audit
from app.services.auth import find_user, validate_password
from app.services.errors import PermissionDenied, ValidationFailed

_TEMP_ALPHABET = string.ascii_letters + string.digits


def generate_temporary_password(length: int = 16) -> str:
    while True:
        candidate = "".join(secrets.choice(_TEMP_ALPHABET) for _ in range(length))
        if any(c.isdigit() for c in candidate) and any(c.isalpha() for c in candidate):
            return candidate


def _require_admin(actor: User) -> None:
    if not actor.has_role(Role.ADMIN):
        raise PermissionDenied("Only an admin can manage accounts.")


def _clean_roles(roles: list[str]) -> list[str]:
    valid = {r.value for r in Role}
    cleaned = sorted({r for r in roles if r in valid})
    if not cleaned:
        raise ValidationFailed("Select at least one role.")
    return cleaned


def _active_admin_count() -> int:
    stmt = select(User.id).join(UserRole).where(User.is_active.is_(True), UserRole.role == Role.ADMIN.value).distinct()
    return len(db.session.scalars(stmt).all())


def create_user(
    actor: User,
    username: str,
    display_name: str,
    roles: list[str],
    password: str | None = None,
) -> tuple[User, str]:
    """Returns the new user and the temporary password to hand over."""
    _require_admin(actor)
    username = (username or "").strip()
    display_name = (display_name or "").strip()
    if not username or not display_name:
        raise ValidationFailed("Username and display name are required.")
    if not username.replace(".", "").replace("_", "").replace("-", "").isalnum():
        raise ValidationFailed("Username may contain letters, digits, '.', '_' and '-'.")
    if find_user(username) is not None:
        raise ValidationFailed("Username already exists.")
    roles = _clean_roles(roles)
    temp = password or generate_temporary_password()
    validate_password(temp, username)

    user = User(username=username, display_name=display_name, must_change_password=True)
    user.set_password(temp)
    user.set_roles(roles)
    db.session.add(user)
    db.session.flush()
    audit.record(
        "user_created",
        "user",
        user.id,
        after={"username": username, "display_name": display_name, "roles": roles},
        user=actor,
    )
    db.session.commit()
    return user, temp


def update_user(actor: User, user: User, display_name: str, roles: list[str]) -> None:
    _require_admin(actor)
    display_name = (display_name or "").strip()
    if not display_name:
        raise ValidationFailed("Display name is required.")
    roles = _clean_roles(roles)
    before = {"display_name": user.display_name, "roles": user.role_names}
    removing_admin = Role.ADMIN.value in before["roles"] and Role.ADMIN.value not in roles
    if removing_admin and user.is_active and _active_admin_count() <= 1:
        raise ValidationFailed("At least one active admin is required.")
    if removing_admin and user.id == actor.id:
        raise ValidationFailed("You cannot remove your own admin role.")
    user.display_name = display_name
    user.set_roles(roles)
    after = {"display_name": display_name, "roles": roles}
    if before != after:
        audit.record("user_updated", "user", user.id, before=before, after=after, user=actor)
    db.session.commit()


def reset_password(actor: User, user: User) -> str:
    _require_admin(actor)
    temp = generate_temporary_password()
    user.set_password(temp)
    user.must_change_password = True
    user.failed_attempts = 0
    user.locked_until = None
    user.session_version += 1
    audit.record("password_reset", "user", user.id, user=actor)
    db.session.commit()
    return temp


def set_active(actor: User, user: User, active: bool) -> None:
    _require_admin(actor)
    if user.is_active == active:
        return
    if not active:
        if user.id == actor.id:
            raise ValidationFailed("You cannot deactivate your own account.")
        if user.has_role(Role.ADMIN) and _active_admin_count() <= 1:
            raise ValidationFailed("At least one active admin is required.")
    user.is_active = active
    user.session_version += 1
    audit.record("user_activated" if active else "user_deactivated", "user", user.id, user=actor)
    db.session.commit()
