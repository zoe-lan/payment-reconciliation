"""Final Outstanding Report (US-26).

The close writes a draft. The maker downloads it, adjusts it in Excel and uploads the final report. The
system reads it with the close's own reader, checks the SGD and USD totals against the Bank Statement closing
balance and the yellow cells, and lists every difference from the draft; each difference needs a reason
before the run can be submitted. A final report belongs to the close it was compared with: after the close
is run again, the final report is uploaded again.
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select
from werkzeug.datastructures import FileStorage

from app.engine_adapter import outstanding_file
from app.extensions import db
from app.models import (
    EngineRun,
    FileType,
    OutstandingDiff,
    OutstandingKind,
    OutstandingVersion,
    Role,
    Run,
    RunStatus,
    User,
    utcnow,
)
from app.services import audit, closing, edit_lock, inputs, matching, results, run_workflow, storage
from app.services.errors import ConflictError, PermissionDenied, ValidationFailed, WorkflowError

MAX_REASON = 2000
ZERO = Decimal("0.00")
CHANGE_LABELS = {"added": "Added", "removed": "Removed", "changed": "Changed"}


def versions(run: Run, kind: OutstandingKind) -> list[OutstandingVersion]:
    stmt = (
        select(OutstandingVersion)
        .where(OutstandingVersion.run_id == run.id, OutstandingVersion.kind == kind.value)
        .order_by(OutstandingVersion.id.desc())
    )
    return list(db.session.scalars(stmt))


def latest_final(run: Run) -> OutstandingVersion | None:
    found = versions(run, OutstandingKind.FINAL)
    return found[0] if found else None


def is_current(version: OutstandingVersion | None, run: Run) -> bool:
    close = results.current_close(run)
    return version is not None and close is not None and version.engine_run_id == close.id


def missing_reasons(version: OutstandingVersion) -> int:
    return sum(1 for d in version.diffs if not (d.reason or "").strip())


@dataclass
class FinalState:
    """What Submit needs from the final Outstanding Report (US-17)."""

    problems: list[str]

    @property
    def ready(self) -> bool:
        return not self.problems


def state(run: Run) -> FinalState:
    version = latest_final(run)
    if version is None:
        return FinalState(["Save the final Outstanding Report"])
    if not is_current(version, run):
        return FinalState(["Save the final Outstanding Report again (the close was run again)"])
    problems = []
    if version.sgd_difference != ZERO or version.usd_difference != ZERO:
        problems.append("The final Outstanding Report does not balance")
    to_fill = len((version.validation or {}).get("to_fill", []))
    if to_fill:
        problems.append(f"{to_fill} yellow cell{'s' if to_fill != 1 else ''} still empty in the final report")
    missing = missing_reasons(version)
    if missing:
        problems.append(f"{missing} difference{'s' if missing != 1 else ''} from the draft without a reason")
    return FinalState(problems)


def can_upload(run: Run, user: User) -> bool:
    try:
        _check_upload(run, user, take_lock=False)
    except (PermissionDenied, WorkflowError, ValidationFailed, ConflictError):
        return False
    return edit_lock.held_by_other(run, user) is None


def _check_upload(run: Run, user: User, *, take_lock: bool = True) -> EngineRun:
    if not user.has_role(Role.MAKER):
        raise PermissionDenied("Only a maker can upload the final Outstanding Report.")
    run_workflow.ensure_editable(run)
    if run.status not in {RunStatus.CLOSED.value, RunStatus.RETURNED.value} or run.close_stale:
        raise WorkflowError("Run the close first: the final report is compared with the latest draft.")
    if matching.active(run) is not None:
        raise ConflictError("The engine is running for this SD; try again when it has finished.")
    close = results.current_close(run)
    if close is None or closing.output_file(run, "outstanding_draft") is None:
        raise WorkflowError("Run the close first.")
    if take_lock:
        edit_lock.touch(run, user)
    return close


def _bank_statement_path(run: Run) -> Path:
    uses = inputs.files_for(run)[FileType.BANK_STATEMENT]
    if not uses:
        raise ValidationFailed("The Bank Statement report of this SD is not in the system.")
    return storage.resolve(uses[0].file.stored_path)


def upload_final(run: Run, file: FileStorage, user: User) -> OutstandingVersion:
    """Check and store the final report and its differences from the draft. The caller commits."""
    close = _check_upload(run, user)
    name = Path((file.filename or "").replace("\\", "/")).name[:255] or "Outstanding Report.xlsx"
    if Path(name).suffix.lower() not in {".xlsx", ".xlsm"}:
        raise ValidationFailed("Upload the report as an Excel file (.xlsx).")
    folder = temp_folder()
    try:
        temp = folder / f"final{storage.safe_suffix(name)}"
        file.save(temp)
        return store_final(run, close, temp, name, user)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def temp_folder() -> Path:
    tmp_root = storage.root() / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=tmp_root))


def store_final(
    run: Run, close: EngineRun, temp: Path, name: str, user: User, *, source: str = "upload"
) -> OutstandingVersion:
    """Read, check and store a final report file (uploaded, or written from the browser editor)."""
    try:
        final = outstanding_file.read(temp)
        draft_path = closing.output_file(run, "outstanding_draft")
        if draft_path is None:
            raise outstanding_file.OutstandingFileError("The draft of this close is missing: run the close again.")
        draft = outstanding_file.read(draft_path)
    except outstanding_file.OutstandingFileError as err:
        raise ValidationFailed(str(err)) from err
    closing_balance = outstanding_file.closing_balances(_bank_statement_path(run), run.sd)
    totals = final.totals()
    difference: dict[str, Decimal | None] = {}
    for c in outstanding_file.CURRENCIES:
        balance = closing_balance.get(c)
        difference[c] = totals.get(c, ZERO) - balance if balance is not None else None
    stored = storage.store_input(temp, FileType.OUTSTANDING_FINAL, business_date=run.sd, original_name=name, user=user)

    previous = latest_final(run)
    validation = {
        "name": name,
        "totals": {c: str(v) for c, v in totals.items()},
        "closing": {c: str(v) if v is not None else None for c, v in closing_balance.items()},
        "to_fill": [list(t) for t in final.to_fill],
        "statement_dates": {c: d.isoformat() if d else None for c, d in final.statement_dates.items()},
        "rows": len(final.rows),
        "source": source,
    }
    version = OutstandingVersion(
        run_id=run.id,
        kind=OutstandingKind.FINAL.value,
        input_file_id=stored.id,
        engine_run_id=close.id,
        sgd_difference=difference["SGD"],
        usd_difference=difference["USD"],
        validation=validation,
        created_by_id=user.id,
    )
    db.session.add(version)
    db.session.flush()
    # the run's balance difference is now the final report's (Submit needs both at 0.00, US-17)
    run.sgd_difference = version.sgd_difference
    run.usd_difference = version.usd_difference
    kept = _reasons_from(previous) if previous is not None and previous.engine_run_id == close.id else {}
    for d in outstanding_file.differences(draft, final):
        reason, by, at = kept.get((d.key, d.section, d.change, repr(d.draft), repr(d.final)), (None, None, None))
        db.session.add(
            OutstandingDiff(
                outstanding_version_id=version.id,
                row_key=d.key[:255],
                section=d.section[:64],
                change_type=d.change,
                draft_value=d.draft,
                final_value=d.final,
                reason=reason,
                reason_by_id=by,
                reason_at=at,
            )
        )
    db.session.flush()
    audit.record(
        "outstanding_final_edited" if source == "web" else "outstanding_final_uploaded",
        "outstanding_version",
        version.id,
        run=run,
        after={
            "name": name,
            "sha256": stored.sha256,
            "sgd_difference": str(version.sgd_difference) if version.sgd_difference is not None else None,
            "usd_difference": str(version.usd_difference) if version.usd_difference is not None else None,
            "differences": len(version.diffs),
            "cells_to_fill": len(final.to_fill),
        },
        user=user,
    )
    return version


def _reasons_from(version: OutstandingVersion) -> dict[tuple[Any, ...], tuple[Any, ...]]:
    """Reasons already written for the same difference in the previous upload are kept."""
    return {
        (d.row_key, d.section, d.change_type, repr(d.draft_value), repr(d.final_value)): (
            d.reason,
            d.reason_by_id,
            d.reason_at,
        )
        for d in version.diffs
        if (d.reason or "").strip()
    }


def save_reasons(run: Run, reasons: dict[int, str], user: User) -> int:
    """Write the maker's reasons for differences of the latest final report. Returns how many changed."""
    if not user.has_role(Role.MAKER):
        raise PermissionDenied("Only a maker can write reasons.")
    run_workflow.ensure_editable(run)
    edit_lock.touch(run, user)
    version = latest_final(run)
    if version is None or not is_current(version, run):
        raise ValidationFailed("Save the final Outstanding Report first.")
    changed = []
    by_id = {d.id: d for d in version.diffs}
    for diff_id, text in reasons.items():
        diff = by_id.get(diff_id)
        if diff is None:
            continue
        text = (text or "").strip()
        if len(text) > MAX_REASON:
            raise ValidationFailed(f"A reason is too long (at most {MAX_REASON} characters).")
        if text == (diff.reason or ""):
            continue
        changed.append({"row": diff.row_key, "section": diff.section, "before": diff.reason, "after": text})
        diff.reason = text or None
        diff.reason_by_id = user.id if text else None
        diff.reason_at = utcnow() if text else None
    if changed:
        audit.record(
            "outstanding_reasons_saved",
            "outstanding_version",
            version.id,
            run=run,
            after={"changes": changed},
            user=user,
        )
    return len(changed)


def file_of(version: OutstandingVersion) -> tuple[Path, str] | None:
    if version.input_file_id is None:
        return None
    from app.models import InputFile

    stored = db.session.get(InputFile, version.input_file_id)
    return (storage.resolve(stored.stored_path), stored.original_name) if stored else None
