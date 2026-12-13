"""The final P&R: the uploaded P&R record with the final status and remarks written into
the cells a person fills by hand (Remarks and the Status column after it). The close reads
it, and it is the P&R copy the team keeps (US-16): one file, two uses."""

from __future__ import annotations

import shutil
from pathlib import Path

from openpyxl import load_workbook

import app.engine_adapter  # noqa: F401  (makes the engine importable)
from recon import readers  # noqa: E402
from recon.close import final as engine_final  # noqa: E402
from recon.text_utils import clean_spaces  # noqa: E402

SHEETS = ("Redemption", "Subscription")
Writes = dict[str, dict[int, tuple[str, str]]]  # sheet -> {Excel row: (final status, remarks)}


def finals_in_file(path: Path) -> dict[str, dict[int, tuple[str, str]]]:
    """Final statuses already typed into a P&R record, per sheet and Excel row (rows without one are left
    out). Uses the close's own reader, so it agrees with what the close would accept."""
    sheets = readers.read_pr_sheets(Path(path), list(SHEETS))
    found: dict[str, dict[int, tuple[str, str]]] = {}
    for name in SHEETS:
        table, _ = engine_final.read_final(sheets[name], name)
        found[name] = {
            int(row["excel_row"]): (row["Final Status"], row["Final Remarks"] or "")
            for _, row in table.iterrows()
            if row["Final Status"]
        }
    return found


def _columns(ws) -> tuple[int, int]:
    header_row = readers._find_header_row(ws, "Trans Number")
    for cell in ws[header_row]:
        if clean_spaces(cell.value) == engine_final.REMARKS:
            return cell.column, cell.column + 1
    raise ValueError(f"Sheet '{ws.title}' has no '{engine_final.REMARKS}' column.")


def write_final_pnr(source: Path, target: Path, writes: Writes) -> Path:
    """Copy the P&R record and write the given statuses and remarks; without writes it is copied as is."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if not any(writes.get(name) for name in SHEETS):
        shutil.copy2(source, target)
        return target
    wb = load_workbook(source)
    for name in SHEETS:
        rows = writes.get(name) or {}
        if not rows:
            continue
        ws = wb[name]
        remarks_col, status_col = _columns(ws)
        for excel_row, (status, remarks) in rows.items():
            ws.cell(excel_row, remarks_col).value = remarks or None
            ws.cell(excel_row, status_col).value = status
    wb.save(target)
    return target
