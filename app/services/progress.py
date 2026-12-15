"""Where an SD stands in the daily flow, and what comes next (shown at the top of every workspace page).

Inputs → Matching → Final status → Late payments → Close → Outstanding → Review. The first step not done is
the current one; the next action names it and opens the page where it is done, for the role that does it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.models import Role, Run, RunStatus, User
from app.services import decisions, finals, outstanding, prerun, results

ZERO_STATUSES = {RunStatus.SUBMITTED.value, RunStatus.LOCKED.value}


@dataclass
class Step:
    key: str
    label: str
    tab: str  # workspace page where the step is done
    done: bool
    detail: str = ""


@dataclass
class Progress:
    steps: list[Step]
    action: str | None = None  # what to do next, for the signed-in user
    action_tab: str | None = None
    action_query: dict[str, Any] | None = None
    waiting: str | None = None  # the next step is someone else's

    @property
    def current(self) -> Step | None:
        return next((s for s in self.steps if not s.done), None)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def progress(run: Run, user: User) -> Progress:
    match = results.current_match(run)
    close = results.current_close(run)
    final = outstanding.latest_final(run)
    final_current = outstanding.is_current(final, run)

    inputs_ready = match is not None or prerun.run_checks(run).ready
    open_trades = len(finals.not_final(run, match)) if match else None
    open_late = len(decisions.open_late(run, match)) if match else None
    close_done = close is not None and not run.close_stale and run.status != RunStatus.PROCESSED.value
    if final_current and final is not None:
        to_fill = len((final.validation or {}).get("to_fill", []))
        missing = outstanding.missing_reasons(final)
        balanced = final.sgd_difference == 0 and final.usd_difference == 0
        outstanding_done = balanced and not to_fill and not missing
    else:
        to_fill = missing = 0
        balanced = False
        outstanding_done = False

    steps = [
        Step("inputs", "Inputs", "inputs", inputs_ready),
        Step("matching", "Matching", "inputs", match is not None),
        Step(
            "finals",
            "Final status",
            "results",
            open_trades == 0,
            f"{open_trades} left" if open_trades else "",
        ),
        Step("late", "Late payments", "late", open_late == 0, f"{open_late} left" if open_late else ""),
        Step(
            "close",
            "Close",
            "close",
            close_done,
            "out of date" if close is not None and not close_done else "",
        ),
        Step("outstanding", "Outstanding", "outstanding", outstanding_done),
        Step(
            "review",
            "Review",
            "review",
            run.status == RunStatus.LOCKED.value,
            "with checker" if run.status == RunStatus.SUBMITTED.value else "",
        ),
    ]
    found = Progress(steps)
    current = found.current
    if current is None:
        return found

    is_maker, is_checker = user.has_role(Role.MAKER), user.has_role(Role.CHECKER)
    if current.key == "review" and run.status == RunStatus.SUBMITTED.value:
        if is_checker:
            found.action, found.action_tab = "Review and approve", "review"
        else:
            found.waiting = "Waiting for the checker"
        return found
    if not is_maker or run.status in ZERO_STATUSES:
        return found

    if current.key == "inputs":
        found.action = "Upload the input files"
    elif current.key == "matching":
        found.action = "Run matching"
    elif current.key == "finals":
        found.action = f"Set the final status of {_plural(open_trades or 0, 'trade')}"
        found.action_query = {"open": 1}
    elif current.key == "late":
        found.action = f"Confirm {_plural(open_late or 0, 'late payment')}"
    elif current.key == "close":
        found.action = "Run close again" if close is not None else "Run close"
    elif current.key == "outstanding":
        if not final_current:
            found.action = "Save the final Outstanding Report"
        elif missing:
            found.action = f"Write {_plural(missing, 'reason')} for the Outstanding Report"
        elif to_fill:
            found.action = "Fill the yellow cells and upload the final report again"
        elif not balanced:
            found.action = "Correct the final Outstanding Report: it does not balance"
    elif current.key == "review":
        found.action = "Submit for review"
    found.action_tab = current.tab
    return found
