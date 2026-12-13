"""New run, uploads, pre-run checks and matching from the web (5.2: US-08, US-09, US-10, US-27)."""

from __future__ import annotations

import io
import re
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.engine_adapter import runner
from app.extensions import db
from app.models import AuditLog, EngineRun, FileType, InputFile, Run, RunInput, RunStatus
from app.services import inputs, mapping
from tests.conftest import DEMO_DIR, login

INPUTS = DEMO_DIR / "inputs"
PNR = INPUTS / "Payment and Reconciliation" / "Payment and Reconciliation Record - SD 20 Nov 2026.xlsx"
BANK_STATEMENT = INPUTS / "Bank Statement" / "Bank Statement Report.xlsx"
OUTSTANDING = INPUTS / "Outstanding Reporting" / "Daily Outstanding Report_NWS_VD19112026.xlsx"
JSON = {"Accept": "application/json"}


@pytest.fixture
def references(app, users, demo_reference_files):
    for kind, path in demo_reference_files.items():
        mapping.register_used_version(kind, path, users["maker"])
    db.session.commit()


def _upload(client, sd: date, path: Path, slot: str | None = None, name: str | None = None):
    data = {"file": (io.BytesIO(path.read_bytes()), name or path.name)}
    if slot:
        data["slot"] = slot
    return client.post(f"/runs/{sd.isoformat()}/inputs", data=data, headers=JSON, content_type="multipart/form-data")


@pytest.fixture
def new_run(client, users, references, demo_sd):
    login(client, "alex.tan")
    response = client.post("/runs/new", data={"sd": demo_sd.isoformat()})
    assert response.status_code == 302
    return demo_sd


@pytest.fixture
def ready_run(client, new_run):
    for path in (PNR, BANK_STATEMENT, OUTSTANDING):
        assert _upload(client, new_run, path).json["result"]["outcome"] == "added"
    return new_run


def _run_button(page: bytes) -> bytes:
    return re.search(rb'<button[^>]*id="run-matching"[^>]*>', page).group(0)


def _actions() -> list[str]:
    return [a.action for a in db.session.query(AuditLog).order_by(AuditLog.id)]


# ---------------------------------------------------------------- new run


def test_new_run_creates_a_draft(client, new_run):
    run = db.session.query(Run).filter_by(sd=new_run).one()
    assert run.status == RunStatus.DRAFT.value
    page = client.get(f"/runs/{new_run.isoformat()}")
    assert page.status_code == 302 and page.headers["Location"].endswith("/inputs")
    assert "run_created" in _actions()


def test_new_run_refuses_a_weekend(client, users, references):
    login(client, "alex.tan")
    response = client.post("/runs/new", data={"sd": "2026-11-21"})
    assert response.status_code == 400
    assert b"Saturday" in response.data


def test_new_run_for_an_existing_sd_opens_it(client, new_run):
    response = client.post("/runs/new", data={"sd": new_run.isoformat()}, follow_redirects=True)
    assert b"already exists" in response.data
    assert db.session.query(Run).count() == 1


def test_only_a_maker_starts_runs_and_uploads(client, users, references, demo_sd):
    login(client, "chris.wong")
    assert client.get("/runs/new").status_code == 403
    assert client.post("/runs/new", data={"sd": demo_sd.isoformat()}).status_code == 403
    db.session.add(Run(sd=demo_sd, status=RunStatus.DRAFT.value))
    db.session.commit()
    assert _upload(client, demo_sd, PNR).status_code == 403
    page = client.get(f"/runs/{demo_sd.isoformat()}/inputs")
    assert page.status_code == 200
    assert b'type="file"' not in page.data


# ---------------------------------------------------------------- uploads


def test_files_are_recognised_by_content(client, ready_run):
    page = client.get(f"/runs/{ready_run.isoformat()}/inputs").data
    assert b"Ready to run" in page
    assert b"SD 20 Nov 2026 \xc2\xb7 9 redemptions \xc2\xb7 9 subscriptions" in page
    assert b"VD 19 Nov 2026" in page
    run = db.session.query(Run).filter_by(sd=ready_run).one()
    slots = {ri.slot for ri in db.session.query(RunInput).filter_by(run_id=run.id)}
    assert slots == {"pnr", "bank_statement", "prev_outstanding"}
    stored = db.session.query(InputFile).filter_by(file_type="bank_statement").one()
    assert stored.business_date == date(2026, 11, 20)
    assert stored.parse_info["dates"] == ["2026-11-19", "2026-11-20"]
    assert _actions().count("input_uploaded") == 3


