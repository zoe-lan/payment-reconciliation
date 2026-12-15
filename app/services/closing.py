"""Running the close from the web (US-11, US-24, US-25).

The close uses the same input files as the matching result it closes, with the P&R record replaced by the
final P&R (every trade's final status written in). It runs run_close.py as a separate
process, like matching, and saves the Closing workbook and the Outstanding Report draft.
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from flask import current_app

from app.engine_adapter import final_pnr, runner
from app.engine_adapter.closing_workbook import ParsedClosing, read_closing_workbook
from app.engine_adapter.result_workbook import ResultFileError
from app.extensions import db
from app.models import (
    EngineRun,
    EngineRunKind,
    EngineRunStatus,
    OutstandingKind,
    OutstandingVersion,
    Run,
    User,
    utcnow,
)
from app.services import (
    audit,
    decisions,
    edit_lock,
    finals,
    inputs,
    matching,
    pnr_copies,
    results,
    run_workflow,
    storage,
)
from app.services.errors import ConflictError, ValidationFailed
from app.services.matching import VERSION_FIELDS
from app.services.run_workflow import Action

logger = logging.getLogger(__name__)

DOWNLOADS = {
    "result": "Result file",
    "closing": "Closing file",
    "outstanding_draft": "Outstanding draft",
    "pnr": "Final P&R",
}


@dataclass
class CloseChecks:
    blockers: list[str]
    not_final: int = 0
    late_open: int = 0

    @property
    def ready(self) -> bool:
        return not self.blockers


def checks(run: Run) -> CloseChecks:
    blockers: list[str] = []
    match = results.current_match(run)
    if match is None:
        return CloseChecks(["Run matching first"])
    if finals.pnr_used(run, match) is None:
        blockers.append("The P&R record changed or was not uploaded: run matching again")
        return CloseChecks(blockers)
    open_trades = finals.not_final(run, match)
    if open_trades:
        blockers.append(f"{len(open_trades)} trade{'s' if len(open_trades) != 1 else ''} not final")
    open_late = decisions.open_late(run, match)
    if open_late:
        n = len(open_late)
        blockers.append(f"{n} late payment{'s' if n != 1 else ''} to confirm")
    return CloseChecks(blockers, len(open_trades), len(open_late))


def start(run: Run, user: User) -> EngineRun:
    run_workflow.check(run, Action.RUN_CLOSE, user)
    edit_lock.touch(run, user)
    if matching.active(run) is not None:
        raise ConflictError("The engine is already running for this SD.")
    found = checks(run)
    if not found.ready:
        raise ValidationFailed("Cannot close yet: " + "; ".join(found.blockers) + ".")
    match = results.current_match(run)
    if match is None:
        raise ValidationFailed("Run matching first.")
    engine_run = EngineRun(
        run_id=run.id,
        kind=EngineRunKind.CLOSE.value,
        status=EngineRunStatus.QUEUED.value,
        progress=0,
        message="Waiting to start",
        requested_by_id=user.id,
        **{field: getattr(match, field) for field in VERSION_FIELDS.values()},
    )
    db.session.add(engine_run)
    db.session.flush()
    audit.record(
        "closing_requested",
        "engine_run",
        engine_run.id,
        run=run,
        after={"matching": match.id, "files": finals.files_used(match)},
        user=user,
    )
    db.session.commit()

    from app.tasks.jobs import run_close

    engine_run_id = engine_run.id
    task = run_close.delay(engine_run_id)
    engine_run = matching.reload(engine_run_id)
    if engine_run.task_id is None and getattr(task, "id", None):
        engine_run.task_id = str(task.id)[:64]
        db.session.commit()
    return engine_run


def execute(engine_run_id: int) -> None:
    """The background job. Only a queued close is run."""
    engine_run = db.session.get(EngineRun, engine_run_id)
    if engine_run is None or engine_run.status != EngineRunStatus.QUEUED.value:
        return
    engine_run.status = EngineRunStatus.RUNNING.value
    engine_run.started_at = utcnow()
    engine_run.progress = 2
    engine_run.message = "Preparing the final P&R"
    db.session.commit()

    run = engine_run.run
    report = matching._progress(engine_run)
    try:
        match = results.current_match(run)
        pnr_file = finals.pnr_used(run, match) if match else None
        if match is None or pnr_file is None:
            raise runner.EngineRunError("The matching result or its P&R record is no longer current.")
        files = inputs.run_files(run, matching.versions_used(engine_run))
        work = storage.root() / "work" / str(engine_run.id)
        if work.exists():
            shutil.rmtree(work)
        name = runner.PR_FILENAME.format(sd=runner.sd_text(run.sd))
        final = final_pnr.write_final_pnr(files.pnr, work / "final" / name, finals.writes_for_close(run, match))
        files.pnr = final
        for note in pnr_copies.prepare(run, files, work, with_confirmations=True):
            logger.warning("close %s: %s", engine_run_id, note)
        config = runner.prepare_work_folder(
            current_app.config["ENGINE_CONFIG"], work, files, storage.root() / "cache" / "engine"
        )
        closing, draft = runner.run_close(
            run.sd,
            config,
            timeout=current_app.config["ENGINE_TIMEOUT_SECONDS"],
            progress=report,
            log=lambda line: logger.info("close %s: %s", engine_run_id, line),
        )
        report(94, "Saving the results")
        if draft is None:
            raise runner.EngineRunError("The close wrote no Outstanding Report draft: some trades are not final.")
        named = draft.with_name(inputs.outstanding_report_name(run, " - DRAFT"))
        if named != draft:  # the engine writes one fixed code in the draft's name
            draft = draft.replace(named)
        parsed = read_closing_workbook(closing)
        user = db.session.get(User, engine_run.requested_by_id) if engine_run.requested_by_id else None
        _save(run, engine_run, parsed, [closing, draft, final], user)
        db.session.commit()
    except (runner.EngineRunError, ResultFileError) as err:
        db.session.rollback()
        engine_run = db.session.get(EngineRun, engine_run_id)
        matching._fail(engine_run, str(err))
        db.session.commit()
    except Exception:
        logger.exception("close %s failed", engine_run_id)
        db.session.rollback()
        engine_run = db.session.get(EngineRun, engine_run_id)
        matching._fail(engine_run, "Program error: the details are in the application log.")
        db.session.commit()


def _save(run: Run, engine_run: EngineRun, parsed: ParsedClosing, files: list[Path | None], user: User | None) -> None:
    results.save_sheets(engine_run, parsed.sheets)
    stored = [storage.save_output(run.sd, engine_run.id, f) for f in files if f is not None]
    for earlier in run.engine_runs:
        if earlier is not engine_run and earlier.kind == EngineRunKind.CLOSE.value and not earlier.superseded:
            earlier.superseded = True
    sgd, usd = parsed.balances.get("SGD"), parsed.balances.get("USD")
    run.sgd_difference = sgd.difference if sgd else None
    run.usd_difference = usd.difference if usd else None
    db.session.add(
        OutstandingVersion(
            run_id=run.id,
            kind=OutstandingKind.DRAFT.value,
            engine_run_id=engine_run.id,
            sgd_difference=run.sgd_difference,
            usd_difference=run.usd_difference,
            created_by_id=engine_run.requested_by_id,
        )
    )
    engine_run.status = EngineRunStatus.SUCCEEDED.value
    engine_run.progress = 100
    engine_run.message = "Finished"
    engine_run.finished_at = utcnow()
    run_workflow.record_close(run, user)
    audit.record(
        "closing_finished",
        "engine_run",
        engine_run.id,
        run=run,
        after={
            "files": [p.name for p in stored],
            "sgd_difference": str(run.sgd_difference) if run.sgd_difference is not None else None,
            "usd_difference": str(run.usd_difference) if run.usd_difference is not None else None,
            "deleted_automatically": parsed.deleted,
        },
        user=user,
    )


def output_file(run: Run, kind: str) -> Path | None:
    """A file produced for the run: the result workbook, or one of the latest close's files."""
    if kind == "result":
        match = results.current_match(run)
        found = storage.outputs(run.sd, match.id) if match else []
        return next((p for p in found if p.name.startswith("Recon Result")), None)
    close = results.current_close(run)
    if close is None:
        return None
    found = storage.outputs(run.sd, close.id)
    if kind == "closing":
        return next((p for p in found if p.name.startswith("Closing")), None)
    if kind == "outstanding_draft":
        return next((p for p in found if p.name.endswith("- DRAFT.xlsx")), None)
    if kind == "pnr":
        return next((p for p in found if p.name.startswith("Payment and Reconciliation")), None)
    return None


def summary(run: Run) -> dict[str, Any]:
    """Facts of the latest close for the Close page (balances, rows deleted, items to check)."""
    close = results.current_close(run)
    if close is None:
        return {}
    found = results.sheet(close, "closing_summary")
    facts: dict[str, Any] = {"engine_run": close, "balances": [], "deleted": None, "please_check": []}
    if not found:
        return facts
    _, rows = found
    checking = False
    for row in rows:
        values = row.data.get("values", [])
        first = str(values[0]) if values and values[0] is not None else ""
        second = str(values[1]) if len(values) > 1 and values[1] is not None else ""
        if first.startswith("Deleted automatically today"):
            facts["deleted"] = {"text": first, "detail": second if second != "none" else ""}
        elif first in {"SGD", "USD"} and "difference" in second:
            facts["balances"].append({"currency": first, "text": second, "balanced": "(balanced)" in second})
        elif first == "Please check":
            checking = True
            continue
        if checking:
            if first:
                checking = False
            elif second:
                facts["please_check"].append(second)
    return facts
