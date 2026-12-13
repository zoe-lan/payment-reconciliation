"""Final statuses, late payments and the final Outstanding Report (5.3: US-13–US-16, US-26, US-27)."""

from __future__ import annotations

import io

import pytest
from openpyxl import load_workbook

from app.engine_adapter import final_pnr
from app.extensions import db
from app.models import (
    AuditLog,
    FinalDecision,
    LatePaymentDecision,
    ResultRow,
    Run,
    RunInput,
    RunStatus,
)
from app.services import closing, decisions, finals, inputs, outstanding, pnr_copies, results
from tests.conftest import login
from tests.integration.conftest import JSON, PNR, finalise_rest

URL = "/runs/{sd}/trades/{side}/{tr}/final"


def _open_trade(run: Run):
    return finals.not_final(run, results.current_match(run))[0]


def _program_final_trade(run: Run):
    match = results.current_match(run)
    detail = finals.details(run, match)
    return next(t for t in results.trades(match, "SUB") if detail[t.id].base is not None)


def _post(client, run: Run, trade, **body):
    url = URL.format(sd=run.sd.isoformat(), side=trade.side, tr=trade.trans_number)
    return client.post(url, json=body, headers=JSON)


def test_maker_sets_a_final_status(client, matched):
    trade = _open_trade(matched)
    before = sum(results.not_finalised_by_status(matched, results.current_match(matched)).values())
    status = finals.ALLOWED[trade.side][0]
    response = _post(client, matched, trade, status=status, bank_ref="1234567A0B1C", reason="Checked the bank")
    assert response.status_code == 200, response.json
    assert response.json["open_total"] == before - 1
    assert response.json["trade"]["final_source"] == "Maker"
    decision = db.session.query(FinalDecision).one()
    assert decision.final_status == status and decision.reason == "Checked the bank"
    assert decision.is_override is False
    entry = db.session.query(AuditLog).filter_by(action="final_decision_changed").one()
    assert entry.before is None and entry.after["status"] == status and entry.reason == "Checked the bank"
    rows = client.get(f"/api/runs/{matched.sd.isoformat()}/trades?side={trade.side}").json["rows"]
    row = next(r for r in rows if r["trans_number"] == trade.trans_number)
    assert row["finalised"] and row["final_status"] == status


def test_the_status_must_be_allowed_and_the_reason_is_optional(client, matched):
    trade = _open_trade(matched)
    allowed = finals.ALLOWED[trade.side]
    wrong = "Credit Not Received" if trade.side == "RED" else "Debit Not Realized"
    response = _post(client, matched, trade, status=wrong, reason="x")
    assert response.status_code == 400 and "must be one of" in response.json["error"]
    assert db.session.query(FinalDecision).count() == 0
    assert _post(client, matched, trade, status=allowed[0], reason=" ").status_code == 200
    assert db.session.query(FinalDecision).one().reason is None


def test_changing_a_program_final_is_an_override(client, matched):
    trade = _program_final_trade(matched)
    base = finals.base_final(matched, results.current_match(matched), trade)
    other = next(s for s in finals.ALLOWED["SUB"] if s != base.status)
    response = _post(client, matched, trade, status=other, reason="Bank confirmed a rejection")
    assert response.json["trade"]["override"] is True
    assert response.json["trade"]["base"]["status"] == base.status
    assert db.session.query(FinalDecision).one().is_override is True


def test_rejected_without_remarks_gets_the_rejection_remark(client, matched):
    trade = _program_final_trade(matched)
    _post(client, matched, trade, status="Rejected", bank_ref="", reason="Failed trade")
    assert db.session.query(FinalDecision).one().bank_ref == "Rejection"


def test_only_a_maker_decides(client, matched):
    trade = _open_trade(matched)
    client.post("/logout")
    login(client, "chris.wong")
    assert _post(client, matched, trade, status="Reconciled", reason="x").status_code == 403
    page = client.get(f"/runs/{matched.sd.isoformat()}/results").data
    assert b'data-can-decide="false"' in page


def test_remove_a_decision(client, matched):
    trade = _open_trade(matched)
    _post(client, matched, trade, status=finals.ALLOWED[trade.side][0], reason="first")
    url = URL.format(sd=matched.sd.isoformat(), side=trade.side, tr=trade.trans_number) + "/remove"
    response = client.post(url, json={"reason": ""}, headers=JSON)
    assert response.status_code == 200 and response.json["trade"]["final_status"] is None
    assert db.session.query(FinalDecision).count() == 0