def test_a_file_with_a_misleading_name_is_still_recognised(client, new_run):
    response = _upload(client, new_run, BANK_STATEMENT, name="report.xlsx")
    assert response.json["result"]["message"] == "Bank Statement report added."


def test_wrong_files_are_refused(client, new_run, tmp_path):
    reference = _upload(client, new_run, INPUTS / "Dealer Mapping.xlsx").json["result"]
    assert reference["outcome"] == "rejected" and "Mapping page" in reference["message"]

    wrong_row = _upload(client, new_run, PNR, slot="bank_statement").json["result"]
    assert wrong_row["message"] == "This is a P&R record, not a Bank Statement report."

    text = tmp_path / "notes.txt"
    text.write_text("hello")
    assert "Only Excel" in _upload(client, new_run, text).json["result"]["message"]

    db.session.add(Run(sd=date(2026, 11, 23), status=RunStatus.DRAFT.value))
    db.session.commit()
    other_day = _upload(client, date(2026, 11, 23), PNR).json["result"]
    assert other_day["message"] == "This P&R record is for SD 20 Nov 2026; open that run to upload it."
    assert db.session.query(RunInput).count() == 0


def test_same_file_twice_and_replacing(client, ready_run, tmp_path):
    again = _upload(client, ready_run, BANK_STATEMENT).json["result"]
    assert again["outcome"] == "duplicate"

    changed = tmp_path / "Bank Statement Report.xlsx"
    from openpyxl import load_workbook

    wb = load_workbook(BANK_STATEMENT)
    wb.properties.title = "edited"
    wb.save(changed)
    replaced = _upload(client, ready_run, changed).json["result"]
    assert replaced["outcome"] == "replaced"
    run = db.session.query(Run).filter_by(sd=ready_run).one()
    assert len(inputs.attached(run, FileType.BANK_STATEMENT)) == 1


def test_remove_an_input(client, ready_run):
    run = db.session.query(Run).filter_by(sd=ready_run).one()
    pnr = inputs.attached(run, FileType.PNR)[0]
    response = client.post(f"/runs/{ready_run.isoformat()}/inputs/{pnr.id}/remove", headers=JSON)
    assert response.status_code == 200
    assert "P&amp;R record missing" in response.json["panel"]
    assert "input_removed" in _actions()


# ---------------------------------------------------------------- pre-run checks


def test_cannot_run_without_the_required_inputs(client, new_run):
    page = client.get(f"/runs/{new_run.isoformat()}/inputs").data
    assert b"Cannot run yet: P&amp;R record missing; Bank Statement report missing" in page
    response = client.post(f"/runs/{new_run.isoformat()}/match", headers=JSON)
    assert response.status_code == 400
    assert "P&R record missing" in response.json["error"]


def test_bank_statement_without_the_sd_blocks_the_run(client, users, references):
    login(client, "alex.tan")
    client.post("/runs/new", data={"sd": "2026-11-23"})
    db.session.add(
        InputFile(
            file_type="bank_statement",
            business_date=date(2026, 11, 20),
            original_name="c.xlsx",
            stored_path="inputs/xx/c.xlsx",
            sha256="c" * 64,
            size_bytes=1,
            parse_info={"dates": ["2026-11-19", "2026-11-20"], "summary": "x"},
        )
    )
    db.session.flush()
    run = db.session.query(Run).filter_by(sd=date(2026, 11, 23)).one()
    file = db.session.query(InputFile).filter_by(sha256="c" * 64).one()
    db.session.add(RunInput(run_id=run.id, input_file_id=file.id, slot="bank_statement"))
    db.session.commit()
    page = client.get("/runs/2026-11-23/inputs").data
    assert b"No data for 23 Nov 2026; the report ends on 20 Nov 2026" in page


def test_missing_outstanding_only_warns(client, new_run):
    for path in (PNR, BANK_STATEMENT):
        _upload(client, new_run, path)
    page = client.get(f"/runs/{new_run.isoformat()}/inputs").data
    assert b"Previous Outstanding Report missing: Subscription will not run." in page
    assert b"disabled" not in _run_button(page)


# ---------------------------------------------------------------- running


