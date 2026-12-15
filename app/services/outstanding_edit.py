"""The final Outstanding Report edited in the browser (US-33).

The editor starts from the latest final report of the current close, or from the draft when there is none.
The maker fills the yellow cells, changes, adds and deletes rows, and saves. The system writes the Excel
report from the base file (styles, other cells and formulas kept) and stores it as a new final report, the
same way as an uploaded one: same checks, same differences from the draft, same reasons. Uploading the
report from Excel stays available.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.engine_adapter import outstanding_file
from app.models import OutstandingVersion, Run, User
from app.services import closing, inputs, outstanding
from app.services.errors import ConflictError, ValidationFailed

SECTIONS = ("cnr", "dnr")
MAX_ROWS = 2000
MAX_TEXT = 2000


@dataclass
class Base:
    path: Path
    version: OutstandingVersion | None  # None: the draft

    @property
    def version_id(self) -> int:
        return self.version.id if self.version is not None else 0


def base(run: Run) -> Base:
    latest = outstanding.latest_final(run)
    if latest is not None and outstanding.is_current(latest, run):
        found = outstanding.file_of(latest)
        if found is not None:
            return Base(found[0], latest)
    draft = closing.output_file(run, "outstanding_draft")
    if draft is None:
        raise ValidationFailed("Run the close first.")
    return Base(draft, None)


def editor_data(run: Run) -> dict[str, Any]:
    start = base(run)
    try:
        sections = outstanding_file.editor_rows(start.path)
    except outstanding_file.OutstandingFileError as err:
        raise ValidationFailed(str(err)) from err
    closing_balance = outstanding_file.closing_balances(outstanding._bank_statement_path(run), run.sd)
    return {
        "base_version_id": start.version_id,
        "base": (start.version.validation or {}).get("name") if start.version else "Draft",
        "fields": outstanding_file.EDITABLE,
        "currencies": {
            currency: {
                "closing": str(closing_balance[currency]) if closing_balance.get(currency) is not None else None,
                "sections": parts,
            }
            for currency, parts in sections.items()
        },
    }


def _clean(payload: dict[str, Any], known: dict[str, dict[str, list[dict[str, Any]]]]) -> dict[str, Any]:
    """The posted rows, checked: known currencies and sections, editable fields only, rows of the base file
    referred to at most once."""
    currencies = payload.get("currencies")
    if not isinstance(currencies, dict):
        raise ValidationFailed("Nothing to save.")
    cleaned: dict[str, dict[str, list[dict[str, Any]]]] = {}
    count = 0
    for currency, parts in currencies.items():
        if currency not in known or not isinstance(parts, dict):
            raise ValidationFailed(f"Unknown tab: {currency}.")
        sources = {row["src"] for section in known[currency].values() for row in section}
        seen: set[int] = set()
        cleaned[currency] = {}
        for section in SECTIONS:
            rows = parts.get(section) or []
            if not isinstance(rows, list):
                raise ValidationFailed("Nothing to save.")
            out = []
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("values") or {}, dict):
                    raise ValidationFailed("Nothing to save.")
                src = row.get("src")
                if src is not None:
                    if not isinstance(src, int) or src not in sources or src in seen:
                        raise ValidationFailed("The report changed while you were editing it: open it again.")
                    seen.add(src)
                values = {}
                for name, value in (row.get("values") or {}).items():
                    if name not in outstanding_file.EDITABLE:
                        continue
                    if value is not None and not isinstance(value, str | int | float):
                        raise ValidationFailed(f"{name}: not a value.")
                    if isinstance(value, str) and len(value) > MAX_TEXT:
                        raise ValidationFailed(f"{name}: at most {MAX_TEXT} characters.")
                    values[name] = value
                if src is None and not any(v not in (None, "") for v in values.values()):
                    continue  # an added row left empty
                out.append({"src": src, "values": values})
                count += 1
            cleaned[currency][section] = out
    if count > MAX_ROWS:
        raise ValidationFailed(f"At most {MAX_ROWS} rows.")
    return cleaned


def save(run: Run, payload: dict[str, Any], user: User) -> OutstandingVersion:
    """Write the edited report and store it as a new final report. The caller commits."""
    close = outstanding._check_upload(run, user)
    start = base(run)
    if payload.get("base_version_id") != start.version_id:
        raise ConflictError("Someone saved or uploaded the final report while you were editing: open it again.")
    known = outstanding_file.editor_rows(start.path)
    edited = _clean(payload, known)
    folder = outstanding.temp_folder()
    try:
        target = folder / "final.xlsx"
        try:
            outstanding_file.write_edited(start.path, target, edited)
        except outstanding_file.OutstandingFileError as err:
            raise ValidationFailed(str(err)) from err
        return outstanding.store_final(run, close, target, inputs.outstanding_report_name(run), user, source="web")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
