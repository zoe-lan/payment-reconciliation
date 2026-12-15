"""Inputs of a run (US-08, US-27): uploading, the files each run uses, and the work folder handed to the
engine.

Three inputs belong to one SD and are attached to its run: the P&R record, the Bank Statement report and the
previous working day's Outstanding Report; a new upload replaces the old one. The other inputs cover
several days (transaction extracts, breakdowns, listings, rejection advices, Broker Fee): a file uploaded
for one run is also used by the runs of the following days, within the engine's look-back windows, so it is
uploaded once. The reference workbooks come from the Mapping page (the active versions).
"""

from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from flask import current_app
from sqlalchemy import Select, select
from werkzeug.datastructures import FileStorage

from app.engine_adapter import inputs as recognise
from app.engine_adapter import reference
from app.engine_adapter.runner import RunFiles
from app.extensions import db
from app.models import (
    FileType,
    InputFile,
    MappingKind,
    MappingVersion,
    OutstandingKind,
    OutstandingVersion,
    Run,
    RunInput,
    RunStatus,
    User,
)
from app.services import audit, edit_lock, mapping, run_workflow, storage
from app.services.errors import ValidationFailed

PER_RUN = (FileType.PNR, FileType.BANK_STATEMENT, FileType.PREV_OUTSTANDING)
SHARED = (
    FileType.TEE,
    FileType.PLATFORM_A,
    FileType.PLATFORM_B,
    FileType.CPF_LISTING,
    FileType.REJECTION,
    FileType.BROKER_FEE,
)
ROWS = PER_RUN + SHARED
# Files of the shared kinds are offered to a run when their date is inside this window. It is wider than the
# engine's own windows (20 working days of extracts, 25 of listings, 10 of breakdowns); the engine applies
# its windows itself, so offering more never changes a result.
WINDOW_BEFORE = timedelta(days=50)
WINDOW_AFTER = timedelta(days=7)
# Files of these kinds replace an older file of the same date (a corrected breakdown, the month's
# workbook with one more day); the others are told apart by name
SAME_DATE_REPLACES = {FileType.PLATFORM_A, FileType.PLATFORM_B, FileType.BROKER_FEE}


@dataclass
class FileUse:
    """One file a run uses, and the run it was uploaded for (own: uploaded for this run)."""

    run_input: RunInput | None
    file: InputFile
    origin_sd: date
    own: bool
    carried: bool = False  # the final Outstanding Report of an earlier SD, used without an upload (US-28)


@dataclass
class UploadResult:
    name: str
    outcome: str  # added | replaced | duplicate | rejected
    message: str
    kind: FileType | None = None


def fund_matrix_sheets() -> list[str]:
    """The Fund Matrix sheets named in the engine settings (needed to recognise a Fund Matrix)."""
    return reference.fund_matrix_sheets(current_app.config["ENGINE_CONFIG"])


# ------------------------------------------------------------------ what a run uses


def _uses(stmt: Select[RunInput, InputFile, date]) -> list[tuple[RunInput, InputFile, date]]:
    return [(use, file, sd) for use, file, sd in db.session.execute(stmt)]


def attached(run: Run, kind: FileType) -> list[RunInput]:
    stmt = (
        select(RunInput)
        .where(RunInput.run_id == run.id, RunInput.slot == kind.value)
        .order_by(RunInput.added_at, RunInput.id)
    )
    return list(db.session.scalars(stmt))


