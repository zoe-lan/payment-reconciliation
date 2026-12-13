"""Runs list (US-02): one row per SD with its figures, filterable by status, SD range and maker;
starting a new run (US-08)."""

from __future__ import annotations

from datetime import date

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import select

from app.extensions import db
from app.models import Role, Run, RunStatus, User, UserRole
from app.services import results, runs
from app.services.errors import ValidationFailed
from app.services.permissions import roles_required

bp = Blueprint("runs", __name__, url_prefix="/runs")


def _date_arg(name: str) -> date | None:
    try:
        return date.fromisoformat(request.args.get(name, ""))
    except ValueError:
        return None


@bp.route("")
@login_required
def index():
    status = request.args.get("status", "")
    sd_from, sd_to = _date_arg("sd_from"), _date_arg("sd_to")
    maker = request.args.get("maker", type=int)

    stmt = select(Run).order_by(Run.sd.desc())
    if status in {s.value for s in RunStatus}:
        stmt = stmt.where(Run.status == status)
    if sd_from:
        stmt = stmt.where(Run.sd >= sd_from)
    if sd_to:
        stmt = stmt.where(Run.sd <= sd_to)
    if maker:
        stmt = stmt.where(Run.maker_id == maker)

    makers = db.session.scalars(
        select(User).join(UserRole).where(UserRole.role == Role.MAKER.value).order_by(User.display_name)
    ).all()
    return render_template(
        "runs/index.html",
        runs=results.runs_with_figures(stmt),
        statuses=list(RunStatus),
        makers=makers,
        filters={"status": status, "sd_from": sd_from, "sd_to": sd_to, "maker": maker},
    )


@bp.route("/new", methods=["GET", "POST"])
@roles_required(Role.MAKER)
def new():
    error = None
    sd = _date_arg("sd")
    if request.method == "POST":
        try:
            sd = date.fromisoformat(request.form.get("sd", ""))
        except ValueError:
            sd, error = None, "Enter the settlement date."
        if sd is not None:
            try:
                run, created = runs.create(sd, current_user)
                db.session.commit()
            except ValidationFailed as err:
                db.session.rollback()
                error = str(err)
            else:
                if not created:
                    flash(f"SD {sd:%d %b %Y} already exists.", "info")
                return redirect(url_for("workspace.inputs_page", sd=run.sd))
    return render_template(
        "runs/new.html", sd=sd or runs.suggested_sd(date.today()), error=error
    ), 400 if error else 200
