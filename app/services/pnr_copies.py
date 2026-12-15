"""P&R records of earlier SDs for the engine.

The engine looks back at earlier SDs' P&R records: matching to see whether a trade was reconciled earlier,
the close to see whether a late payment or a held-back redemption was confirmed there. When an earlier SD was
finalised in the system, its P&R copy is written from the system's finals, as the team pastes them by hand;
the close also writes the late payments confirmed today into the P&R copy of the trade's SD. The stored files
are never changed: copies go into the run's work folder.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import app.engine_adapter  # noqa: F401  (makes the engine importable)
from app.engine_adapter import final_pnr, runner
from app.models import Run
from app.services import decisions, finals, inputs, results
from recon import readers  # noqa: E402

RECONCILED = "Reconciled"


def _empty() -> final_pnr.Writes:
    return {sheet: {} for sheet in final_pnr.SHEETS}


def _row_of(path: Path, sheet: str, trans_number: str) -> int | None:
    trades = readers.read_pr_sheets(path, [sheet])[sheet].trades
    numbers = trades["Trans Number"].astype(str).str.replace(r"\.0$", "", regex=True).str.strip()
    hit = trades[numbers == trans_number]
    return int(hit.iloc[0]["excel_row"]) if len(hit) else None


def earlier_writes(run: Run) -> dict[date, final_pnr.Writes]:
    """Finals of earlier SDs that were done in the system, for their P&R copies."""
    found: dict[date, final_pnr.Writes] = {}
    for sd, file in inputs.earlier_pnr(run).items():
        earlier = results.get_run(sd)
        match = results.current_match(earlier) if earlier else None
        if earlier is None or match is None:
            continue
        used = finals.pnr_used(earlier, match)
        if used is None or used.id != file.id:
            continue
        writes = finals.writes_for_close(earlier, match)
        if any(writes.values()):
            found[sd] = writes
    return found


def prepare(run: Run, files: runner.RunFiles, work: Path, *, with_confirmations: bool) -> list[str]:
    """Replace earlier P&R records in `files` with copies holding the system's finals (and, for the close,
    today's late payment confirmations). Returns notes for the log."""
    writes = earlier_writes(run)
    notes: list[str] = []
    if with_confirmations:
        for sd, sheet, trans_number, ref in decisions.confirmations(run):
            path = files.earlier_pnr.get(sd)
            row = _row_of(path, sheet, trans_number) if path else None
            if row is None:
                notes.append(f"TR {trans_number} not found in the P&R record of SD {sd:%d %b %Y}")
                continue
            writes.setdefault(sd, _empty()).setdefault(sheet, {})[row] = (RECONCILED, ref)
    for sd, rows in writes.items():
        source = files.earlier_pnr.get(sd)
        if source is None:
            continue
        target = work / "earlier" / runner.PR_FILENAME.format(sd=runner.sd_text(sd))
        files.earlier_pnr[sd] = final_pnr.write_final_pnr(source, target, rows)
    return notes