def files_for(run: Run) -> dict[FileType, list[FileUse]]:
    """The files the run would use now, per input kind."""
    result: dict[FileType, list[FileUse]] = {}
    for kind in PER_RUN:
        rows = attached(run, kind)
        result[kind] = [_use(run, ri, ri.input_file, run.sd) for ri in rows[-1:]]
    if not result[FileType.PREV_OUTSTANDING]:
        carried = carried_outstanding(run)
        result[FileType.PREV_OUTSTANDING] = [carried] if carried else []
    first, last = run.sd - WINDOW_BEFORE, run.sd + WINDOW_AFTER
    stmt = (
        select(RunInput, InputFile, Run.sd)
        .join(InputFile, RunInput.input_file_id == InputFile.id)
        .join(Run, RunInput.run_id == Run.id)
        .where(
            RunInput.slot.in_([k.value for k in SHARED]),
            InputFile.business_date.is_not(None),
            InputFile.business_date >= first,
            InputFile.business_date <= last,
        )
        .order_by(RunInput.added_at, RunInput.id)
    )
    latest: dict[tuple[str, str], FileUse] = {}
    for run_input, file, origin_sd in _uses(stmt):
        kind = FileType(run_input.slot)
        key = (
            file.business_date.isoformat()
            if kind in SAME_DATE_REPLACES and file.business_date
            else file.original_name.lower()
        )
        latest[(kind.value, key)] = _use(run, run_input, file, origin_sd)  # later uploads win
    for kind in SHARED:
        uses = [u for (k, _), u in latest.items() if k == kind.value]
        result[kind] = sorted(uses, key=lambda u: (u.file.business_date or date.min, u.file.original_name))
    return result


def carried_outstanding(run: Run) -> FileUse | None:
    """The latest final Outstanding Report of the nearest earlier SD that has one (US-28; the earlier SD
    does not need to be locked). Only used when no previous Outstanding Report was uploaded for the run."""
    stmt = (
        select(OutstandingVersion, Run.sd)
        .join(Run, OutstandingVersion.run_id == Run.id)
        .where(
            Run.sd < run.sd,
            Run.sd >= run.sd - WINDOW_BEFORE,
            OutstandingVersion.kind == OutstandingKind.FINAL.value,
            OutstandingVersion.input_file_id.is_not(None),
        )
        .order_by(Run.sd.desc(), OutstandingVersion.id.desc())
        .limit(1)
    )
    found = db.session.execute(stmt).first()
    if found is None:
        return None
    version, sd = found
    file = db.session.get(InputFile, version.input_file_id)
    return FileUse(run_input=None, file=file, origin_sd=sd, own=False, carried=True) if file else None


def _use(run: Run, run_input: RunInput, file: InputFile, origin_sd: date) -> FileUse:
    return FileUse(run_input=run_input, file=file, origin_sd=origin_sd, own=run_input.run_id == run.id)


def earlier_pnr(run: Run) -> dict[date, InputFile]:
    """P&R records of earlier SDs (the engine looks up "reconciled earlier" in them)."""
    stmt = (
        select(RunInput, InputFile, Run.sd)
        .join(InputFile, RunInput.input_file_id == InputFile.id)
        .join(Run, RunInput.run_id == Run.id)
        .where(
            RunInput.slot == FileType.PNR.value,
            Run.sd < run.sd,
            Run.sd >= run.sd - WINDOW_BEFORE,
        )
        .order_by(RunInput.added_at, RunInput.id)
    )
    found: dict[date, InputFile] = {}
    for _, file, sd in _uses(stmt):
        found[sd] = file
    return found


def reference_versions() -> dict[MappingKind, MappingVersion | None]:
    return {kind: mapping.active_version(kind) for kind in MappingKind}


def run_files(run: Run, versions: dict[MappingKind, MappingVersion]) -> RunFiles:
    """Everything the engine needs for the run, as paths in the store."""
    uses = files_for(run)
    path = storage.resolve
    pnr = uses[FileType.PNR][0].file
    bank_statement = uses[FileType.BANK_STATEMENT][0].file

    def named(file: InputFile) -> tuple[Path, str]:
        return path(file.stored_path), _safe_name(file)

    folders = {kind.value: [named(u.file) for u in uses[kind]] for kind in SHARED}
    folders[FileType.PREV_OUTSTANDING.value] = [
        (path(u.file.stored_path), _outstanding_name(u)) for u in uses[FileType.PREV_OUTSTANDING]
    ]

    return RunFiles(
        sd=run.sd,
        pnr=path(pnr.stored_path),
        bank_statement=named(bank_statement),
        dealer_mapping=named(versions[MappingKind.DEALER_MAPPING].input_file),
        fund_matrix=named(versions[MappingKind.FUND_MATRIX].input_file),
        fund_holiday=named(versions[MappingKind.FUND_HOLIDAY].input_file),
        earlier_pnr={sd: path(f.stored_path) for sd, f in earlier_pnr(run).items()},
        folders=folders,
    )


