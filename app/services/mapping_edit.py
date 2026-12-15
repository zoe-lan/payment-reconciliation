"""Changing Dealer Mapping in the web, with a checker's approval (5.5: US-30, US-31).

A maker edits cells, adds rows and deletes rows of the active version's sheets. The changes form one draft for
the team. Submitting writes a new workbook: the active version's file with the changes applied, so formats,
other sheets and Excel tables stay as they were. The engine's own readers check it, and it becomes a version
waiting for approval. A checker who did not make or submit the changes approves it (it becomes active, the
previous version is kept) or returns it with a comment. A Dealer Mapping uploaded as a file needs the same
approval, so the approval cannot be bypassed.
"""

from __future__ import annotations

import shutil
import tempfile
from copy import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from flask import current_app
from openpyxl import load_workbook
from openpyxl.cell.cell import Cell, MergedCell
from openpyxl.utils import get_column_letter, range_boundaries
from sqlalchemy import select

from app.engine_adapter import reference
from app.extensions import db
from app.models import (
    FileType,
    MappingChange,
    MappingKind,
    MappingStatus,
    MappingVersion,
    Role,
    User,
    utcnow,
)
from app.services import audit, mapping, storage
from app.services.errors import ConflictError, PermissionDenied, ValidationFailed

EDITABLE = (MappingKind.DEALER_MAPPING,)
NOT_EDITABLE_SHEETS = {"README", "Change_Log"}
MAX_TEXT = 500
MAX_REASON = 2000


def editable(kind: MappingKind) -> bool:
    return kind in EDITABLE


def needs_checker(version: MappingVersion) -> bool:
    """Changes made in the browser are approved by a checker; an uploaded workbook is activated by a maker
    or an admin, as before (US-07)."""
    return (version.validation or {}).get("source") == "web"


def _clean(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, int | float):
        return value
    text = " ".join(str(value).split())
    if len(text) > MAX_TEXT:
        raise ValidationFailed(f"A cell can hold at most {MAX_TEXT} characters.")
    return text or None


# ---------------------------------------------------------------- the draft


def draft(kind: MappingKind) -> list[MappingChange]:
    stmt = select(MappingChange).where(MappingChange.kind == kind.value, MappingChange.version_id.is_(None))
    return list(db.session.scalars(stmt.order_by(MappingChange.id)))


def _check_maker(kind: MappingKind, user: User) -> MappingVersion:
    if not editable(kind):
        raise ValidationFailed(f"{mapping.LABELS[kind]} is changed by uploading a new version.")
    if not user.has_role(Role.MAKER):
        raise PermissionDenied("Only a maker can change the mapping.")
    if mapping.pending_version(kind) is not None:
        raise ConflictError("A version is waiting for approval; it must be approved or returned first.")
    active = mapping.active_version(kind)
    if active is None:
        raise ValidationFailed("There is no active version to change.")
    changes = draft(kind)
    if changes and changes[0].base_version_id != active.id:
        raise ConflictError("The active version changed since the draft was started: discard the draft.")
    return active


def _table(active: MappingVersion, sheet: str) -> mapping.Table:
    if sheet in NOT_EDITABLE_SHEETS:
        raise ValidationFailed(f"The {sheet} sheet is not changed here.")
    found = mapping.table(active, sheet)
    if found is None or not found.columns:
        raise ValidationFailed(f"Sheet {sheet} is not in the active version.")
    return found


def _row_values(table: mapping.Table, excel_row: int) -> dict[str, Any]:
    try:
        index = table.row_numbers.index(excel_row)
    except ValueError as err:
        raise ValidationFailed(f"Row {excel_row} is not in sheet {table.name}.") from err
    return {c: v for c, v in zip(table.columns, table.rows[index], strict=False) if c}


