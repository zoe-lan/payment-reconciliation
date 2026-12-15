"""Account management screen (US-23), admin only."""

from __future__ import annotations

from flask import Blueprint, abort, flash, redirect, render_template, url_for
from flask_login import current_user
from sqlalchemy import select

from app.extensions import db
from app.forms import ConfirmForm, UserForm
from app.models import Role, User
from app.services import users as user_service
from app.services.errors import ValidationFailed
from app.services.permissions import roles_required

bp = Blueprint("users", __name__, url_prefix="/users")


def _get_user(user_id: int) -> User:
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)
    return user


@bp.route("")
@roles_required(Role.ADMIN)
def index():
    users = db.session.scalars(select(User).order_by(User.is_active.desc(), User.display_name)).all()
    return render_template("users/index.html", users=users, confirm=ConfirmForm())


@bp.route("/new", methods=["GET", "POST"])
@roles_required(Role.ADMIN)
def create():
    form = UserForm()
    if form.validate_on_submit():
        try:
            user, temp = user_service.create_user(
                current_user, form.username.data or "", form.display_name.data or "", form.roles.data or []
            )
        except ValidationFailed as exc:
            flash(str(exc), "danger")
        else:
            return render_template("users/temp_password.html", user=user, temp_password=temp)
    return render_template("users/form.html", form=form, user=None)


@bp.route("/<int:user_id>", methods=["GET", "POST"])
@roles_required(Role.ADMIN)
def edit(user_id: int):
    user = _get_user(user_id)
    form = UserForm(obj=user)
    if not form.is_submitted():
        form.roles.data = user.role_names
    form.username.data = user.username  # username cannot change
    if form.validate_on_submit():
        try:
            user_service.update_user(current_user, user, form.display_name.data or "", form.roles.data or [])
        except ValidationFailed as exc:
            flash(str(exc), "danger")
        else:
            flash("Saved.", "success")
            return redirect(url_for("users.index"))
    return render_template("users/form.html", form=form, user=user, confirm=ConfirmForm())


@bp.route("/<int:user_id>/reset-password", methods=["POST"])
@roles_required(Role.ADMIN)
def reset_password(user_id: int):
    user = _get_user(user_id)
    if not ConfirmForm().validate_on_submit():
        abort(400)
    temp = user_service.reset_password(current_user, user)
    return render_template("users/temp_password.html", user=user, temp_password=temp)


@bp.route("/<int:user_id>/deactivate", methods=["POST"])
@roles_required(Role.ADMIN)
def deactivate(user_id: int):
    return _set_active(user_id, False)


@bp.route("/<int:user_id>/activate", methods=["POST"])
@roles_required(Role.ADMIN)
def activate(user_id: int):
    return _set_active(user_id, True)


def _set_active(user_id: int, active: bool):
    user = _get_user(user_id)
    if not ConfirmForm().validate_on_submit():
        abort(400)
    try:
        user_service.set_active(current_user, user, active)
    except ValidationFailed as exc:
        flash(str(exc), "danger")
    else:
        flash("Activated." if active else "Deactivated.", "success")
    return redirect(url_for("users.index"))
