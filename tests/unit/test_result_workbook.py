"""Reading the engine's result workbook (app.engine_adapter.result_workbook)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
from openpyxl import Workbook, load_workbook

from app.engine_adapter import runner
from app.engine_adapter.result_workbook import (
    ResultFileError,
    derive_checks,
    read_result_workbook,
)
from tests.conftest import DEMO_DIR


@pytest.fixture(scope="module")
def parsed(demo_result):
    return read_result_workbook(demo_result)


def _workbook_trades(path):
    """Independent reading with openpyxl: (side, trans number) -> the cells shown on screen."""
    wb = load_workbook(path, read_only=True, data_only=True)
    out = {}
    for sheet, side in (("Redemption", "RED"), ("Subscription", "SUB")):
        rows = list(wb[sheet].iter_rows(values_only=True))
        h = next(i for i, r in enumerate(rows[:10]) if r and "Trans Number" in r)
        col = {name: i for i, name in enumerate(rows[h]) if name}
        for r in rows[h + 1 :]:
            if r[col["Trans Number"]] is None:
                continue
            out[(side, str(int(r[col["Trans Number"]])))] = {
                "status": r[col["Status"]],
                "remarks": r[col["Remarks (Net amount)"]] or None,
                "pr_status": r[col["P&R Status"]] or None,
                "net": round(float(r[col["Net Amount"]]), 2),
                "reason_code": r[col["Reason Code"]] or None,
            }
    return out


def test_settlement_date_and_counts(parsed, demo_sd):
    scenarios = json.loads((DEMO_DIR / "scenarios.json").read_text())
    assert parsed.sd == demo_sd
    assert len(parsed.trades) == len(scenarios["trades"])


def test_every_trade_equals_the_workbook(parsed, demo_result):
    expected = _workbook_trades(demo_result)
    got = {
        (t.side, t.trans_number): {
            "status": t.program_status,
            "remarks": t.remarks,
            "pr_status": t.pr_status,
            "net": float(t.net),
            "reason_code": t.reason_code,
        }
        for t in parsed.trades
    }
    assert got == expected


def test_amounts_are_exact_decimals(parsed):
    assert all(isinstance(t.net, Decimal) and t.net == t.net.quantize(Decimal("0.01")) for t in parsed.trades)


def test_groups_and_evidence(parsed):
    by_status = {}
    for g in parsed.groups:
        by_status.setdefault((g.side, g.status, g.reason_code), g)
    name_mismatch = by_status[("RED", "Name Mismatch", None)]
    assert {c.name: c.result for c in name_mismatch.checks} == {"Amount": "pass", "Beneficiary": "fail"}
    not_found = by_status[("RED", "Unmatched", "Amount Not Found")]
    assert {c.name: c.result for c in not_found.checks} == {"Amount": "fail", "Beneficiary": "skip"}
    reconciled_sub = next(g for g in parsed.groups if g.side == "SUB" and g.status == "Reconciled")
    assert {c.name for c in reconciled_sub.checks} >= {"Amount", "Payer", "Arrival"}
    assert all(c.result == "pass" for c in reconciled_sub.checks)


def test_trades_point_to_their_group(parsed):
    keys = {(g.side, g.group_key) for g in parsed.groups}
    grouped = [t for t in parsed.trades if t.group_key]
    assert grouped and all((t.side, t.group_key) in keys for t in grouped)


def test_bank_statement_sheet_keeps_rows_and_colours(parsed, demo_result):
    sheet = parsed.sheets["bank_credits_sgd"]
    ws = load_workbook(demo_result, read_only=True)["Bank Credits - SGD"]
    data_rows = [r for r in list(ws.iter_rows(values_only=True))[2:] if any(v is not None for v in r)]
    assert len(sheet.rows) == len(data_rows)
    assert sheet.columns[:3] == ["Recon Status", "Matched Trans Number(s)", "Reason"]
    assert "Amount" in sheet.money_columns and sheet.note.startswith("Colours:")
    reconciled = [r for r in sheet.rows if r.values[0] == "Reconciled"]
    assert reconciled and all(r.colour == "FFFF00" and r.fill_row for r in reconciled)


def test_late_payments_sections(tmp_path):
    """Uses the engine's own writer, so the reader follows the real layout."""
    from recon.close.report import write_late_sheet

    late = {
        "received": [
            {"Result": "matched", "TR": "1001", "SD": date(2026, 11, 18), "Fund": "NWAE", "Dealer": "A",
             "Amount": 2500.0, "Bank Reference": "REF1", "Received": date(2026, 11, 20), "Action": "Delete",
             "Checks": "all passed"},
            {"Result": "review", "TR": "1002", "SD": date(2026, 11, 18), "Fund": "NWIN", "Dealer": "B",
             "Amount": 1000.0, "Bank Reference": "REF2", "Received": date(2026, 11, 20), "Action": "Confirm",
             "Checks": "later trade of the same amount"},
        ],
        "waiting": [{"TR": "1003", "SD": date(2026, 11, 12), "Fund": "NWGB", "Amount": 3000.0, "Days": 6,
                     "Comments": "Following up", "Note": None}],
        "dnr": {"paid": [], "review": [], "waiting": []},
    }  # fmt: skip
    wb = Workbook()
    write_late_sheet(wb, late)
    path = tmp_path / "Recon Result - SD 20 Nov 2026.xlsx"
    wb.save(path)

    from app.engine_adapter.result_workbook import _read_sections

    sheet = _read_sections(load_workbook(path)["Late Payments"], "late_payments")
    titles = [s["title"] for s in sheet.sections]
    assert len(sheet.sections) == 5 and titles[0].startswith("Late payments received today")
    received = [r for r in sheet.rows if r.section == 0]
    assert [r.values[1] for r in received] == ["1001", "1002"]
    assert [r.colour for r in received] == ["FFFF00", "92D050"]
    assert "Amount" in sheet.sections[0]["money_columns"]
    assert [r.values[0] for r in sheet.rows if r.section == 1] == ["1003"]
    assert not [r for r in sheet.rows if r.section and r.section > 1]  # "none" rows are not data


