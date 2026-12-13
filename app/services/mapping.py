"""Reference workbooks: Dealer Mapping, Fund Matrix, Fund Holiday (US-07, ADR-008).

A version is a whole workbook. A new version is uploaded on the Mapping page, checked with the engine's own
readers, compared with the active version and activated by a maker or an admin; runs use the active version
and record which one they used. Results imported from the command line register the workbooks they used.
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from flask import current_app
from openpyxl import load_workbook
from sqlalchemy import func, select
from werkzeug.datastructures import FileStorage

from app.engine_adapter import reference
from app.engine_adapter.result_workbook import json_value
from app.extensions import db
from app.models import FileType, MappingKind, MappingStatus, MappingVersion, User, utcnow
from app.services import audit, storage
from app.services.errors import ConflictError, ValidationFailed

LABELS = {
    MappingKind.DEALER_MAPPING: "Dealer Mapping",
    MappingKind.FUND_MATRIX: "Fund Matrix",
    MappingKind.FUND_HOLIDAY: "Fund Holiday",
}
MAX_ROWS_PER_SHEET = 5000
MAX_COLUMNS = 120
# Sheets formatted down to the last Excel row report a huge size; stop after this many empty rows
EMPTY_ROWS_TO_STOP = 200


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    row_numbers: tuple[int, ...] = ()  # Excel row of each row of `rows`
    header_row: int | None = None


@lru_cache(maxsize=16)
def _tables(path: str, sha256: str) -> tuple[Table, ...]:
    """Every sheet as a table: the first non-empty row is the header. Cached per file content."""
    wb = load_workbook(path, read_only=True, data_only=True)
    tables = []
    for ws in wb.worksheets:
        rows, numbers, empty_run = [], [], 0
        for number, raw in enumerate(ws.iter_rows(values_only=True, max_col=MAX_COLUMNS), start=ws.min_row or 1):
            values = [json_value(v) for v in raw]
            while values and values[-1] is None:
                values.pop()
            if values:
                rows.append(values)
                numbers.append(number)
                empty_run = 0
            else:
                empty_run += 1
            if len(rows) >= MAX_ROWS_PER_SHEET or empty_run >= EMPTY_ROWS_TO_STOP:
                break
        if not rows:
            tables.append(Table(ws.title, (), ()))
            continue
        width = max(len(r) for r in rows)
        header = [str(v) if v is not None else "" for v in rows[0]] + [""] * (width - len(rows[0]))
        body = tuple(tuple(r + [None] * (width - len(r))) for r in rows[1:])
        tables.append(Table(ws.title, tuple(header), body, tuple(numbers[1:]), numbers[0]))
    wb.close()
    return tuple(tables)


def tables(version: MappingVersion) -> tuple[Table, ...]:
    f = version.input_file
    return _tables(str(storage.resolve(f.stored_path)), f.sha256)


def table(version: MappingVersion, name: str) -> Table | None:
    return next((t for t in tables(version) if t.name == name), None)


def diff_summary(new: tuple[Table, ...], old: tuple[Table, ...] | None) -> dict[str, Any]:
    """Rows added and removed per sheet compared with the previous version (whole-row comparison)."""
    if old is None:
        return {"first": True, "sheets": {t.name: {"rows": len(t.rows)} for t in new}}
    before = {t.name: t for t in old}
    sheets = {}
    for t in new:
        prev = before.pop(t.name, None)
        new_rows, old_rows = set(t.rows), set(prev.rows) if prev else set()
        added, removed = len(new_rows - old_rows), len(old_rows - new_rows)
        if added or removed or prev is None:
            sheets[t.name] = {"added": added, "removed": removed, "new_sheet": prev is None}
    for name in before:
        sheets[name] = {"removed_sheet": True}
    return {"first": False, "sheets": sheets}


def summary_text(version: MappingVersion) -> str:
    """Short summary for the versions table, e.g. "+3 / −1 rows in 2 sheets"."""
    diff = version.diff_summary or {}
    if diff.get("first"):
        return "First version"
    sheets = diff.get("sheets") or {}
    if not sheets:
        return "No changes"
    added = sum(d.get("added", 0) for d in sheets.values())
    removed = sum(d.get("removed", 0) for d in sheets.values())
    count = len(sheets)
    return f"+{added} / −{removed} rows in {count} sheet{'s' if count != 1 else ''}"


def summary_detail(version: MappingVersion) -> str:
    """Per-sheet changes (shown as the tooltip of the summary)."""
    parts = []
    for name, d in ((version.diff_summary or {}).get("sheets") or {}).items():
        if d.get("removed_sheet"):
            parts.append(f"{name}: sheet removed")
        elif d.get("new_sheet"):
            parts.append(f"{name}: new sheet")
        elif "added" in d:
            parts.append(f"{name}: +{d['added']} / −{d['removed']}")
    return "; ".join(parts)


def active_version(kind: MappingKind) -> MappingVersion | None:
    stmt = select(MappingVersion).where(
        MappingVersion.kind == kind.value, MappingVersion.status == MappingStatus.ACTIVE.value
    )
    return db.session.scalars(stmt.order_by(MappingVersion.version_no.desc())).first()


def versions(kind: MappingKind) -> list[MappingVersion]:
    stmt = select(MappingVersion).where(MappingVersion.kind == kind.value)
    return list(db.session.scalars(stmt.order_by(MappingVersion.version_no.desc())))


def register_used_version(kind: MappingKind, path: Path, user: User | None = None) -> MappingVersion:
    """The workbook an engine run used. A file seen before returns its existing version; a new file
    becomes the next version and the active one."""
    stored = storage.store_input(Path(path), FileType(kind.value), user=user)
    existing = db.session.scalars(
        select(MappingVersion).where(MappingVersion.kind == kind.value, MappingVersion.input_file_id == stored.id)
    ).first()
    if existing is not None:
        return existing

    previous = active_version(kind)
    number = (
        db.session.scalar(select(func.max(MappingVersion.version_no)).where(MappingVersion.kind == kind.value)) or 0
    ) + 1
    version = MappingVersion(
        kind=kind.value,
        version_no=number,
        input_file_id=stored.id,
        status=MappingStatus.ACTIVE.value,
        uploaded_by_id=user.id if user else None,
        activated_by_id=user.id if user else None,
        activated_at=utcnow(),
    )
    version.input_file = stored
    version.diff_summary = diff_summary(tables(version), tables(previous) if previous else None)
    if previous is not None:
        previous.status = MappingStatus.SUPERSEDED.value
    db.session.add(version)
    db.session.flush()
    audit.record(
        "mapping_version_registered",
        "mapping_version",
        version.id,
        after={"kind": kind.value, "version": number, "file": stored.original_name, "sha256": stored.sha256},
        user=user,
    )
    return version


# ---------------------------------------------------------------- new versions from the Mapping page


def _next_number(kind: MappingKind) -> int:
    latest = db.session.scalar(select(func.max(MappingVersion.version_no)).where(MappingVersion.kind == kind.value))
    return (latest or 0) + 1


def pending_version(kind: MappingKind) -> MappingVersion | None:
    stmt = select(MappingVersion).where(
        MappingVersion.kind == kind.value, MappingVersion.status == MappingStatus.PENDING.value
    )
    return db.session.scalars(stmt.order_by(MappingVersion.version_no.desc())).first()


def upload_version(kind: MappingKind, file: FileStorage, user: User) -> MappingVersion:
    """Check an uploaded workbook and keep it as a pending version (activated separately). Raises
    ValidationFailed with the problems when the engine cannot use it. The caller commits."""
    name = Path((file.filename or "").replace("\\", "/")).name[:255] or "unnamed.xlsx"
    waiting = pending_version(kind)
    if waiting is not None and (waiting.validation or {}).get("source") == "web":
        raise ConflictError("Changes made in the browser are waiting for a checker: approve or return them first.")
    tmp_root = storage.root() / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=tmp_root))
    try:
        temp = folder / f"upload{Path(name).suffix.lower()[:10]}"
        file.save(temp)
        sheets = reference.fund_matrix_sheets(current_app.config["ENGINE_CONFIG"])
        problems = reference.check(kind, temp, sheets)
        if problems:
            raise ValidationFailed(" ".join(problems))
        stored = storage.store_input(temp, FileType(kind.value), original_name=name, user=user)
    finally:
        shutil.rmtree(folder, ignore_errors=True)

    existing = db.session.scalars(
        select(MappingVersion).where(MappingVersion.kind == kind.value, MappingVersion.input_file_id == stored.id)
    ).first()
    if existing is not None:
        raise ValidationFailed(f"This file is already version {existing.version_no}.")
    for old in db.session.scalars(
        select(MappingVersion).where(
            MappingVersion.kind == kind.value, MappingVersion.status == MappingStatus.PENDING.value
        )
    ):
        old.status = MappingStatus.REJECTED.value  # one pending version at a time: the newer upload wins
    active = active_version(kind)
    version = MappingVersion(
        kind=kind.value,
        version_no=_next_number(kind),
        input_file_id=stored.id,
        status=MappingStatus.PENDING.value,
        uploaded_by_id=user.id,
        validation={"problems": []},
    )
    version.input_file = stored
    version.diff_summary = diff_summary(tables(version), tables(active) if active else None)
    db.session.add(version)
    db.session.flush()
    audit.record(
        "mapping_version_uploaded",
        "mapping_version",
        version.id,
        after={"kind": kind.value, "version": version.version_no, "file": name, "sha256": stored.sha256},
        user=user,
    )
    return version


def activate(version: MappingVersion, user: User) -> MappingVersion:
    """Make a pending version the active one; the previous active version is kept as history."""
    if version.status != MappingStatus.PENDING.value:
        raise ValidationFailed("Only a version waiting for activation can be activated.")
    kind = MappingKind(version.kind)
    previous = active_version(kind)
    if previous is not None:
        previous.status = MappingStatus.SUPERSEDED.value
    version.status = MappingStatus.ACTIVE.value
    version.activated_by_id = user.id
    version.activated_at = utcnow()
    audit.record(
        "mapping_version_activated",
        "mapping_version",
        version.id,
        before={"active_version": previous.version_no if previous else None},
        after={"kind": kind.value, "active_version": version.version_no},
        user=user,
    )
    return version


def discard(version: MappingVersion, user: User) -> None:
    if version.status != MappingStatus.PENDING.value:
        raise ValidationFailed("Only a version waiting for activation can be discarded.")
    version.status = MappingStatus.REJECTED.value
    audit.record(
        "mapping_version_discarded",
        "mapping_version",
        version.id,
        after={"kind": version.kind, "version": version.version_no},
        user=user,
    )
