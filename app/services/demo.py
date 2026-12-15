"""Demo content.

load_month() takes a fresh system through the month of fictitious data in demo_data/month/ the way the
team would: for every SD the maker uploads the day's files, runs matching, gives the held-back redemptions
their final status, runs the close, fills in the yellow cells of the Outstanding Report draft and submits;
the checker approves and the SD is locked. Everything goes through the same services as the web pages, so the
demo history is what the system itself produces from the files.
"""

from __future__ import annotations

import io
import json
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

from flask import current_app
from openpyxl import load_workbook
from sqlalchemy import select
from werkzeug.datastructures import FileStorage

from app.config import BASE_DIR
from app.engine_adapter import outstanding_file
from app.extensions import db
from app.models import EngineRun, EngineRunStatus, FileType, MappingKind, Run, RunStatus, User
from app.services import (
    closing,
    decisions,
    finals,
    inputs,
    mapping,
    matching,
    outstanding,
    results,
    review,
    runs,
)

DEMO_DIR = BASE_DIR / "demo_data"
MONTH_DIR = DEMO_DIR / "month"
MAKER, CHECKER = "alex.tan", "bella.lim"
DEBIT_NOT_REALIZED = "Debit Not Realized"
DNR_ROW = re.compile(r"Payment for Trade ref\s*(\d{6,8})\s*withheld", re.I)
REFERENCE_KINDS = {
    "Dealer Mapping": MappingKind.DEALER_MAPPING,
    "Fund Matrix": MappingKind.FUND_MATRIX,
    "Fund Holiday": MappingKind.FUND_HOLIDAY,
}


class DemoLoadError(RuntimeError):
    """A demo day did not go through; the message says which SD and step."""


# ---------------------------------------------------------------- the month


def _file(path: Path, name: str | None = None) -> FileStorage:
    return FileStorage(stream=io.BytesIO(path.read_bytes()), filename=name or path.name)


def _user(username: str) -> User:
    user = db.session.scalars(select(User).where(User.username == username)).first()
    if user is None:
        raise DemoLoadError(f"Account {username} not found: run `flask seed-demo-users` first.")
    return user


@contextmanager
def _engine_in_process() -> Iterator[None]:
    """Run the engine jobs here and wait for them, also when a worker is configured."""
    celery = current_app.extensions["celery"]
    before = celery.conf.task_always_eager
    celery.conf.task_always_eager = True
    try:
        yield
    finally:
        celery.conf.task_always_eager = before


def fill_draft(draft: Path, reasons: dict[str, str]) -> bytes:
    """What the maker does in Excel: write the reason of each held-back redemption into the yellow Comments
    cell the close left for it. reasons = {Trans Number: reason}."""
    wb = load_workbook(draft)
    for currency, _section, row, column in outstanding_file.read(draft).to_fill:
        ws = next(s for s in wb.worksheets if s.title.strip().startswith(f"({currency})"))
        header = next(r for r in range(row, 0, -1) if ws.cell(r, 3).value == "Transaction Nb")
        cols = {ws.cell(header, c).value: c for c in range(1, 16)}
        found = DNR_ROW.search(str(ws.cell(row, cols["Description"]).value or ""))
        if column != "Comments" or found is None or found.group(1) not in reasons:
            raise DemoLoadError(f"Unexpected empty cell to fill: {currency} row {row}, {column}")
        ws.cell(row, cols[column]).value = reasons[found.group(1)]
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _engine_ok(engine_run: EngineRun, sd: date, step: str) -> None:
    if engine_run.status != EngineRunStatus.SUCCEEDED.value:
        raise DemoLoadError(f"SD {sd:%d %b %Y}: {step} {engine_run.status}: {engine_run.error or engine_run.message}")


def load_reference(folder: Path, files: list[str], user: User) -> None:
    for name in files:
        path = folder / name
        kind = next(k for label, k in REFERENCE_KINDS.items() if Path(name).name.startswith(label))
        version = mapping.upload_version(kind, _file(path), user)
        mapping.activate(version, user)
        db.session.commit()


