"""Loading the demo month (flask load-demo): each SD goes from upload to lock through the system's services.

The first days run in every test run; the whole month (about eight minutes) with: pytest -m demo
"""

from __future__ import annotations

import json
from collections import Counter

import pytest
from sqlalchemy import select

from app.extensions import db
from app.models import FileType, Role, Run, RunStatus, TradeResult
from app.services import demo, finals, inputs, results

FINALS = {"Reconciled", "Credit Not Received", "Rejected", "Debit Not Realized"}
PROGRAM = {"Reconciled", "Credit Not Received", "Rejected", "Unmatched"}


@pytest.fixture
def demo_users(make_user):
    return make_user(demo.MAKER, [Role.MAKER]), make_user(demo.CHECKER, [Role.CHECKER])


def _check(runs: list[Run]) -> Counter:
    manifest = {d["sd"]: d for d in json.loads((demo.MONTH_DIR / "manifest.json").read_text())["days"]}
    program: Counter = Counter()
    for run in runs:
        assert run.status == RunStatus.LOCKED.value
        assert run.sgd_difference == 0 and run.usd_difference == 0
        match = results.current_match(run)
        trades = db.session.scalars(select(TradeResult).where(TradeResult.engine_run_id == match.id)).all()
        final = Counter(f.status for f in finals.for_trades(run, match).values())
        assert final == Counter(manifest[run.sd.isoformat()]["outcomes"]), run.sd
        for t in trades:
            program[t.program_status] += 1
            if t.program_status == "Unmatched":  # held back: the maker's final is Debit Not Realized
                assert t.reason_code == "Amount Not Found"
    assert set(program) <= PROGRAM
    return program


def test_the_first_days_load_and_lock(app, demo_users):
    first = demo.load_month(days=1)
    runs = first + demo.load_month(days=2)  # a second load carries on after the locked SD
    assert [r.sd.isoformat() for r in runs] == ["2026-11-02", "2026-11-03"]
    program = _check(runs)
    assert program["Reconciled"] / sum(program.values()) > 0.9
    carried = inputs.files_for(runs[1])[FileType.PREV_OUTSTANDING]
    assert carried and carried[0].carried  # the second SD used the first SD's final Outstanding Report


def test_load_demo_stops_with_the_reason(app):
    runner = app.test_cli_runner()
    out = runner.invoke(args=["load-demo"])
    assert out.exit_code != 0 and "seed-demo-users" in out.output


@pytest.mark.demo
def test_the_whole_month_loads_and_locks(app, demo_users):
    runs = demo.load_month()
    assert len(runs) == len(json.loads((demo.MONTH_DIR / "manifest.json").read_text())["days"])
    _check(runs)
