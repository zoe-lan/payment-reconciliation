"""Recognising input files by content (US-08), on the demo data."""

from __future__ import annotations

from datetime import date

import pytest

from app.engine_adapter.inputs import NotRecognised, identify
from app.models import FileType
from tests.conftest import DEMO_DIR

INPUTS = DEMO_DIR / "inputs"


@pytest.mark.parametrize(
    ("path", "kind", "business_date"),
    [
        (
            "Payment and Reconciliation/Payment and Reconciliation Record - SD 20 Nov 2026.xlsx",
            FileType.PNR,
            date(2026, 11, 20),
        ),
        ("Bank Statement/Bank Statement Report.xlsx", FileType.BANK_STATEMENT, date(2026, 11, 20)),
        (
            "Outstanding Reporting/Daily Outstanding Report_NWS_VD19112026.xlsx",
            FileType.PREV_OUTSTANDING,
            date(2026, 11, 19),
        ),
        ("Dealer Mapping.xlsx", FileType.DEALER_MAPPING, None),
        ("Fund Holiday 2026.xlsx", FileType.FUND_HOLIDAY, None),
        ("Fund Matrix.xlsx", FileType.FUND_MATRIX, None),
    ],
)
def test_demo_inputs(path, kind, business_date):
    found = identify(INPUTS / path, (INPUTS / path).name, fund_matrix_sheets=["Fund Matrix"])
    assert found.kind == kind
    assert found.business_date == business_date


def test_name_does_not_decide():
    found = identify(INPUTS / "Bank Statement" / "Bank Statement Report.xlsx", "Payment and Reconciliation Record.xlsx")
    assert found.kind == FileType.BANK_STATEMENT


def test_pnr_summary_and_details():
    path = INPUTS / "Payment and Reconciliation" / "Payment and Reconciliation Record - SD 20 Nov 2026.xlsx"
    found = identify(path, path.name)
    assert found.summary == "SD 20 Nov 2026 · 9 redemptions · 9 subscriptions"
    assert found.info["sd_counts"]["Redemption"] == {"2026-11-20": 9}


def test_unknown_files(tmp_path):
    other = tmp_path / "other.xlsx"
    from openpyxl import Workbook

    Workbook().save(other)
    with pytest.raises(NotRecognised, match="not one of the inputs"):
        identify(other, other.name)
    with pytest.raises(NotRecognised, match="Only Excel"):
        identify(other, "notes.csv")
    broken = tmp_path / "broken.xlsx"
    broken.write_bytes(b"not a workbook")
    with pytest.raises(NotRecognised, match="cannot be read"):
        identify(broken, broken.name)
