"""Reports page (5.6, US-34–US-37) and its CSV exports."""

from __future__ import annotations

import csv
import io
from datetime import date, datetime
from zoneinfo import ZoneInfo

from flask import Blueprint, Response, abort, current_app, render_template, request
from flask_login import login_required

from app.services import reports

bp = Blueprint("reports", __name__, url_prefix="/reports")


def _zone() -> ZoneInfo:
    return ZoneInfo(current_app.config["DISPLAY_TIMEZONE"])


def _period() -> reports.Period:
    today: date = datetime.now(_zone()).date()
    end = reports.preset_end(today)
    return reports.period(request.args.get("from"), request.args.get("to"), request.args.get("preset"), end)


@bp.route("")
@login_required
def index():
    p = _period()
    found = reports.delays(p)
    points = reports.trend(p)
    ranked = reports.dealers(p, found)
    return render_template(
        "reports/index.html",
        period=p,
        presets=reports.PRESETS,
        delays=found,
        cnr=reports.CNR,
        dnr=reports.DNR,
        points=points,
        ranked=ranked,
        controls=reports.controls(p),
        charts=reports.chart_data(points, ranked),
        query={k: v for k, v in request.args.items() if k in {"from", "to", "preset"}},
    )


@bp.route("/<name>.csv")
@login_required
def export(name: str):
    found = reports.csv_rows(name, _period(), _zone())
    if found is None:
        abort(404)
    header, rows = found
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    writer.writerows(rows)
    return Response(
        "﻿" + out.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'},
    )
