"""Runs the rule engine on freshly generated demo data and checks every trade's status against
scenarios.json. Needs no company files, so it also runs in CI."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from openpyxl import load_workbook

from scripts.generate_demo_data import ENGINE_DIR, build

pytestmark = pytest.mark.engine


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    out = build(tmp_path_factory.mktemp("demo"))
    sd = json.loads((out / "scenarios.json").read_text())["sd"]
    completed = subprocess.run(
        [sys.executable, "run_recon.py", sd, "--config", str(out / "engine.ini"), "--no-db"],
        cwd=ENGINE_DIR,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert completed.returncode == 0, completed.stdout[-3000:] + completed.stderr[-3000:]
    return out


def _statuses(result: Path) -> dict:
    wb = load_workbook(result, read_only=True, data_only=True)
    got = {}
    for sheet, side in (("Redemption", "RED"), ("Subscription", "SUB")):
        rows = list(wb[sheet].iter_rows(values_only=True))
        h = next(i for i, r in enumerate(rows[:10]) if r and "Trans Number" in r)
        col = {name: i for i, name in enumerate(rows[h]) if name}
        for r in rows[h + 1 :]:
            if r[col["Trans Number"]] is not None:
                got[(side, int(r[col["Trans Number"]]))] = r[col["Status"]]
    return got


def test_every_trade_gets_the_expected_status(demo):
    scenarios = json.loads((demo / "scenarios.json").read_text())
    result = next((demo / "output").glob("Recon Result - SD *.xlsx"))
    got = _statuses(result)
    wrong = [
        f"{t['side']} {t['trans_number']} ({t['scenario']}): expected {t['expected_status']}, "
        f"got {got.get((t['side'], t['trans_number']))}"
        for t in scenarios["trades"]
        if got.get((t["side"], t["trans_number"])) != t["expected_status"]
    ]
    assert not wrong, "\n".join(wrong)


def test_collection_transfer_is_set_aside(demo):
    result = next((demo / "output").glob("Recon Result - SD *.xlsx"))
    ws = load_workbook(result, read_only=True, data_only=True)["Bank Credits - SGD"]
    values = {str(v) for row in ws.iter_rows(values_only=True) for v in row if v is not None}
    assert "Collection Account" in values


def test_generation_is_repeatable(tmp_path):
    a, b = build(tmp_path / "a"), build(tmp_path / "b")
    for f in sorted(p.relative_to(a) for p in a.rglob("*.xlsx")):
        assert (a / f).read_bytes() == (b / f).read_bytes(), f"{f} differs between two runs"
