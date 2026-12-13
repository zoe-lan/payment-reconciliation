"""Runs the rule engine's own test suites (engine/tests) and checks the expected counts."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ENGINE_DIR = Path(__file__).resolve().parents[2] / "engine"

SUITES = [
    ("test_new_modules.py", 49),
    ("test_close.py", 29),
]


@pytest.mark.engine
@pytest.mark.parametrize(("script", "expected"), SUITES, ids=[s[0] for s in SUITES])
def test_engine_suite(script: str, expected: int) -> None:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    completed = subprocess.run(
        [sys.executable, f"tests/{script}"],
        cwd=ENGINE_DIR,
        capture_output=True,
        text=True,
        timeout=600,
        env=env,
    )
    output = completed.stdout + completed.stderr
    match = re.search(r"(\d+)/(\d+) checks passed", output)
    assert match, output[-2000:]
    passed, total = int(match.group(1)), int(match.group(2))
    assert (passed, total) == (expected, expected), output[-2000:]
    assert completed.returncode == 0
