"""Home page (US-02, US-05; change #5): latest SD by stage, open items, tasks, trend, recent runs."""

from __future__ import annotations

from typing import Any

from flask import Blueprint, render_template, url_for
from flask_login import current_user, login_required
from sqlalchemy import select

from app.extensions import db
from app.models import Role, Run, RunStatus
from app.services import results

bp = Blueprint("home", __name__)

OPEN_STATUSES = {RunStatus.PROCESSED.value, RunStatus.RETURNED.value, RunStatus.CLOSED.value}


@bp.route("/")
@login_required
def index():
    recent = results.runs_with_figures(select(Run).order_by(Run.sd.desc()).limit(5))
    latest, latest_figures = recent[0] if recent else (None, None)
    awaiting_review = list(
        db.session.scalars(select(Run).where(Run.status == RunStatus.SUBMITTED.value).order_by(Run.sd))
    )
    open_by_status = {}
    breakdown: dict[str, Any] = {"stages": {}, "default": None}
    if latest is not None:
        engine_run = results.current_match(latest)
        open_by_status = results.not_finalised_by_status(latest, engine_run) if engine_run else {}
        breakdown = results.stage_breakdown(latest)
        for stage in breakdown["stages"].values():
            for row in (stage or {}).get("rows", []):
                args = {"sd": latest.sd, "side": row["side"]}
                if row["status"]:
                    args["status"] = row["status"]
                row["url"] = url_for("workspace.results_page", **args)

    tasks = []
    if current_user.has_role(Role.MAKER):
        open_runs = results.runs_with_figures(
            select(Run).where(Run.status.in_(OPEN_STATUSES)).order_by(Run.sd.desc()).limit(10)
        )
        for run, figures in open_runs:
            if run.status == RunStatus.RETURNED.value:
                tasks.append({"run": run, "text": "returned to maker", "action": "Open"})
            elif figures.not_finalised:
                tasks.append(
                    {
                        "run": run,
                        "text": f"{figures.not_finalised} transactions not finalised",
                        "action": "Resolve",
                    }
                )
    if current_user.has_role(Role.CHECKER):
        for run in awaiting_review:
            maker = run.maker.display_name if run.maker else "maker"
            tasks.append({"run": run, "text": f"submitted by {maker}, awaiting review", "action": "Review"})

    return render_template(
        "home/index.html",
        latest=latest,
        latest_figures=latest_figures,
        open_by_status=open_by_status,
        awaiting_review=awaiting_review,
        tasks=tasks,
        recent=recent,
        breakdown=breakdown,
        stage_labels={"inputs": "Inputs", "match": "Matching", "close": "Close"},
        series=results.auto_match_series(),
    )
