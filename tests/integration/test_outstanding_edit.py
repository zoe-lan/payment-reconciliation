"""The final Outstanding Report edited in the browser (5.6, US-33)."""

from __future__ import annotations

import pytest
from openpyxl import load_workbook

from app.engine_adapter import outstanding_file
from app.extensions import db
from app.models import AuditLog, OutstandingKind
from app.services import outstanding, review
from tests.conftest import login
from tests.integration.conftest import JSON
from tests.integration.test_review_flow import SCENARIOS, _story_finals


@pytest.fixture
def closed(client, matched):
    _story_finals(client, matched, SCENARIOS["trades"])
    assert client.post(f"/runs/{matched.sd.isoformat()}/close", headers=JSON).json["status"] == "succeeded"
    db.session.refresh(matched)
    return matched


def _data(client, run):
    response = client.get(f"/runs/{run.sd.isoformat()}/outstanding/edit/data")
    assert response.status_code == 200, response.json
    return response.json


def _save(client, run, data):
    payload = {
        "base_version_id": data["base_version_id"],
        "currencies": {
            currency: {
                key: [{"src": r["src"], "values": r["values"]} for r in rows] for key, rows in info["sections"].items()
            }
            for currency, info in data["currencies"].items()
        },
    }
    return client.post(f"/runs/{run.sd.isoformat()}/outstanding/edit", json=payload, headers=JSON)


def _fill(data, sd):
    for info in data["currencies"].values():
        for rows in info["sections"].values():
            for row in rows:
                for name in row["yellow"]:
                    if row["values"].get(name) in (None, ""):
                        row["values"][name] = {"Fund": "NWAE", "TD": sd.isoformat(), "SD": "2026-12-04"}.get(
                            name, "Advance for a later trade"
                        )


def test_the_editor_starts_from_the_draft_and_saves_a_final_report(client, closed):
    sd = closed.sd.isoformat()
    assert b"Edit draft" in client.get(f"/runs/{sd}/outstanding").data
    assert client.get(f"/runs/{sd}/outstanding/edit").status_code == 200
    data = _data(client, closed)
    assert data["base"] == "Draft" and data["base_version_id"] == 0
    yellow = sum(len(r["yellow"]) for i in data["currencies"].values() for s in i["sections"].values() for r in s)
    assert yellow > 0
    _fill(data, closed.sd)
    response = _save(client, closed, data)
    assert response.status_code == 200, response.json
    assert response.json["redirect"].endswith("/outstanding")

    version = outstanding.latest_final(closed)
    assert version.validation["source"] == "web"
    assert version.validation["to_fill"] == []
    assert version.sgd_difference == 0 and version.usd_difference == 0
    assert version.validation["name"].endswith(f"{closed.sd:%d%m%Y}.xlsx")
    assert version.diffs and all(d.change_type == "changed" for d in version.diffs)
    assert db.session.query(AuditLog).filter_by(action="outstanding_final_edited").count() == 1
    # the filled cells are no longer yellow, the other styles stay
    path, _ = outstanding.file_of(version)
    report = outstanding_file.read(path)
    assert report.to_fill == []
    wb = load_workbook(path)
    assert any(ws.title.strip().startswith("(SGD)") for ws in wb.worksheets)

    # the next edit starts from that final report and keeps the reasons already given
    for d in version.diffs:
        client.post(f"/runs/{sd}/outstanding/reasons", data={f"reason-{d.id}": "From the dealer's advice"})
    data = _data(client, closed)
    assert data["base_version_id"] == version.id
    assert b"Edit final" in client.get(f"/runs/{sd}/outstanding").data
    sgd = data["currencies"]["SGD"]["sections"]
    removed = sgd["cnr"].pop(0) if sgd["cnr"] else sgd["dnr"].pop(0)
    sgd["dnr"].append(
        {
            "src": None,
            "values": {
                "Post Date": sd,
                "Fund": "NWAE",
                "Amount": "1,000.00",
                "Description": "Advance Payment",
            },
        }
    )
    assert _save(client, closed, data).status_code == 200
    second = outstanding.latest_final(closed)
    changes = {d.change_type for d in second.diffs}
    assert {"added", "removed", "changed"} <= changes
    kept = [d for d in second.diffs if d.change_type == "changed"]
    assert kept and all(d.reason == "From the dealer's advice" for d in kept)
    assert second.sgd_difference != 0  # an extra 1,000.00 and a row less: not balanced
    assert removed["src"] not in {r["src"] for r in data["currencies"]["SGD"]["sections"]["dnr"]}
    assert len(outstanding.versions(closed, OutstandingKind.FINAL)) == 2


def test_saving_over_a_newer_final_report_is_refused(client, closed):
    data = _data(client, closed)
    _fill(data, closed.sd)
    assert _save(client, closed, data).status_code == 200
    response = _save(client, closed, data)  # still based on the draft
    assert response.status_code == 409
    assert "open it again" in response.json["error"]


def test_bad_rows_are_refused(client, closed):
    data = _data(client, closed)
    sgd = data["currencies"]["SGD"]["sections"]
    sgd["dnr"].append(dict(sgd["dnr"][0]))  # the same row twice
    assert _save(client, closed, data).status_code == 400
    data = _data(client, closed)
    data["currencies"]["SGD"]["sections"]["dnr"][0]["values"]["Amount"] = "abc"
    response = _save(client, closed, data)
    assert response.status_code == 400 and "not a number" in response.json["error"]
    data = _data(client, closed)
    data["currencies"]["EUR"] = data["currencies"]["SGD"]
    assert _save(client, closed, data).status_code == 400
    assert outstanding.latest_final(closed) is None


def test_only_a_maker_edits_and_only_after_the_close(client, matched):
    sd = matched.sd.isoformat()
    assert b"cannot be changed now" in client.get(f"/runs/{sd}/outstanding/edit", follow_redirects=True).data
    assert client.post(f"/runs/{sd}/outstanding/edit", json={}, headers=JSON).status_code == 400
    client.post("/logout")
    login(client, "chris.wong")
    assert client.get(f"/runs/{sd}/outstanding/edit/data").status_code == 403


def test_the_edited_report_satisfies_the_review_condition(client, closed):
    data = _data(client, closed)
    _fill(data, closed.sd)
    _save(client, closed, data)
    version = outstanding.latest_final(closed)
    for d in version.diffs:
        client.post(f"/runs/{closed.sd.isoformat()}/outstanding/reasons", data={f"reason-{d.id}": "Dealer advice"})
    conditions = {c.label: c.ok for c in review.conditions(closed)}
    assert all(conditions.values()), conditions