def load_day(folder: Path, day: dict[str, Any], maker: User, checker: User, opening: Path | None = None) -> Run:
    """One SD from upload to lock."""
    sd = date.fromisoformat(day["sd"])
    run, _ = runs.create(sd, maker)
    db.session.commit()
    if opening is not None:
        inputs.upload(run, _file(opening), maker, FileType.PREV_OUTSTANDING)
    for name in day["files"]:
        inputs.upload(run, _file(folder / name), maker)
    db.session.commit()

    engine_run = matching.start(run, maker)
    _engine_ok(engine_run, sd, "matching")
    match = results.current_match(run)
    if match is None:
        raise DemoLoadError(f"SD {sd:%d %b %Y}: matching left no result")
    reasons = {str(h["trans_number"]): h["reason"] for h in day["held_back"]}
    for trans_number, reason in reasons.items():
        decisions.save_final(
            run, "RED", trans_number, status=DEBIT_NOT_REALIZED, bank_ref=None, reason=reason, user=maker
        )
    db.session.commit()
    left = finals.not_final(run, match)
    if left:
        found = ", ".join(f"{t.side} {t.trans_number} {t.program_status}" for t in left[:5])
        raise DemoLoadError(f"SD {sd:%d %b %Y}: {len(left)} trade(s) without a final status: {found}")
    if decisions.open_late(run, match):
        raise DemoLoadError(f"SD {sd:%d %b %Y}: late payments wait for confirmation")

    engine_run = closing.start(run, maker)
    _engine_ok(engine_run, sd, "close")
    draft = closing.output_file(run, "outstanding_draft")
    if draft is None:
        raise DemoLoadError(f"SD {sd:%d %b %Y}: the close wrote no Outstanding Report draft")
    final_name = draft.name.replace(" - DRAFT", "")
    outstanding.upload_final(
        run, FileStorage(stream=io.BytesIO(fill_draft(draft, reasons)), filename=final_name), maker
    )
    db.session.commit()
    version = outstanding.latest_final(run)
    if version is None:
        raise DemoLoadError(f"SD {sd:%d %b %Y}: the final Outstanding Report was not stored")
    outstanding.save_reasons(
        run, {d.id: "Reason for holding the payment written in Comments" for d in version.diffs}, maker
    )
    db.session.commit()
    if version.sgd_difference or version.usd_difference:
        found = f"SGD {version.sgd_difference} · USD {version.usd_difference}"
        raise DemoLoadError(f"SD {sd:%d %b %Y}: balance differences {found}")
    review.submit(run, maker)
    db.session.commit()
    review.approve(run, checker)
    db.session.commit()
    if run.status != RunStatus.LOCKED.value:
        raise DemoLoadError(f"SD {sd:%d %b %Y}: not locked ({run.status})")
    return run


def load_month(
    folder: Path = MONTH_DIR, days: int | None = None, log: Callable[[str], None] | None = None
) -> list[Run]:
    """Take the system through the demo month (the first `days` SDs when given). SDs already locked are left
    as they are, so an interrupted load carries on where it stopped. Needs the demo accounts."""
    manifest = json.loads((folder / "manifest.json").read_text())
    maker, checker = _user(MAKER), _user(CHECKER)
    done = []
    with _engine_in_process():
        if mapping.active_version(MappingKind.DEALER_MAPPING) is None:
            load_reference(folder, manifest["reference"], maker)
        for n, day in enumerate(manifest["days"][:days]):
            existing = results.get_run(date.fromisoformat(day["sd"]))
            if existing is not None:
                if existing.status != RunStatus.LOCKED.value:
                    sd = f"{existing.sd:%d %b %Y}"
                    raise DemoLoadError(f"SD {sd} is in the system but not locked: start from an empty database.")
                continue
            opening = folder / manifest["opening_outstanding"] if n == 0 else None
            run = load_day(folder, day, maker, checker, opening)
            done.append(run)
            if log:
                figures = results.figures_for([run])[run.id]
                rate = figures.auto_match_rate
                log(f"SD {run.sd:%d %b %Y}: {figures.total} trades, {rate}% auto-matched, locked")
    return done
