"""Submit, review, lock, return, audit trail, edit lock and the next SD (5.4: US-17–US-22, US-28, US-29).

Uses the demo days as a maker would: every trade the program leaves open gets the final of its story, so
the close balances; the draft is uploaded as the final Outstanding Report.
"""

from __future__ import annotations

import io
import json
from datetime import date, timedelta

import pytest

from app.extensions import db
from app.models import AuditLog, EditLock, Role, Run, RunStatus, utcnow
from app.services import outstanding, results, review
from tests.conftest import DEMO_DIR, login
from tests.integration.conftest import JSON

SCENARIOS = json.loads((DEMO_DIR / "scenarios.json").read_text())
SECOND = DEMO_DIR / SCENARIOS["second_day"]["folder"]


def _story_finals(client, run: Run, trades: list[dict]) -> None:
    for t in trades:
        if not t.get("final_status"):
            continue
        response = client.post(
            f"/runs/{run.sd.isoformat()}/trades/{t['side']}/{t['trans_number']}/final",
            json={"status": t["final_status"], "bank_ref": t["final_remarks"], "reason": t["scenario"]},
            headers=JSON,
        )
        assert response.status_code == 200, response.json


def _close_and_upload_final(client, run: Run) -> None:
    assert client.post(f"/runs/{run.sd.isoformat()}/close", headers=JSON).json["status"] == "succeeded"
    db.session.refresh(run)
    assert run.sgd_difference == 0 and run.usd_difference == 0, (run.sgd_difference, run.usd_difference)
    from app.services import closing

    final = _fill_yellow_cells(closing.output_file(run, "outstanding_draft"), run.sd)
    client.post(
        f"/runs/{run.sd.isoformat()}/outstanding",
        data={"file": (io.BytesIO(final), "Daily Outstanding Report final.xlsx")},
        content_type="multipart/form-data",
    )
    version = outstanding.latest_final(run)
    reasons = {f"reason-{d.id}": "Filled in from the dealer's advice" for d in version.diffs}
    client.post(f"/runs/{run.sd.isoformat()}/outstanding/reasons", data=reasons)


def _fill_yellow_cells(draft, sd: date) -> bytes:
    """What the maker does in Excel: every yellow cell the close left empty gets a value."""
    from datetime import datetime

    from openpyxl import load_workbook

    from app.engine_adapter import outstanding_file

    wb = load_workbook(draft)
    values = {"Fund": "NWAE", "TD": datetime(sd.year, sd.month, sd.day), "SD": datetime(2026, 12, 4)}
    for currency, _section, row, column in outstanding_file.read(draft).to_fill:
        ws = next(s for s in wb.worksheets if s.title.strip().startswith(f"({currency})"))
        header = next(r for r in range(row, 0, -1) if ws.cell(r, 3).value == "Transaction Nb")
        col = next(c for c in range(1, 15) if ws.cell(header, c).value == column)
        ws.cell(row, col).value = values.get(column, "Advance for a later trade")
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


@pytest.fixture
def ready(client, matched):
    _story_finals(client, matched, SCENARIOS["trades"])
    _close_and_upload_final(client, matched)
    return matched


def _submit(client, run: Run):
    return client.post(f"/runs/{run.sd.isoformat()}/review/submit", follow_redirects=True)


def test_submit_waits_for_the_conditions(client, matched):
    page = _submit(client, matched).data
    assert b"Cannot submit yet" in page
    page = client.get(f"/runs/{matched.sd.isoformat()}/review").data
    assert b'id="submit-run" disabled' in page


def test_submit_approve_and_lock(client, ready):
    sd = ready.sd.isoformat()
    assert all(c.ok for c in review.conditions(ready))
    assert b"Submitted for review." in _submit(client, ready).data
    db.session.refresh(ready)
    assert ready.status == RunStatus.SUBMITTED.value
    assert client.post(f"/runs/{sd}/review/approve").status_code == 403  # the maker has no checker role

    client.post("/logout")
    login(client, "bella.lim")
    page = client.get(f"/runs/{sd}/review").data
    assert b'id="approve-run"' in page
    assert b"Approved and locked." in client.post(f"/runs/{sd}/review/approve", follow_redirects=True).data
    db.session.refresh(ready)
    assert ready.status == RunStatus.LOCKED.value and ready.locked_at is not None
    response = client.get(f"/runs/{sd}/downloads/official-outstanding")
    assert response.status_code == 200
    assert "Daily Outstanding Report_NWS_VD20112026.xlsx" in response.headers["Content-Disposition"]
    actions = {a.action for a in db.session.query(AuditLog)}
    assert {"run_submit", "run_approve", "outstanding_official_created"} <= actions


