"""The P&R copy with the final statuses known now (US-16): the team can keep it before or after the close."""

from __future__ import annotations

from pathlib import Path

from app.engine_adapter import final_pnr, runner
from app.models import EngineRun, Run
from app.services import finals, storage


def pnr_with_finals(run: Run, engine_run: EngineRun) -> Path | None:
    """Write the P&R record behind the matching result with every final status known now. Trades without a
    final status are left as they are in the file. None when the result has no uploaded P&R record."""
    source = finals.pnr_used(run, engine_run)
    if source is None:
        return None
    target = storage.root() / "exports" / str(engine_run.id) / runner.PR_FILENAME.format(sd=runner.sd_text(run.sd))
    return final_pnr.write_final_pnr(
        storage.resolve(source.stored_path), target, finals.writes_for_close(run, engine_run)
    )