def test_a_stale_version_is_refused(client, matched):
    trade = _open_trade(matched)
    status = finals.ALLOWED[trade.side][0]
    _post(client, matched, trade, status=status, reason="first")
    _post(client, matched, trade, status=status, reason="second", version=1)
    response = _post(client, matched, trade, status=status, reason="third", version=1)
    assert response.status_code == 409


def test_a_decision_after_the_close_makes_it_out_of_date(client, matched, users):
    finalise_rest(matched, users["maker"])
    client.post(f"/runs/{matched.sd.isoformat()}/close", headers=JSON)
    db.session.refresh(matched)
    assert matched.status == RunStatus.CLOSED.value
    trade = _program_final_trade(matched)
    _post(client, matched, trade, status="Rejected", reason="Bank returned the money")
    db.session.refresh(matched)
    assert matched.status == RunStatus.PROCESSED.value and matched.close_stale
    assert b"out of date" in client.get(f"/runs/{matched.sd.isoformat()}/close").data


def test_a_locked_run_refuses_decisions(client, matched):
    trade = _open_trade(matched)
    matched.status = RunStatus.LOCKED.value
    db.session.commit()
    response = _post(client, matched, trade, status=finals.ALLOWED[trade.side][0], reason="x")
    assert response.status_code == 400 and "locked" in response.json["error"]


def test_matching_again_keeps_decisions_and_flags_changes(client, matched):
    trade = _open_trade(matched)
    _post(client, matched, trade, status=finals.ALLOWED[trade.side][0], reason="kept")
    assert client.post(f"/runs/{matched.sd.isoformat()}/match", headers=JSON).json["status"] == "succeeded"
    match = results.current_match(matched)
    detail = finals.details(matched, match)
    again = next(t for t in results.trades(match, trade.side) if t.trans_number == trade.trans_number)
    assert detail[again.id].final.source == "maker"
    assert detail[again.id].program_changed is False
    decision = db.session.query(FinalDecision).one()
    decision.program_status_at_decision = "Unmatched" if again.program_status != "Unmatched" else "Manual"
    db.session.commit()
    rows = client.get(f"/api/runs/{matched.sd.isoformat()}/trades?side={trade.side}").json["rows"]
    assert next(r for r in rows if r["trans_number"] == trade.trans_number)["program_changed"] is True


def test_pnr_with_finals_download(client, matched):
    trade = _open_trade(matched)
    status = finals.ALLOWED[trade.side][0]
    _post(client, matched, trade, status=status, bank_ref="7654321B0C2D", reason="x")
    response = client.get(f"/runs/{matched.sd.isoformat()}/downloads/pnr-with-finals")
    assert response.status_code == 200
    wb = load_workbook(io.BytesIO(response.data))
    sheet = finals.SHEET[trade.side]
    ws = wb[sheet]
    values = [c.value for c in ws[trade.pr_row]]
    assert status in values and "7654321B0C2D" in values


# ---------------------------------------------------------------- late payments


def _late_sheet(run: Run, tr: str, ref: str, sd: str = "2026-11-19", result: str = "review") -> None:
    match = results.current_match(run)
    db.session.query(ResultRow).filter_by(engine_run_id=match.id, sheet="late_payments").delete()
    columns = [
        "Result",
        "TR",
        "SD",
        "Fund",
        "Dealer",
        "Amount",
        "Bank Reference",
        "Received",
        "Action",
        "Checks",
    ]
    dnr_columns = ["TR", "SD", "Fund", "Currency", "Amount", "Bank Reference", "How"]
    meta = {
        "title": "Late Payments",
        "columns": [],
        "sections": [
            {"title": "Late payments received today", "columns": columns},
            {"title": "Held-back redemptions – a debit may be the payment: check", "columns": dnr_columns},
        ],
    }
    db.session.add(ResultRow(engine_run_id=match.id, sheet="late_payments", row_no=0, data=meta))
    values = [result, tr, sd, "NSEF", "Dealer", 1000.0, ref, "2026-11-20", "Confirm", "6 later trade: NO"]
    db.session.add(
        ResultRow(engine_run_id=match.id, sheet="late_payments", row_no=1, data={"values": values, "section": 0})
    )
    dnr = ["2000002", sd, "NSEF", "SGD", 500.0, "", "2 debits of 500.00 fit the payee – pick one"]
    db.session.add(
        ResultRow(engine_run_id=match.id, sheet="late_payments", row_no=2, data={"values": dnr, "section": 1})
    )
    db.session.commit()


