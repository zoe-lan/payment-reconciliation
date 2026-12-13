"""The demo month (demo_data/month/): the committed files are what the generator writes, the month keeps to its
brief."""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

import pdfplumber
import pytest
from openpyxl import load_workbook

from scripts.generate_demo_month import DEFAULT_OUT, build

pytestmark = pytest.mark.engine

FINALS = {"Reconciled", "Credit Not Received", "Rejected", "Debit Not Realized"}


def _pdf_text(path: Path) -> list[str]:
    with pdfplumber.open(path) as pdf:
        return [page.extract_text() or "" for page in pdf.pages]


def _xlsx_parts(path: Path) -> dict[str, bytes]:
    # zlib builds compress the same parts to different bytes: compare the parts, not the zip
    with zipfile.ZipFile(path) as z:
        return {info.filename: z.read(info) for info in z.infolist()}


@pytest.fixture(scope="module")
def fresh(tmp_path_factory) -> Path:
    return build(tmp_path_factory.mktemp("month") / "month")


def test_the_committed_month_is_what_the_generator_writes(fresh):
    committed = sorted(p.relative_to(DEFAULT_OUT) for p in DEFAULT_OUT.rglob("*") if p.is_file())
    written = sorted(p.relative_to(fresh) for p in fresh.rglob("*") if p.is_file())
    assert committed == written, "run: python scripts/generate_demo_month.py"
    for name in written:
        if name.suffix == ".pdf":  # the PDF library stamps its own version: compare what the engine reads
            assert _pdf_text(fresh / name) == _pdf_text(DEFAULT_OUT / name), f"{name} differs"
        elif name.suffix == ".xlsx":
            assert _xlsx_parts(fresh / name) == _xlsx_parts(DEFAULT_OUT / name), f"{name} differs"
        else:
            assert (fresh / name).read_bytes() == (DEFAULT_OUT / name).read_bytes(), f"{name} differs"


def test_the_month_keeps_to_its_brief():
    days = json.loads((DEFAULT_OUT / "manifest.json").read_text())["days"]
    assert len(days) >= 20
    assert all(500 <= d["trades"] <= 700 for d in days)
    outcomes: dict[str, int] = {}
    for d in days:
        assert set(d["outcomes"]) <= FINALS, d["sd"]
        for key, n in d["outcomes"].items():
            outcomes[key] = outcomes.get(key, 0) + n
        assert len(d["held_back"]) == d["outcomes"].get("Debit Not Realized", 0)
    assert set(outcomes) == FINALS  # every final status appears in the month
    assert outcomes["Reconciled"] / sum(outcomes.values()) > 0.9