def set_cell(kind: MappingKind, sheet: str, row: str, column: str, value: Any, user: User) -> MappingChange:
    """Change one cell of a row (`row` is the Excel row, or "new-<id>" for a row added in the draft)."""
    active = _check_maker(kind, user)
    table = _table(active, sheet)
    if column not in table.columns or not column:
        raise ValidationFailed(f"Column {column} is not in sheet {sheet}.")
    value = _clean(value)
    changes = draft(kind)
    if str(row).startswith("new-"):
        change = next((c for c in changes if f"new-{c.id}" == row and c.action == "add"), None)
        if change is None:
            raise ValidationFailed("This added row is no longer in the draft.")
        change.after = {**(change.after or {}), column: value}
    else:
        excel_row = int(row)
        original = _row_values(table, excel_row)
        change = next((c for c in changes if c.sheet == sheet and c.excel_row == excel_row), None)
        if change is not None and change.action == "delete":
            raise ValidationFailed("This row is marked for deletion; undo that first.")
        if change is None:
            change = MappingChange(
                kind=kind.value,
                base_version_id=active.id,
                sheet=sheet,
                action="edit",
                excel_row=excel_row,
                before=original,
                after=dict(original),
                created_by_id=user.id,
            )
            db.session.add(change)
        change.after = {**(change.after or {}), column: value}
        if change.after == change.before:  # changed back to the original value
            db.session.delete(change)
            db.session.flush()
            return change
    change.updated_by_id = user.id
    db.session.flush()
    return change


def add_row(kind: MappingKind, sheet: str, user: User) -> MappingChange:
    active = _check_maker(kind, user)
    table = _table(active, sheet)
    change = MappingChange(
        kind=kind.value,
        base_version_id=active.id,
        sheet=sheet,
        action="add",
        after={c: None for c in table.columns if c},
        created_by_id=user.id,
        updated_by_id=user.id,
    )
    db.session.add(change)
    db.session.flush()
    return change


def delete_row(kind: MappingKind, sheet: str, row: str, user: User) -> MappingChange | None:
    active = _check_maker(kind, user)
    table = _table(active, sheet)
    changes = draft(kind)
    if str(row).startswith("new-"):
        change = next((c for c in changes if f"new-{c.id}" == row), None)
        if change is not None:
            db.session.delete(change)  # an added row deleted again: nothing to keep
            db.session.flush()
        return None
    excel_row = int(row)
    original = _row_values(table, excel_row)
    change = next((c for c in changes if c.sheet == sheet and c.excel_row == excel_row), None)
    if change is None:
        change = MappingChange(
            kind=kind.value,
            base_version_id=active.id,
            sheet=sheet,
            excel_row=excel_row,
            before=original,
            created_by_id=user.id,
        )
        db.session.add(change)
    change.action = "delete"
    change.after = None
    change.updated_by_id = user.id
    db.session.flush()
    return change


def undo(kind: MappingKind, change_id: int, user: User) -> None:
    _check_maker(kind, user)
    change = db.session.get(MappingChange, change_id)
    if change is None or change.kind != kind.value or change.version_id is not None:
        raise ValidationFailed("This change is not in the draft.")
    db.session.delete(change)
    db.session.flush()


def discard_draft(kind: MappingKind, user: User) -> int:
    if not user.has_role(Role.MAKER):
        raise PermissionDenied("Only a maker can change the mapping.")
    changes = draft(kind)
    for change in changes:
        db.session.delete(change)
    if changes:
        audit.record("mapping_draft_discarded", "mapping", kind.value, after={"changes": len(changes)}, user=user)
    return len(changes)


def sheet_with_draft(kind: MappingKind, sheet: str) -> dict[str, Any]:
    """The active version's sheet with the draft applied, for the grid in edit mode."""
    active = mapping.active_version(kind)
    table = mapping.table(active, sheet) if active else None
    if table is None:
        return {"columns": [], "rows": []}
    changes = {c.excel_row: c for c in draft(kind) if c.sheet == sheet and c.excel_row is not None}
    rows = []
    for number, values in zip(table.row_numbers, table.rows, strict=False):
        change = changes.get(number)
        state = change.action if change else ""
        shown = list(values)
        if change and change.action == "edit":
            after = change.after or {}
            shown = [after.get(c, v) if c else v for c, v in zip(table.columns, values, strict=False)]
        rows.append({"key": str(number), "values": shown, "state": state})
    for change in draft(kind):
        if change.sheet == sheet and change.action == "add":
            rows.append(
                {
                    "key": f"new-{change.id}",
                    "values": [(change.after or {}).get(c) if c else None for c in table.columns],
                    "state": "add",
                }
            )
    return {
        "columns": list(table.columns),
        "rows": rows,
        "editable": sheet not in NOT_EDITABLE_SHEETS,
    }


# ---------------------------------------------------------------- building and submitting


def _copy_style(source: Cell | MergedCell, target: Cell | MergedCell) -> None:
    if source.has_style:
        # openpyxl's usual way to copy a whole style; _style is not in its type stubs
        target._style = copy(source._style)  # type: ignore[union-attr]