def _earlier_run_with_pnr(run: Run, users, sd_text: str = "2026-11-19") -> Run:
    from datetime import date

    earlier = Run(sd=date.fromisoformat(sd_text), status=RunStatus.DRAFT.value)
    db.session.add(earlier)
    db.session.flush()
    pnr_file = inputs.files_for(run)[inputs.FileType.PNR][0].file
    db.session.add(RunInput(run_id=earlier.id, input_file_id=pnr_file.id, slot="pnr", added_by_id=users["maker"].id))
    db.session.commit()
    return earlier


def _sub_trade_number() -> str:
    from recon import readers

    trades = readers.read_pr_sheets(PNR, ["Subscription"])["Subscription"].trades
    return str(trades.iloc[0]["Trans Number"]).replace(".0", "")


def test_green_late_payment_must_be_decided_before_the_close(client, matched, users):
    finalise_rest(matched, users["maker"])
    _late_sheet(matched, "1000001", "6212323D0F01")
    found = closing.checks(matched)
    assert "1 late payment to confirm" in found.blockers
    page = client.get(f"/runs/{matched.sd.isoformat()}/late").data
    assert b"1 to confirm" in page and b"Not this trade" in page
    key = decisions.late_items(matched)[0].key
    url = f"/runs/{matched.sd.isoformat()}/late/decision"
    client.post(url, data={"key": key, "decision": "advance", "reason": ""})  # a reason is optional
    assert db.session.query(LatePaymentDecision).one().decision == "advance"
    assert closing.checks(matched).ready


def test_confirming_needs_the_earlier_pnr_and_is_written_into_its_copy(client, matched, users, tmp_path):
    tr = _sub_trade_number()
    _late_sheet(matched, tr, "6212323D0F01")
    key = decisions.late_items(matched)[0].key
    url = f"/runs/{matched.sd.isoformat()}/late/decision"
    page = client.post(url, data={"key": key, "decision": "confirm"}, follow_redirects=True).data
    assert b"is not in the system" in page
    _earlier_run_with_pnr(matched, users)
    client.post(url, data={"key": key, "decision": "confirm"})
    assert db.session.query(LatePaymentDecision).one().bank_ref == "6212323D0F01"
    assert decisions.confirmations(matched)[0][1:] == ("Subscription", tr, "6212323D0F01")

    from app.models import MappingKind
    from app.services import mapping

    versions = {kind: mapping.active_version(kind) for kind in MappingKind}
    files = inputs.run_files(matched, versions)
    notes = pnr_copies.prepare(matched, files, tmp_path, with_confirmations=True)
    assert notes == []
    copy = files.earlier_pnr[min(files.earlier_pnr)]
    assert copy.parent == tmp_path / "earlier"
    typed = final_pnr.finals_in_file(copy)["Subscription"]
    assert ("Reconciled", "6212323D0F01") in typed.values()


def test_held_back_redemption_is_confirmed_with_a_debit_reference(client, matched, users):
    _late_sheet(matched, "1000001", "6212323D0F01")
    _earlier_run_with_pnr(matched, users)
    key = next(i.key for i in decisions.late_items(matched) if i.kind == "dnr")
    url = f"/runs/{matched.sd.isoformat()}/late/decision"
    page = client.post(
        url, data={"key": key, "decision": "confirm", "bank_ref": "abc", "reason": "x"}, follow_redirects=True
    ).data
    assert b"bank reference of the debit" in page
    client.post(url, data={"key": key, "decision": "confirm", "bank_ref": "6212323d0f09", "reason": "Paid"})
    assert db.session.query(LatePaymentDecision).one().bank_ref == "6212323D0F09"
    client.post(url, data={"key": key, "action": "remove"})
    assert db.session.query(LatePaymentDecision).count() == 0


# ---------------------------------------------------------------- final Outstanding Report


@pytest.fixture
def closed(client, matched, users):
    finalise_rest(matched, users["maker"])
    assert client.post(f"/runs/{matched.sd.isoformat()}/close", headers=JSON).json["status"] == "succeeded"
    db.session.refresh(matched)
    return matched


def _upload(client, run: Run, path, name="Daily Outstanding Report final.xlsx"):
    return client.post(
        f"/runs/{run.sd.isoformat()}/outstanding",
        data={"file": (io.BytesIO(path.read_bytes()), name)},
        content_type="multipart/form-data",
        follow_redirects=True,
    )


def test_outstanding_needs_a_close(client, matched):
    page = client.get(f"/runs/{matched.sd.isoformat()}/outstanding").data
    assert b"Run the close first" in page
    assert outstanding.state(matched).problems == ["Save the final Outstanding Report"]


