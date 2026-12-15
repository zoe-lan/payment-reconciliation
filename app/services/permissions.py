"""Role checks for views. The service layer repeats run-level checks (maker is not checker,
locked runs, edit locks) so a crafted request is refused even without the button (US-19)."""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import ParamSpec, TypeVar

from flask import abort
from flask_login import current_user, login_required

from app.models import Role

P = ParamSpec("P")
R = TypeVar("R")


def roles_required(*roles: Role | str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorator(view: Callable[P, R]) -> Callable[P, R]:
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            if not current_user.has_role(*roles):
                abort(403)
            return view(*args, **kwargs)

        checked: Callable[P, R] = wraps(view)(login_required(wrapper))
        return checked

    return decorator
