"""Close and downloads from the web (5.2: US-11, US-24, US-25)."""

from __future__ import annotations

import io

from app.engine_adapter import final_pnr, runner
from app.extensions import db
from app.models import AuditLog, EngineRun, RunStatus
from app.services import finals, results
from tests.conftest import login
from tests.integration.conftest import JSON, PNR, finalise_rest


def test_close_waits_for_every_trade_to_be_final(client, matched):
    page = client.get(f"/runs/{matched.sd.isoformat()}/close").data
    assert b"Cannot close yet:" in page and b"not final" in page
    response = client.post(f"/runs/{matched.sd.isoformat()}/close", headers=JSON)
    assert response.status_code == 400
    assert "not final" in response.json["error"]


def test_close_and_downloads(client, matched, users):
    assert finalise_rest(matched, users["maker"]) > 0
    response = client.post(f"/runs/{matched.sd.isoformat()}/close", headers=JSON)
    assert response.json["status"] == "succeeded", response.json
    db.session.refresh(matched)
    assert matched.status == RunStatus.CLOSED.value
    assert matched.sgd_difference is not None
    close = results.current_close(matched)
    keys = results.sheet_keys(close)
    assert {"closing_summary", "platform_a_settlement", "commission_main", "final_bank_statement_sgd"} <= keys
    page = client.get(f"/runs/{matched.sd.isoformat()}/close").data
    assert b"Balance check" in page
    for kind in ("result", "closing", "outstanding_draft", "pnr"):
        assert client.get(f"/runs/{matched.sd.isoformat()}/downloads/{kind}").status_code == 200
    for view in ("settlement", "commission", "bank_statement", "late", "changes"):
        assert client.get(f"/runs/{matched.sd.isoformat()}/close?view={view}").status_code == 200
    actions = [a.action for a in db.session.query(AuditLog)]
    assert "closing_requested" in actions and "closing_finished" in actions and "run_run_close" in actions


def test_final_pnr_carries_the_decisions(client, matched, users):
    finalise_rest(matched, users["maker"])
    client.post(f"/runs/{matched.sd.isoformat()}/close", headers=JSON)
    close = results.current_close(matched)
    from app.services import storage

    final = next(p for p in storage.outputs(matched.sd, close.id) if p.name.startswith("Payment and"))
    in_file = final_pnr.finals_in_file(final)
    match = results.current_match(matched)
    expected = finals.for_trades(matched, match)
    assert sum(len(rows) for rows in in_file.values()) == len(expected)
    assert all(f is not None for f in expected.values())


def test_a_second_close_replaces_the_first(client, matched, users):
    finalise_rest(matched, users["maker"])
    client.post(f"/runs/{matched.sd.isoformat()}/close", headers=JSON)
    client.post(f"/runs/{matched.sd.isoformat()}/close", headers=JSON)
    closes = db.session.query(EngineRun).filter_by(run_id=matched.id, kind="close").order_by(EngineRun.id).all()
    assert [c.superseded for c in closes] == [True, False]


def test_changed_pnr_needs_a_new_matching(client, matched, users, tmp_path):
    from openpyxl import load_workbook

    wb = load_workbook(PNR)
    wb.properties.title = "edited"
    edited = tmp_path / PNR.name
    wb.save(edited)
    client.post(
        f"/runs/{matched.sd.isoformat()}/inputs",
        data={"file": (io.BytesIO(edited.read_bytes()), edited.name)},
        headers=JSON,
        content_type="multipart/form-data",
    )
    page = client.get(f"/runs/{matched.sd.isoformat()}/close").data
    assert b"run matching again" in page


def test_a_failed_close_shows_the_reason(client, matched, users, monkeypatch):
    finalise_rest(matched, users["maker"])

    def stop(*args, **kwargs):
        raise runner.EngineRunError("Subscription matching did not run.")

    monkeypatch.setattr(runner, "run_close", stop)
    response = client.post(f"/runs/{matched.sd.isoformat()}/close", headers=JSON)
    assert response.json["status"] == "failed"
    assert b"Subscription matching did not run." in client.get(f"/runs/{matched.sd.isoformat()}/close").data
    db.session.refresh(matched)
    assert matched.status == RunStatus.PROCESSED.value


def test_viewer_sees_the_close_but_cannot_run_it(client, matched):
    client.post("/logout")
    login(client, "chris.wong")
    page = client.get(f"/runs/{matched.sd.isoformat()}/close").data
    assert b'id="run-close"' not in page
    assert client.post(f"/runs/{matched.sd.isoformat()}/close", headers=JSON).status_code == 403