def test_a_locked_run_refuses_every_change(client, ready, make_user):
    sd = ready.sd.isoformat()
    _submit(client, ready)
    make_user("dan.ho", [Role.CHECKER])
    client.post("/logout")
    login(client, "dan.ho")
    client.post(f"/runs/{sd}/review/approve")
    client.post("/logout")
    login(client, "alex.tan")
    trade = SCENARIOS["trades"][0]
    url = f"/runs/{sd}/trades/{trade['side']}/{trade['trans_number']}/final"
    response = client.post(url, json={"status": "Reconciled", "reason": "x"}, headers=JSON)
    assert response.status_code == 400 and "locked" in response.json["error"]
    assert client.post(f"/runs/{sd}/close", headers=JSON).status_code == 400
    assert client.post(f"/runs/{sd}/match", headers=JSON).status_code == 400
    upload = client.post(
        f"/runs/{sd}/inputs",
        data={"file": (io.BytesIO(b"x"), "file.xlsx")},
        headers=JSON,
        content_type="multipart/form-data",
    )
    assert upload.status_code == 400
    assert outstanding.can_upload(ready, ready.maker) is False


def test_return_needs_a_comment_and_the_maker_can_submit_again(client, ready):
    sd = ready.sd.isoformat()
    _submit(client, ready)
    client.post("/logout")
    login(client, "bella.lim")
    assert (
        b"A comment is required"
        in client.post(f"/runs/{sd}/review/return", data={"comment": " "}, follow_redirects=True).data
    )
    client.post(f"/runs/{sd}/review/return", data={"comment": "Please explain the advance rows"})
    db.session.refresh(ready)
    assert ready.status == RunStatus.RETURNED.value
    client.post("/logout")
    login(client, "alex.tan")
    assert b"Returned: Please explain the advance rows" in client.get(f"/runs/{sd}/review").data
    assert b"Submitted for review." in _submit(client, ready).data


def test_the_maker_cannot_approve_their_own_run(client, matched, make_user):
    make_user("erin.koh", [Role.MAKER, Role.CHECKER])
    client.post("/logout")
    login(client, "erin.koh")
    db.session.query(EditLock).delete()
    db.session.commit()
    _story_finals(client, matched, SCENARIOS["trades"])
    _close_and_upload_final(client, matched)
    _submit(client, matched)
    page = client.post(f"/runs/{matched.sd.isoformat()}/review/approve", follow_redirects=True).data
    assert b"The maker of this run cannot review it." in page
    db.session.refresh(matched)
    assert matched.status == RunStatus.SUBMITTED.value


def test_audit_trail_page_filter_and_csv(client, ready):
    sd = ready.sd.isoformat()
    page = client.get(f"/runs/{sd}/audit").data
    assert b"Final status" in page and b"Close finished" in page
    filtered = client.get(f"/runs/{sd}/audit?action=final_decision_changed").data
    assert b"Close finished" not in filtered.split(b"<tbody>")[1]
    csv = client.get(f"/runs/{sd}/audit?format=csv")
    assert csv.mimetype == "text/csv"
    lines = csv.data.decode().splitlines()
    assert lines[0].startswith("Time (UTC),User,Action") and len(lines) > 5


def test_one_maker_edits_an_sd_at_a_time(client, matched, make_user, users):
    sd = matched.sd.isoformat()
    make_user("fay.ng", [Role.MAKER])
    client.post("/logout")
    from app.services import edit_lock

    edit_lock.touch(matched, users["maker"])  # Alex Tan has the SD open on another computer
    db.session.commit()
    login(client, "fay.ng")
    assert b"Alex Tan is editing this SD" in client.get(f"/runs/{sd}/results").data
    trade = SCENARIOS["trades"][3]
    url = f"/runs/{sd}/trades/{trade['side']}/{trade['trans_number']}/final"
    response = client.post(url, json={"status": "Reconciled", "reason": "x"}, headers=JSON)
    assert response.status_code == 409 and "Alex Tan is editing" in response.json["error"]
    lock = db.session.get(EditLock, matched.id)
    lock.expires_at = utcnow() - timedelta(minutes=1)
    db.session.commit()
    assert b"is editing this SD" not in client.get(f"/runs/{sd}/results").data
    assert client.post(url, json={"status": "Reconciled", "reason": "x"}, headers=JSON).status_code == 200