def _apply(path: Path, base: MappingVersion, changes: list[MappingChange]) -> None:
    """Write the changes into the workbook at `path` (a copy of the base version's file)."""
    wb = load_workbook(path)
    by_sheet: dict[str, list[MappingChange]] = {}
    for c in changes:
        by_sheet.setdefault(c.sheet, []).append(c)
    for sheet, items in by_sheet.items():
        ws = wb[sheet]
        table = mapping.table(base, sheet)
        if table is None:
            raise ValidationFailed(f"Sheet {sheet} is not in the current version.")
        column_of = {name: i + 1 for i, name in enumerate(table.columns) if name}
        for c in items:
            if c.action == "edit" and c.excel_row is not None:
                for name, value in (c.after or {}).items():
                    if name in column_of and value != (c.before or {}).get(name):
                        ws.cell(c.excel_row, column_of[name]).value = value
        last = max(table.row_numbers or (table.header_row or 1,))
        adds = [c for c in items if c.action == "add" and any(v not in (None, "") for v in (c.after or {}).values())]
        for offset, c in enumerate(adds, start=1):
            row = last + offset
            for name, col in column_of.items():
                cell = ws.cell(row, col)
                _copy_style(ws.cell(last, col), cell)
                cell.value = (c.after or {}).get(name)
        deletes = sorted((c.excel_row for c in items if c.action == "delete" and c.excel_row is not None), reverse=True)
        new_last = last + len(adds)
        for row in deletes:
            ws.delete_rows(row)
        for xl_table in ws.tables.values():
            min_col, min_row, max_col, max_row = range_boundaries(xl_table.ref)
            if min_col is None or min_row is None or max_col is None or max_row is None:
                continue  # a whole-row or whole-column reference: nothing to follow
            if max_row >= last:  # the table holds the data rows: follow the rows added and deleted
                max_row = new_last
            max_row -= sum(1 for row in deletes if row <= max_row)
            end = max(max_row, min_row + 1)
            ref = f"{get_column_letter(min_col)}{min_row}:{get_column_letter(max_col)}{end}"
            xl_table.ref = ref
            if xl_table.autoFilter is not None:
                xl_table.autoFilter.ref = ref
    wb.save(path)


def submit(kind: MappingKind, reasons: dict[int, str], user: User) -> MappingVersion:
    """Build the new version from the draft and keep it waiting for a checker. The caller commits."""
    active = _check_maker(kind, user)
    changes = draft(kind)
    if not changes:
        raise ValidationFailed("There are no changes to submit.")
    for c in changes:
        text = (reasons.get(c.id) or "").strip()
        if len(text) > MAX_REASON:
            raise ValidationFailed(f"A reason is too long (at most {MAX_REASON} characters).")
        c.reason = text or None
    real = [c for c in changes if c.action != "add" or any(v not in (None, "") for v in (c.after or {}).values())]
    tmp_root = storage.root() / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=tmp_root))
    number = mapping._next_number(kind)
    name = f"{mapping.LABELS[kind]} v{number}.xlsx"
    try:
        target = folder / "draft.xlsx"
        shutil.copy2(storage.resolve(active.input_file.stored_path), target)
        _apply(target, active, real)
        sheets = reference.fund_matrix_sheets(current_app.config["ENGINE_CONFIG"])
        problems = reference.check(kind, target, sheets)
        if problems:
            raise ValidationFailed("The changed mapping cannot be used: " + " ".join(problems))
        stored = storage.store_input(target, FileType(kind.value), original_name=name, user=user)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    version = MappingVersion(
        kind=kind.value,
        version_no=number,
        input_file_id=stored.id,
        status=MappingStatus.PENDING.value,
        uploaded_by_id=user.id,
        validation={"problems": [], "source": "web", "changes": len(real)},
    )
    version.input_file = stored
    version.diff_summary = mapping.diff_summary(mapping.tables(version), mapping.tables(active))
    db.session.add(version)
    db.session.flush()
    for c in changes:
        if c in real:
            c.version_id = version.id
        else:
            db.session.delete(c)  # empty added rows are dropped
    audit.record(
        "mapping_changes_submitted",
        "mapping_version",
        version.id,
        after={
            "kind": kind.value,
            "version": number,
            "changes": [_change_json(c) for c in real],
        },
        user=user,
    )
    return version


