"""Running matching from the web (US-10, US-27): start a run, execute it in the background, report progress.

start() checks and queues the run; the Celery task calls execute(), which prepares the work folder, runs
the engine as a separate process and saves the result. Progress is written to
engine_run as the engine reports its stages; the page polls it (ADR-007).
"""

from __future__ import annotations

import logging
import shutil
from datetime import timedelta
from typing import Any

from flask import current_app
from sqlalchemy import select

from app.engine_adapter import runner
from app.extensions import db
from app.models import (
    EngineRun,
    EngineRunKind,
    EngineRunStatus,
    MappingKind,
    MappingVersion,
    Run,
    User,
    utcnow,
)
from app.services import audit, edit_lock, inputs, prerun, results, run_workflow, storage
from app.services.errors import ConflictError, ValidationFailed, WorkflowError
from app.services.run_workflow import Action

logger = logging.getLogger(__name__)

ACTIVE = (EngineRunStatus.QUEUED.value, EngineRunStatus.RUNNING.value)
# A queued or running execution older than this has lost its worker (the time limit is 11 minutes)
STALE_AFTER = timedelta(minutes=15)
VERSION_FIELDS = {
    MappingKind.DEALER_MAPPING: "dealer_mapping_version_id",
    MappingKind.FUND_MATRIX: "fund_matrix_version_id",
    MappingKind.FUND_HOLIDAY: "fund_holiday_version_id",
}


def latest(run: Run, kind: EngineRunKind = EngineRunKind.MATCH) -> EngineRun | None:
    """The most recent execution of the given kind, whatever its outcome."""
    stmt = (
        select(EngineRun)
        .where(EngineRun.run_id == run.id, EngineRun.kind == kind.value)
        .order_by(EngineRun.id.desc())
        .limit(1)
    )
    return db.session.scalars(stmt).first()


def active(run: Run) -> EngineRun | None:
    """The execution (matching or close) still queued or running, if any. One that has gone quiet is
    marked failed: only one engine run per SD at a time."""
    stmt = select(EngineRun).where(EngineRun.run_id == run.id, EngineRun.status.in_(ACTIVE))
    for engine_run in db.session.scalars(stmt.order_by(EngineRun.id.desc())):
        since = engine_run.started_at or engine_run.queued_at
        if utcnow() - since <= STALE_AFTER:
            return engine_run
        _fail(engine_run, "The run stopped without finishing (no response from the worker).")
        db.session.commit()
    return None


def start(run: Run, user: User) -> EngineRun:
    """Queue matching for the run. Raises when the user, the run status or the inputs do not allow it."""
    run_workflow.check(run, Action.RUN_MATCHING, user)
    edit_lock.touch(run, user)
    if active(run) is not None:
        raise ConflictError("The engine is already running for this SD.")
    checks = prerun.run_checks(run)
    if not checks.ready:
        raise ValidationFailed("Cannot run yet: " + "; ".join(checks.blockers) + ".")
    active_versions = inputs.reference_versions()
    missing = [kind.value for kind, version in active_versions.items() if version is None]
    if missing:
        raise ValidationFailed("No active version of: " + ", ".join(missing) + ".")
    versions = {kind: version for kind, version in active_versions.items() if version is not None}
    engine_run = EngineRun(
        run_id=run.id,
        kind=EngineRunKind.MATCH.value,
        status=EngineRunStatus.QUEUED.value,
        progress=0,
        message="Waiting to start",
        requested_by_id=user.id,
        **{field: versions[kind].id for kind, field in VERSION_FIELDS.items()},
    )
    db.session.add(engine_run)
    db.session.flush()
    audit.record(
        "matching_requested",
        "engine_run",
        engine_run.id,
        run=run,
        after={"files": inputs.manifest(inputs.files_for(run))},
        user=user,
    )
    db.session.commit()

    from app.tasks.jobs import run_matching

    engine_run_id = engine_run.id
    task = run_matching.delay(engine_run_id)  # without Redis (eager mode) this runs to the end here
    engine_run = reload(engine_run_id)
    if engine_run.task_id is None and getattr(task, "id", None):
        engine_run.task_id = str(task.id)[:64]
        db.session.commit()
    return engine_run