OUTSTANDING_NAME = re.compile(r"Daily Outstanding Report_(?:[A-Za-z0-9]+_)?VD\s*(\d{8})", re.IGNORECASE)


def outstanding_report_name(run: Run, suffix: str = "") -> str:
    """The team's name for the run's Outstanding Report, e.g. Daily Outstanding Report_NWS_VD24112026.xlsx.
    The code before VD comes from the previous report's name, so demo data keeps its own code."""
    prefix = "Daily Outstanding Report_VD"
    for use in files_for(run)[FileType.PREV_OUTSTANDING]:
        m = re.match(r"(Daily Outstanding Report_(?:[A-Za-z0-9]+_)?VD)\s*\d{8}", use.file.original_name or "", re.I)
        if m:
            prefix = m.group(1)
    return f"{prefix}{run.sd:%d%m%Y}{suffix}.xlsx"


def _outstanding_name(use: FileUse) -> str:
    """The engine finds the previous Outstanding Report by the VD date in its name: a carried final report
    whose name does not carry its date gets the team's name for it."""
    name = _safe_name(use.file)
    m = OUTSTANDING_NAME.search(name)
    vd = use.file.business_date or use.origin_sd
    if m and m.group(1) == f"{vd:%d%m%Y}":
        return name
    return f"Daily Outstanding Report_VD{vd:%d%m%Y}{Path(name).suffix or '.xlsx'}"


def _safe_name(file: InputFile) -> str:
    """The original file name (the engine reads dates from it), without any folder part."""
    name = Path(file.original_name.replace("\\", "/")).name.strip()
    return name or f"{file.sha256[:12]}{Path(file.stored_path).suffix}"


def manifest(files: dict[FileType, list[FileUse]]) -> list[dict[str, Any]]:
    """What a run used, for the audit trail."""
    return [
        {
            "kind": kind.value,
            "name": u.file.original_name,
            "sha256": u.file.sha256,
            "for_sd": u.origin_sd.isoformat(),
        }
        for kind, uses in files.items()
        for u in uses
    ]


# ------------------------------------------------------------------ uploads and removals


def _check_editable(run: Run) -> None:
    run_workflow.ensure_editable(run)
    open_statuses = (RunStatus.DRAFT, RunStatus.PROCESSED, RunStatus.CLOSED, RunStatus.RETURNED)
    if run.status not in {s.value for s in open_statuses}:
        raise ValidationFailed(f"Inputs cannot change while the run is {run.status}.")