def test_the_next_sd_uses_the_final_outstanding_report(client, ready):
    sd2 = date.fromisoformat(SCENARIOS["second_day"]["sd"])
    client.post("/runs/new", data={"sd": sd2.isoformat()})
    for path in sorted(SECOND.glob("*.xlsx")):
        response = client.post(
            f"/runs/{sd2.isoformat()}/inputs",
            data={"file": (io.BytesIO(path.read_bytes()), path.name)},
            headers=JSON,
            content_type="multipart/form-data",
        )
        assert response.json["result"]["outcome"] in {"added", "replaced"}, response.json
    page = client.get(f"/runs/{sd2.isoformat()}/inputs").data
    assert b"Final of SD 20 Nov 2026" in page
    assert client.post(f"/runs/{sd2.isoformat()}/match", headers=JSON).json["status"] == "succeeded"
    run2 = results.get_run(sd2)
    match = results.current_match(run2)
    got = {t.trans_number: t.program_status for side in ("RED", "SUB") for t in results.trades(match, side)}
    expected = {str(t["trans_number"]): t["expected_status"] for t in SCENARIOS["second_day"]["trades"]}
    assert got == expected
    _story_finals(client, run2, SCENARIOS["second_day"]["trades"])
    _close_and_upload_final(client, run2)
    refs = review.checklist(run2).references
    assert all(r["previous_sd"] == ready.sd and not r["changed"] for r in refs)


def _next_step(client, run: Run, tab: str = "results") -> str:
    import re

    page = client.get(f"/runs/{run.sd.isoformat()}/{tab}").data.decode()
    found = re.search(r'id="next-step" href="([^"]+)">Next: ([^<]+?) &rarr;', page)
    return f"{found.group(2)} | {found.group(1)}" if found else ""


def test_the_next_step_is_shown_after_each_step(client, matched, users):
    sd = matched.sd.isoformat()
    status = client.get(f"/api/runs/{sd}/matching").json
    assert status["next_url"] == f"/runs/{sd}/results?open=1"
    assert _next_step(client, matched).startswith("Set the final status of 7 trades | ")

    _story_finals(client, matched, SCENARIOS["trades"])
    assert _next_step(client, matched) == f"Run close | /runs/{sd}/close"

    assert client.post(f"/runs/{sd}/close", headers=JSON).json["status"] == "succeeded"
    assert _next_step(client, matched, "close") == f"Save the final Outstanding Report | /runs/{sd}/outstanding"

    from app.services import closing

    final = _fill_yellow_cells(closing.output_file(matched, "outstanding_draft"), matched.sd)
    client.post(
        f"/runs/{sd}/outstanding",
        data={"file": (io.BytesIO(final), "final.xlsx")},
        content_type="multipart/form-data",
    )
    missing = len(outstanding.latest_final(matched).diffs)
    assert _next_step(client, matched, "outstanding").startswith(f"Write {missing} reason")
    reasons = {f"reason-{d.id}": "From the dealer" for d in outstanding.latest_final(matched).diffs}
    client.post(f"/runs/{sd}/outstanding/reasons", data=reasons)
    assert _next_step(client, matched, "outstanding") == f"Submit for review | /runs/{sd}/review"

    _submit(client, matched)
    page = client.get(f"/runs/{sd}/review").data
    assert b"Waiting for the checker" in page and b"7 of 7 done" in page
    client.post("/logout")
    login(client, "bella.lim")
    assert _next_step(client, matched, "review") == f"Review and approve | /runs/{sd}/review"
    client.post(f"/runs/{sd}/review/approve")
    page = client.get(f"/runs/{sd}/review").data.decode()
    assert 'id="next-step"' not in page and page.count('class="flow-step done"') == 7


def test_a_viewer_sees_the_steps_but_no_next_action(client, matched):
    client.post("/logout")
    login(client, "chris.wong")
    page = client.get(f"/runs/{matched.sd.isoformat()}/results").data
    assert b"flow-steps" in page and b'id="next-step"' not in page


def test_signing_out_frees_the_sd(client, matched, make_user):
    sd = matched.sd.isoformat()
    client.get(f"/runs/{sd}/results")
    assert db.session.get(EditLock, matched.id) is not None
    lock = db.session.get(EditLock, matched.id)
    assert lock.expires_at - utcnow() > timedelta(minutes=59)  # an hour without any action
    client.post("/logout")
    assert db.session.get(EditLock, matched.id) is None