def test_run_matching(client, ready_run, users):
    response = client.post(f"/runs/{ready_run.isoformat()}/match", headers=JSON)
    assert response.status_code == 200
    assert response.json["status"] == "succeeded" and response.json["progress"] == 100

    run = db.session.query(Run).filter_by(sd=ready_run).one()
    assert run.status == RunStatus.PROCESSED.value
    assert run.maker_id == users["maker"].id
    engine_run = db.session.query(EngineRun).filter_by(run_id=run.id).one()
    assert engine_run.dealer_mapping_version_id is not None
    assert engine_run.started_at is not None and engine_run.finished_at is not None
    assert client.get(f"/api/runs/{ready_run.isoformat()}/trades?side=SUB").json["rows"]
    status = client.get(f"/api/runs/{ready_run.isoformat()}/matching").json
    assert status["finished"] and status["status"] == "succeeded"
    actions = _actions()
    assert actions.index("matching_requested") < actions.index("matching_finished")
    requested = db.session.query(AuditLog).filter_by(action="matching_requested").one()
    assert {f["kind"] for f in requested.after["files"]} == {"pnr", "bank_statement", "prev_outstanding"}


def test_a_rerun_keeps_the_earlier_result_as_history(client, ready_run):
    client.post(f"/runs/{ready_run.isoformat()}/match", headers=JSON)
    client.post(f"/runs/{ready_run.isoformat()}/match", headers=JSON)
    runs = db.session.query(EngineRun).order_by(EngineRun.id).all()
    assert [r.superseded for r in runs] == [True, False]


def test_a_failed_run_shows_the_reason(client, ready_run, monkeypatch):
    def stop(*args, **kwargs):
        raise runner.EngineRunError("The P&R record has trades of another SD.")

    monkeypatch.setattr(runner, "run_matching", stop)
    response = client.post(f"/runs/{ready_run.isoformat()}/match", headers=JSON)
    assert response.json["status"] == "failed"
    assert response.json["error"] == "The P&R record has trades of another SD."
    page = client.get(f"/runs/{ready_run.isoformat()}/inputs").data
    assert b"The P&amp;R record has trades of another SD." in page
    assert "matching_failed" in _actions()
    run = db.session.query(Run).filter_by(sd=ready_run).one()
    assert run.status == RunStatus.DRAFT.value


def test_a_locked_run_refuses_changes(client, ready_run):
    run = db.session.query(Run).filter_by(sd=ready_run).one()
    run.status = RunStatus.LOCKED.value
    db.session.commit()
    assert _upload(client, ready_run, BANK_STATEMENT).status_code == 400
    assert client.post(f"/runs/{ready_run.isoformat()}/match", headers=JSON).status_code == 400


def test_progress_needs_sign_in(client, app, demo_sd):
    db.session.add(Run(sd=demo_sd, status=RunStatus.DRAFT.value))
    db.session.commit()
    assert client.get(f"/api/runs/{demo_sd.isoformat()}/matching").status_code == 401


# ---------------------------------------------------------------- files shared by several days


def _shared_file(kind: FileType, name: str, day: date, run: Run) -> RunInput:
    file = InputFile(
        file_type=kind.value,
        business_date=day,
        original_name=name,
        stored_path=f"inputs/xx/{name}",
        sha256=name.ljust(64, "0")[:64],
        size_bytes=1,
    )
    db.session.add(file)
    db.session.flush()
    run_input = RunInput(run_id=run.id, input_file_id=file.id, slot=kind.value)
    db.session.add(run_input)
    db.session.flush()
    return run_input


def test_files_of_earlier_days_are_used_and_newer_ones_replace_them(app):
    day1, day2 = Run(sd=date(2026, 11, 20)), Run(sd=date(2026, 11, 23))
    old = Run(sd=date(2026, 9, 1))
    db.session.add_all([day1, day2, old])
    db.session.flush()
    _shared_file(FileType.TEE, "EXTRACT20261120030000.xls", date(2026, 11, 20), day1)
    _shared_file(FileType.TEE, "EXTRACT20260901030000.xls", date(2026, 9, 1), old)
    _shared_file(FileType.PLATFORM_B, "Breakdown VD 20261120.xls", date(2026, 11, 20), day1)
    corrected = _shared_file(FileType.PLATFORM_B, "Breakdown VD 20261120 v2.xls", date(2026, 11, 20), day2)
    db.session.commit()

    uses = inputs.files_for(day2)
    tee = uses[FileType.TEE]
    assert [u.file.original_name for u in tee] == ["EXTRACT20261120030000.xls"]
    assert tee[0].origin_sd == date(2026, 11, 20) and not tee[0].own
    platform_b = uses[FileType.PLATFORM_B]
    assert [u.run_input.id for u in platform_b] == [corrected.id] and platform_b[0].own
    assert inputs.files_for(day1)[FileType.TEE][0].own


def test_window_reaches_back_far_enough_for_the_engine():
    # the engine reads up to 25 working days of listings; the window must cover that around holidays
    assert timedelta(days=45) <= inputs.WINDOW_BEFORE
