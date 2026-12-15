"""Sign in, sign out, change password (US-01)."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user
from werkzeug.exceptions import HTTPException

from app.extensions import db
from app.forms import ChangePasswordForm, LoginForm
from app.models import EditLock
from app.services import audit
from app.services import auth as auth_service
from app.services.errors import ValidationFailed

bp = Blueprint("auth", __name__)


def _safe_next(target: str | None) -> str:
    """Where to go after sign-in: the page in `next` when it is a page of this application, else Home.

    The address is rebuilt from the matched route, never passed on as given, so a crafted value (another
    host, "//host", "/\\host", a static file) cannot send the user elsewhere."""
    home = url_for("home.index")
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return home
    parts = urlsplit(target)
    routes = current_app.url_map.bind_to_environ(request.environ)
    try:
        endpoint, values = routes.match(parts.path, method="GET")
    except HTTPException:
        return home
    if endpoint == "static":
        return home
    # Query arguments go back through url_for; names starting with "_" (_external, _scheme...) would steer
    # url_for itself, so they are dropped.
    query: dict[str, Any] = {
        key: items for key, items in parse_qs(parts.query).items() if not key.startswith("_") and key not in values
    }
    return url_for(endpoint, **values, **query)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("home.index"))
    form = LoginForm()
    if form.validate_on_submit():
        result = auth_service.authenticate(form.username.data or "", form.password.data or "")
        if result.outcome == auth_service.LoginOutcome.OK:
            session.clear()
            login_user(result.user)
            return redirect(_safe_next(request.args.get("next")))
        if result.outcome == auth_service.LoginOutcome.LOCKED:
            flash("Account locked. Try again later.", "danger")
        else:
            flash("Invalid username or password.", "danger")
    return render_template("auth/login.html", form=form)


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    audit.record("logout", "user", current_user.id)
    db.session.query(EditLock).filter_by(user_id=current_user.id).delete()  # free the SDs the user had open
    db.session.commit()
    logout_user()
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/account/password", methods=["GET", "POST"])
@login_required
def change_password():
    form = ChangePasswordForm()
    if form.validate_on_submit():
        user = current_user._get_current_object()
        try:
            auth_service.change_password(user, form.current_password.data or "", form.new_password.data or "")
        except ValidationFailed as exc:
            flash(str(exc), "danger")
        else:
            login_user(user)  # session_version changed; refresh this session
            flash("Password changed.", "success")
            return redirect(url_for("home.index"))
    return render_template("auth/change_password.html", form=form)