def _progress(engine_run: EngineRun) -> runner.ProgressFn:
    def report(percent: int, message: str) -> None:
        engine_run.progress = max(engine_run.progress or 0, min(percent, 99))
        engine_run.message = message[:255]
        db.session.commit()

    return report


def versions_used(engine_run: EngineRun) -> dict[MappingKind, MappingVersion]:
    """The reference-file versions recorded on the engine run."""
    found: dict[MappingKind, MappingVersion] = {}
    for kind, field in VERSION_FIELDS.items():
        version = db.session.get(MappingVersion, getattr(engine_run, field))
        if version is None:
            raise runner.EngineRunError(f"The {kind.value} version recorded for this run is missing.")
        found[kind] = version
    return found


def reload(engine_run_id: int) -> EngineRun:
    """The engine run as stored now (the background job may have changed it)."""
    engine_run = db.session.get(EngineRun, engine_run_id)
    if engine_run is None:
        raise WorkflowError(f"Engine run {engine_run_id} no longer exists.")
    db.session.refresh(engine_run)
    return engine_run


def _fail(engine_run: EngineRun | None, reason: str) -> None:
    if engine_run is None:  # the run was removed while the engine worked
        return
    engine_run.status = EngineRunStatus.FAILED.value
    engine_run.error = reason[:4000]
    engine_run.message = (reason.strip().splitlines() or ["Failed"])[0][:255]
    engine_run.finished_at = utcnow()
    audit.record(
        "closing_failed" if engine_run.kind == EngineRunKind.CLOSE.value else "matching_failed",
        "engine_run",
        engine_run.id,
        run=engine_run.run,
        after={"reason": engine_run.message},
        user=db.session.get(User, engine_run.requested_by_id) if engine_run.requested_by_id else None,
    )


def execute(engine_run_id: int) -> None:
    """The background job. Safe to call twice: only a queued execution is run."""
    engine_run = db.session.get(EngineRun, engine_run_id)
    if engine_run is None or engine_run.status != EngineRunStatus.QUEUED.value:
        return
    engine_run.status = EngineRunStatus.RUNNING.value
    engine_run.started_at = utcnow()
    engine_run.progress = 2
    engine_run.message = "Preparing the input files"
    db.session.commit()

    run = engine_run.run
    report = _progress(engine_run)
    try:
        files = inputs.run_files(run, versions_used(engine_run))
        work = storage.root() / "work" / str(engine_run.id)
        if work.exists():
            shutil.rmtree(work)
        from app.services import pnr_copies

        pnr_copies.prepare(run, files, work, with_confirmations=False)
        config = runner.prepare_work_folder(
            current_app.config["ENGINE_CONFIG"], work, files, storage.root() / "cache" / "engine"
        )
        result = runner.run_matching(
            run.sd,
            config,
            timeout=current_app.config["ENGINE_TIMEOUT_SECONDS"],
            progress=report,
            log=lambda line: logger.info("engine run %s: %s", engine_run_id, line),
        )
        report(94, "Saving the results")
        user = db.session.get(User, engine_run.requested_by_id) if engine_run.requested_by_id else None
        results.import_result(
            result,
            sd=run.sd,
            user=user,
            engine_run=engine_run,
            message="Finished",
            action="matching_finished",
        )
        db.session.commit()
    except runner.EngineRunError as err:
        db.session.rollback()
        engine_run = db.session.get(EngineRun, engine_run_id)
        _fail(engine_run, str(err))
        db.session.commit()
    except Exception:
        logger.exception("engine run %s failed", engine_run_id)
        db.session.rollback()
        engine_run = db.session.get(EngineRun, engine_run_id)
        _fail(engine_run, "Program error: the details are in the application log.")
        db.session.commit()


def status_json(engine_run: EngineRun | None) -> dict[str, Any]:
    if engine_run is None:
        return {"status": None}
    return {
        "id": engine_run.id,
        "status": engine_run.status,
        "progress": engine_run.progress,
        "message": engine_run.message,
        "error": engine_run.error if engine_run.status == EngineRunStatus.FAILED.value else None,
        "finished": engine_run.status not in ACTIVE,
    }
