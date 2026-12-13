"""Account management rules (US-23)."""

import pytest

from app.models import Role
from app.services import users as svc
from app.services.errors import PermissionDenied, ValidationFailed


def test_only_admin_creates_users(users):
    with pytest.raises(PermissionDenied):
        svc.create_user(users["maker"], "new.user", "New User", ["viewer"])


def test_create_user_returns_temporary_password(users):
    user, temp = svc.create_user(users["admin"], "new.user", "New User", ["viewer", "bogus"])
    assert user.role_names == ["viewer"]
    assert user.must_change_password is True
    assert user.check_password(temp)


def test_duplicate_username_is_refused_case_insensitively(users):
    with pytest.raises(ValidationFailed, match="exists"):
        svc.create_user(users["admin"], "Alex.Tan", "Someone", ["maker"])


def test_at_least_one_role(users):
    with pytest.raises(ValidationFailed, match="role"):
        svc.create_user(users["admin"], "new.user", "New User", [])


def test_admin_cannot_deactivate_self_or_remove_last_admin(users):
    admin = users["admin"]
    with pytest.raises(ValidationFailed):
        svc.set_active(admin, admin, False)
    with pytest.raises(ValidationFailed):
        svc.update_user(admin, admin, "System Admin", ["viewer"])


def test_deactivate_ends_sessions(users):
    maker = users["maker"]
    version = maker.session_version
    svc.set_active(users["admin"], maker, False)
    assert maker.is_active is False and maker.session_version == version + 1


def test_reset_password_unlocks_and_forces_change(users):
    from app.models import utcnow

    maker = users["maker"]
    maker.locked_until = utcnow()
    temp = svc.reset_password(users["admin"], maker)
    assert maker.check_password(temp)
    assert maker.locked_until is None and maker.must_change_password is True


def test_roles_can_change(users, make_user):
    second_admin = make_user("admin2", [Role.ADMIN])
    svc.update_user(second_admin, users["admin"], "System Admin", ["admin", "checker"])
    assert users["admin"].role_names == ["checker", "admin"]