def upload(run: Run, file: FileStorage, user: User, expected: FileType | None = None) -> UploadResult:
    """Recognise one uploaded file, store it and attach it to the run. The caller commits."""
    name = Path((file.filename or "").replace("\\", "/")).name[:255] or "unnamed"
    _check_editable(run)
    edit_lock.touch(run, user)
    tmp_root = storage.root() / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=tmp_root))
    try:
        temp = folder / f"upload{storage.safe_suffix(name)}"
        file.save(temp)
        try:
            found = recognise.identify(temp, name, run_sd=run.sd, fund_matrix_sheets=fund_matrix_sheets())
        except recognise.NotRecognised as err:
            return UploadResult(name, "rejected", str(err))
        label = recognise.LABELS[found.kind]
        if found.kind in recognise.REFERENCE:
            return UploadResult(name, "rejected", f"{label}: upload new versions on the Mapping page.", found.kind)
        if expected is not None and found.kind != expected:
            return UploadResult(name, "rejected", f"This is a {label}, not a {recognise.LABELS[expected]}.", found.kind)
        problem = _date_problem(run, found)
        if problem:
            return UploadResult(name, "rejected", problem, found.kind)

        sha = storage.sha256_of(temp)
        existing = db.session.scalars(select(InputFile).where(InputFile.sha256 == sha)).first()
        stored = storage.store_input(temp, found.kind, business_date=found.business_date, original_name=name, user=user)
        if stored.parse_info is None:
            stored.parse_info = {"summary": found.summary, **found.info}
        return _attach(run, stored, found.kind, user, label, already_stored=existing is not None)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _date_problem(run: Run, found: recognise.Identified) -> str | None:
    d, sd = found.business_date, run.sd
    if found.kind == FileType.PNR and d != sd:
        return f"This P&R record is for SD {d:%d %b %Y}; open that run to upload it."
    if found.kind == FileType.BANK_STATEMENT and d is not None and d < sd - timedelta(days=7):
        return f"This Bank Statement report ends on {d:%d %b %Y}, too early for SD {sd:%d %b %Y}."
    if found.kind == FileType.PREV_OUTSTANDING and d is not None and d >= sd:
        return f"This Outstanding Report is VD {d:%d %b %Y}; the run needs the previous working day's report."
    if found.kind in SHARED and d is None:
        return "The date of this file cannot be read from it or from its name."
    if found.kind in SHARED and d is not None and not (sd - WINDOW_BEFORE <= d <= sd + WINDOW_AFTER):
        return f"This file is dated {d:%d %b %Y}, outside the days used for SD {sd:%d %b %Y}."
    return None


def _attach(
    run: Run, stored: InputFile, kind: FileType, user: User, label: str, *, already_stored: bool
) -> UploadResult:
    name = stored.original_name
    if kind in PER_RUN:
        current = attached(run, kind)
        if current and current[-1].input_file_id == stored.id:
            return UploadResult(name, "duplicate", f"{label}: this file is already in use.", kind)
        for old in current:
            db.session.delete(old)
        outcome = "replaced" if current else "added"
    else:
        in_use = next((u for u in files_for(run)[kind] if u.file.id == stored.id), None)
        if in_use is not None:
            here = in_use.run_input is not None and in_use.run_input.run_id == run.id
            where = "this run" if here else f"SD {in_use.origin_sd:%d %b %Y}"
            return UploadResult(name, "duplicate", f"{label}: already uploaded for {where}.", kind)
        outcome = "added"
    db.session.flush()
    db.session.add(RunInput(run_id=run.id, input_file_id=stored.id, slot=kind.value, added_by_id=user.id))
    audit.record(
        "input_uploaded",
        "input_file",
        stored.id,
        run=run,
        after={
            "kind": kind.value,
            "name": name,
            "sha256": stored.sha256,
            "business_date": stored.business_date.isoformat() if stored.business_date else None,
            "replaced": outcome == "replaced",
        },
        user=user,
    )
    note = " (same file as an earlier upload)" if already_stored else ""
    verb = "replaced" if outcome == "replaced" else "added"
    return UploadResult(name, outcome, f"{label} {verb}{note}.", kind)


def remove(run: Run, run_input_id: int, user: User) -> str:
    """Detach a file uploaded for this run. The caller commits."""
    _check_editable(run)
    edit_lock.touch(run, user)
    run_input = db.session.get(RunInput, run_input_id)
    if run_input is None or run_input.run_id != run.id:
        raise ValidationFailed("That file is not an input of this run.")
    name = run_input.input_file.original_name
    audit.record(
        "input_removed",
        "input_file",
        run_input.input_file_id,
        run=run,
        before={"kind": run_input.slot, "name": name, "sha256": run_input.input_file.sha256},
        user=user,
    )
    db.session.delete(run_input)
    return name
