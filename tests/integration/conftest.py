"""Shared set-up for the integration tests: the demo SD uploaded and matched through the web."""

from __future__ import annotations

import io

import pytest

from app.extensions import db
from app.models import FinalDecision, Run
from app.services import finals, mapping, results
from tests.conftest import DEMO_DIR, login

INPUTS = DEMO_DIR / "inputs"
PNR = INPUTS / "Payment and Reconciliation" / "Payment and Reconciliation Record - SD 20 Nov 2026.xlsx"
FILES = [
    PNR,
    INPUTS / "Bank Statement" / "Bank Statement Report.xlsx",
    INPUTS / "Outstanding Reporting" / "Daily Outstanding Report_NWS_VD19112026.xlsx",
]
JSON = {"Accept": "application/json"}


@pytest.fixture
def matched(client, users, demo_reference_files, demo_sd):
    for kind, path in demo_reference_files.items():
        mapping.register_used_version(kind, path, users["maker"])
    db.session.commit()
    login(client, "alex.tan")
    client.post("/runs/new", data={"sd": demo_sd.isoformat()})
    for path in FILES:
        client.post(
            f"/runs/{demo_sd.isoformat()}/inputs",
            data={"file": (io.BytesIO(path.read_bytes()), path.name)},
            headers=JSON,
            content_type="multipart/form-data",
        )
    assert client.post(f"/runs/{demo_sd.isoformat()}/match", headers=JSON).json["status"] == "succeeded"
    return db.session.query(Run).filter_by(sd=demo_sd).one()


def finalise_rest(run: Run, user) -> int:
    match = results.current_match(run)
    open_trades = finals.not_final(run, match)
    for t in open_trades:
        db.session.add(
            FinalDecision(
                run_id=run.id,
                side=t.side,
                trans_number=t.trans_number,
                source="maker",
                decided_by_id=user.id,
                final_status="Reconciled" if t.side == "RED" else "Credit Not Received",
                reason="Test",
            )
        )
    db.session.commit()
    return len(open_trades)
