"""JSON endpoints: the health check (Docker, monitoring) and the data behind the grids on the screens."""

import os
from datetime import date

from flask import Blueprint, abort, current_app, jsonify, request
from flask_login import login_required
from sqlalchemy import text

from app.extensions import csrf, db
from app.models import EngineRunKind, MappingVersion
from app.services import mapping, matching, results

bp = Blueprint("api", __name__, url_prefix="/api")
csrf.exempt(bp)  # read-only endpoints here; modifying JSON endpoints live in protected blueprints


@bp.route("/health")
def health():
    """Readiness for Docker and monitoring: the database answers, the file store is writable and, when
    background jobs go through a queue, the queue answers. No sign-in; no business data in the reply."""
    checks = {"database": _database_status(), "storage": _storage_status(), "queue": _queue_status()}
    healthy = all(value in ("ok", "not used") for value in checks.values())
    return jsonify({"status": "ok" if healthy else "degraded", **checks}), 200 if healthy else 503


def _database_status() -> str:
    try:
        db.session.execute(text("SELECT 1"))
        return "ok"
    except Exception:  # noqa: BLE001
        db.session.rollback()
        return "unavailable"


def _storage_status() -> str:
    folder = current_app.config["STORAGE_DIR"]
    return "ok" if folder.is_dir() and os.access(folder, os.W_OK) else "unavailable"


def _queue_status() -> str:
    if current_app.config["CELERY"].get("task_always_eager"):
        return "not used"
    try:
        with current_app.extensions["celery"].connection_for_write() as connection:
            connection.ensure_connection(max_retries=1, timeout=2)
        return "ok"
    except Exception:  # noqa: BLE001
        return "unavailable"


# ---------------------------------------------------------------- data for the screens (read-only, signed in)


def _engine_run(sd: date):
    run = results.get_run(sd)
    engine_run = results.current_match(run) if run else None
    if engine_run is None:
        abort(404)
    return engine_run


@bp.route("/runs/<sd:sd>/trades")
@login_required
def trades(sd: date):
    side = request.args.get("side", "RED")
    if side not in results.SIDE_LABELS:
        abort(400)
    engine_run = _engine_run(sd)
    return jsonify(
        rows=results.trades_json(engine_run.run, engine_run, side),
        status_colours=results.STATUS_COLOURS,
    )


@bp.route("/runs/<sd:sd>/trades/<side>/<trans_number>")
@login_required
def trade_detail(sd: date, side: str, trans_number: str):
    if side not in results.SIDE_LABELS:
        abort(400)
    engine_run = _engine_run(sd)
    detail = results.trade_detail(engine_run, side, trans_number, engine_run.run)
    if detail is None:
        abort(404)
    return jsonify(detail)


@bp.route("/runs/<sd:sd>/sheets/<key>")
@login_required
def sheet(sd: date, key: str):
    """A stored sheet of the current matching result, or of the current close with ?of=close."""
    if request.args.get("of") == "close":
        run = results.get_run(sd)
        engine_run = results.current_close(run) if run else None
        if engine_run is None:
            abort(404)
    else:
        engine_run = _engine_run(sd)
    found = results.sheet(engine_run, key)
    if found is None:
        abort(404)
    return jsonify(results.sheet_json(*found))


@bp.route("/mapping/<int:version_id>/sheets/<int:index>")
@login_required
def mapping_sheet(version_id: int, index: int):
    version = db.session.get(MappingVersion, version_id)
    if version is None:
        abort(404)
    tables = mapping.tables(version)
    if not 0 <= index < len(tables):
        abort(404)
    t = tables[index]
    return jsonify(title=t.name, columns=list(t.columns), rows=[{"values": list(r)} for r in t.rows])


@bp.errorhandler(400)
@bp.errorhandler(404)
def json_error(error):
    return jsonify(error=error.description if hasattr(error, "description") else "Error"), error.code


@bp.route("/runs/<sd:sd>/matching")
@login_required
def matching_status(sd: date):
    """Progress of the latest matching run of the SD (polled by the inputs page, US-10)."""
    run = results.get_run(sd)
    if run is None:
        abort(404)
    data = matching.status_json(matching.latest(run))
    if data.get("finished") and data.get("status") == "succeeded":
        from app.blueprints.workspace import next_url

        data["next_url"] = next_url(run)
    return jsonify(data)


@bp.route("/runs/<sd:sd>/closing")
@login_required
def closing_status(sd: date):
    """Progress of the latest close of the SD (polled by the Close page)."""
    run = results.get_run(sd)
    if run is None:
        abort(404)
    return jsonify(matching.status_json(matching.latest(run, EngineRunKind.CLOSE)))