def test_not_a_result_file(tmp_path):
    path = tmp_path / "other.xlsx"
    Workbook().save(path)
    with pytest.raises(ResultFileError):
        read_result_workbook(path)
    (tmp_path / "broken.xlsx").write_text("not excel")
    with pytest.raises(ResultFileError):
        read_result_workbook(tmp_path / "broken.xlsx")


def test_checks_follow_the_engine_verdict():
    sub = {
        "Status": "Matched - Pending Review",
        "Rule": "Sub_Payment_Rules row 2: Dealer Account X | Payer: ACME | Group: Single | Arrival: SD",
        "Group Net Total": 100.0,
        "Bank Statement Amount": 100.0,
        "Bank Statement As of Date": "2026-11-19",
        "Expected Arrival": "SD",
        "Payer (ORG)": "ACME LTD",
        "Outstanding Check": "VD 19 Nov: advance – amount 100.00",
        "Reason": "Please confirm: advance payment – previous Outstanding differs | Amount matched",
    }
    checks = {c.name: c for c in derive_checks("SUB", sub)}
    assert checks["Payer"].result == "pass" and checks["Payer"].expected == "ACME"
    assert checks["Arrival"].actual == "19 Nov 2026"
    assert checks["Previous Outstanding"].result == "fail"
    red = {
        "Status": "Unmatched",
        "Reason Code": "Mapping Missing",
        "Group Net Total": 5.0,
        "Bank Statement Amount": 5.0,
        "Mapping Keyword": "(none)",
        "Bank Statement Beneficiary (BNF)": "X",
    }
    checks = {c.name: c for c in derive_checks("RED", red)}
    assert checks["Beneficiary"].expected == "Not in Dealer Mapping" and checks["Beneficiary"].result == "fail"


def test_engine_config_paths_are_made_absolute(tmp_path):
    config = runner.write_config(DEMO_DIR / "engine.ini", tmp_path)
    text = config.read_text()
    assert str((DEMO_DIR / "inputs").resolve()) in text
    assert f"output_folder = {tmp_path / 'output'}" in text
    assert "../demo_data" not in text