def _change_json(c: MappingChange) -> dict[str, Any]:
    before, after = c.before or {}, c.after or {}
    if c.action == "edit":
        changed = {k: [before.get(k), after.get(k)] for k in after if after.get(k) != before.get(k)}
    elif c.action == "add":
        changed = {k: [None, v] for k, v in after.items() if v not in (None, "")}
    else:
        changed = {k: [v, None] for k, v in before.items() if v not in (None, "")}
    return {"sheet": c.sheet, "row": c.excel_row, "action": c.action, "changed": changed, "reason": c.reason}


@dataclass
class ShownChange:
    sheet: str
    row: int | None
    action: str
    changed: dict[str, list[Any]]
    reason: str | None
    by: str


def changes_of(version: MappingVersion) -> list[ShownChange]:
    """What a version submitted from the web changed, row by row (for the checker)."""
    stmt = select(MappingChange).where(MappingChange.version_id == version.id).order_by(MappingChange.id)
    return [_shown(c) for c in db.session.scalars(stmt)]


def draft_shown(kind: MappingKind) -> list[tuple[MappingChange, ShownChange]]:
    return [(c, _shown(c)) for c in draft(kind)]


def _shown(c: MappingChange) -> ShownChange:
    data = _change_json(c)
    who = c.updated_by or c.created_by
    return ShownChange(c.sheet, c.excel_row, c.action, data["changed"], c.reason, who.display_name if who else "")


def row_differences(version: MappingVersion, limit: int = 200) -> list[dict[str, Any]]:
    """Rows added and removed compared with the active version, per sheet (for an uploaded workbook)."""
    active = mapping.active_version(MappingKind(version.kind))
    if active is None:
        return []
    before = {t.name: t for t in mapping.tables(active)}
    found = []
    for t in mapping.tables(version):
        prev = before.get(t.name)
        old_rows = set(prev.rows) if prev else set()
        new_rows = set(t.rows)
        for r in t.rows:
            if r not in old_rows:
                found.append({"sheet": t.name, "change": "Added", "values": dict(zip(t.columns, r, strict=False))})
        if prev is not None:
            for r in prev.rows:
                if r not in new_rows:
                    values = dict(zip(prev.columns, r, strict=False))
                    found.append({"sheet": t.name, "change": "Removed", "values": values})
        if len(found) >= limit:
            break
    return found[:limit]


# ---------------------------------------------------------------- approval


def _people_behind(version: MappingVersion) -> set[int]:
    ids = {version.uploaded_by_id}
    for c in db.session.scalars(select(MappingChange).where(MappingChange.version_id == version.id)):
        ids |= {c.created_by_id, c.updated_by_id}
    return {i for i in ids if i}


def can_approve(version: MappingVersion, user: User) -> bool:
    if version.status != MappingStatus.PENDING.value:
        return False
    if not needs_checker(version):
        return user.has_role(Role.MAKER, Role.ADMIN)
    return user.has_role(Role.CHECKER) and user.id not in _people_behind(version)


def approve(version: MappingVersion, user: User) -> MappingVersion:
    if not needs_checker(version) and not user.has_role(Role.MAKER, Role.ADMIN):
        raise PermissionDenied("A maker or an admin activates an uploaded version.")
    if needs_checker(version):
        if not user.has_role(Role.CHECKER):
            raise PermissionDenied("A checker approves changes to the Dealer Mapping.")
        if user.id in _people_behind(version):
            raise PermissionDenied("The person who made or submitted the changes cannot approve them.")
    return mapping.activate(version, user)


def return_version(version: MappingVersion, user: User, comment: str | None) -> None:
    """A checker returns the version with a comment, or the person who submitted it withdraws it."""
    comment = (comment or "").strip()
    is_owner = version.uploaded_by_id == user.id
    if not needs_checker(version) and not user.has_role(Role.MAKER, Role.ADMIN):
        raise PermissionDenied("A maker or an admin discards an uploaded version.")
    if needs_checker(version) and not is_owner:
        if not user.has_role(Role.CHECKER):
            raise PermissionDenied("A checker returns changes to the Dealer Mapping.")
        if not comment:
            raise ValidationFailed("A comment is required.")
    mapping.discard(version, user)
    version.validation = {
        **(version.validation or {}),
        "comment": comment or None,
        "returned_at": str(utcnow()),
    }
    audit.record(
        "mapping_version_returned",
        "mapping_version",
        version.id,
        after={"kind": version.kind, "version": version.version_no, "comment": comment or None},
        user=user,
    )