def test_upload_the_draft_as_final(client, closed):
    draft = closing.output_file(closed, "outstanding_draft")
    page = _upload(client, closed, draft).data
    assert b"0 differences from the draft" in page
    version = outstanding.latest_final(closed)
    assert version.sgd_difference == closed.sgd_difference
    assert version.usd_difference == closed.usd_difference
    assert outstanding.is_current(version, closed)
    assert b"Balanced" in page or b"Not balanced" in page
    assert db.session.query(AuditLog).filter_by(action="outstanding_final_uploaded").count() == 1


def test_differences_need_reasons(client, closed, tmp_path):
    draft = closing.output_file(closed, "outstanding_draft")
    wb = load_workbook(draft)
    ws = next(s for s in wb.worksheets if s.title.strip().startswith("(SGD)"))
    from recon.close import osfile

    section = osfile.find_section(ws, osfile.CNR)
    first = section.rows[0]
    ws.cell(first, section.columns["Comments"]).value = "Called the dealer: pays tomorrow"
    edited = tmp_path / "final.xlsx"
    wb.save(edited)
    _upload(client, closed, edited)
    version = outstanding.latest_final(closed)
    assert len(version.diffs) == 1
    diff = version.diffs[0]
    assert diff.change_type == "changed" and set(diff.final_value) == {"Comments"}
    assert any("without a reason" in p for p in outstanding.state(closed).problems)

    client.post(f"/runs/{closed.sd.isoformat()}/outstanding/reasons", data={f"reason-{diff.id}": "Dealer called"})
    db.session.refresh(diff)
    assert diff.reason == "Dealer called"
    assert not any("without a reason" in p for p in outstanding.state(closed).problems)

    _upload(client, closed, edited)  # the same difference uploaded again keeps its reason
    assert outstanding.latest_final(closed).diffs[0].reason == "Dealer called"


def test_a_file_that_is_not_an_outstanding_report_is_refused(client, closed, tmp_path):
    page = _upload(client, closed, PNR, name="wrong.xlsx").data
    assert b"(SGD) tab" in page or b"cannot be read" in page
    text = tmp_path / "notes.txt"
    text.write_text("hello")
    assert b"Excel file" in _upload(client, closed, text, name="notes.txt").data
    assert outstanding.latest_final(closed) is None


def test_running_the_close_again_needs_a_new_final(client, closed):
    _upload(client, closed, closing.output_file(closed, "outstanding_draft"))
    client.post(f"/runs/{closed.sd.isoformat()}/close", headers=JSON)
    assert not outstanding.is_current(outstanding.latest_final(closed), closed)
    assert b"Out of date: save again" in client.get(f"/runs/{closed.sd.isoformat()}/outstanding").data


def test_files_can_be_replaced_after_the_close_and_matching_run_again(client, closed, tmp_path):
    """US-27 after a close: a corrected file is uploaded, matching runs again, decisions stay and the close
    has to be run again."""
    from openpyxl import load_workbook as load

    bank_statement = next(p for p in (PNR.parents[1] / "Bank Statement").glob("*.xlsx"))
    wb = load(bank_statement)
    wb.properties.title = "corrected"
    corrected = tmp_path / bank_statement.name
    wb.save(corrected)
    response = client.post(
        f"/runs/{closed.sd.isoformat()}/inputs",
        data={"file": (io.BytesIO(corrected.read_bytes()), corrected.name)},
        headers=JSON,
        content_type="multipart/form-data",
    )
    assert response.json["result"]["outcome"] == "replaced", response.json
    decisions_before = db.session.query(FinalDecision).count()
    assert client.post(f"/runs/{closed.sd.isoformat()}/match", headers=JSON).json["status"] == "succeeded"
    db.session.refresh(closed)
    assert closed.status == RunStatus.PROCESSED.value and closed.close_stale
    assert db.session.query(FinalDecision).count() == decisions_before
    assert b"out of date" in client.get(f"/runs/{closed.sd.isoformat()}/close").data
    assert client.post(f"/runs/{closed.sd.isoformat()}/close", headers=JSON).json["status"] == "succeeded"
    db.session.refresh(closed)
    assert closed.status == RunStatus.CLOSED.value and not closed.close_stale


def test_a_malformed_body_is_refused_before_the_service(client, matched):
    trade = _open_trade(matched)
    response = _post(client, matched, trade, status="Reconciled", reason="x" * 2001)
    assert response.status_code == 400
    assert response.json["error"].startswith("Invalid request: reason")
    response = _post(client, matched, trade, status="Reconciled", owner="someone")
    assert response.status_code == 400 and "owner" in response.json["error"]
    assert db.session.query(FinalDecision).count() == 0
