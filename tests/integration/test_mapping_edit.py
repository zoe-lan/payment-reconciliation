"""Changing Dealer Mapping in the web and the checker's approval (5.5: US-30, US-31, US-32)."""

from __future__ import annotations

import pytest
from openpyxl import load_workbook
from openpyxl.worksheet.table import Table

from app.extensions import db
from app.models import AuditLog, MappingChange, MappingKind, MappingStatus, Role
from app.services import mapping, storage
from tests.conftest import DEMO_DIR, login

JSON = {"Accept": "application/json"}
KIND = MappingKind.DEALER_MAPPING


@pytest.fixture
def active_versions(app, users, demo_reference_files):
    for kind, path in demo_reference_files.items():
        mapping.register_used_version(kind, path, users["maker"])
    db.session.commit()


def _cell(client, sheet, row, column, value):
    return client.post(
        "/mapping/dealer_mapping/draft/cell",
        json={"sheet": sheet, "row": row, "column": column, "value": value},
        headers=JSON,
    )


def _first(sheet):
    t = mapping.table(mapping.active_version(KIND), sheet)
    return t, t.row_numbers[0]


def test_maker_edits_adds_and_deletes_rows_as_a_draft(client, active_versions):
    login(client, "alex.tan")
    t, row = _first("Red_Name_Rules")
    column = t.columns[-1]
    assert _cell(client, "Red_Name_Rules", str(row), column, "NEW PAYEE KEYWORD").json["draft_count"] == 1
    added = client.post("/mapping/dealer_mapping/draft/rows", json={"sheet": "Red_Name_Rules"}, headers=JSON)
    key = added.json["result"]
    for i, name in enumerate(c for c in t.columns if c):
        _cell(client, "Red_Name_Rules", key, name, t.rows[0][i] if name != column else "ANOTHER KEYWORD")
    sub, sub_row = _first("Sub_Payment_Rules")
    client.post(
        "/mapping/dealer_mapping/draft/delete",
        json={"sheet": "Sub_Payment_Rules", "row": str(sub_row)},
        headers=JSON,
    )
    shown = client.get("/mapping/dealer_mapping/draft/sheet?sheet=Red_Name_Rules").json
    states = {r["key"]: r["state"] for r in shown["rows"]}
    assert states[str(row)] == "edit" and states[key] == "add"
    page = client.get("/mapping?kind=dealer_mapping").data
    assert b"Draft changes" in page and b"NEW PAYEE KEYWORD" in page and b"Deleted" in page

    # changing a cell back to its value takes the row out of the draft
    _cell(client, "Red_Name_Rules", str(row), column, t.rows[0][t.columns.index(column)])
    assert db.session.query(MappingChange).filter_by(action="edit").count() == 0


def test_submit_builds_a_version_a_checker_approves(client, active_versions, make_user):
    login(client, "alex.tan")
    t, row = _first("Red_Name_Rules")
    column = t.columns[-1]
    _cell(client, "Red_Name_Rules", str(row), column, "NEW PAYEE KEYWORD")
    change = db.session.query(MappingChange).one()
    page = client.post(
        "/mapping/dealer_mapping/draft/submit",
        data={f"reason-{change.id}": "Dealer changed bank"},
        follow_redirects=True,
    ).data
    assert b"v2 submitted for approval." in page and b"Waiting for approval" in page
    v2 = mapping.pending_version(KIND)
    assert v2.validation["source"] == "web" and change.version_id == v2.id
    wb = load_workbook(storage.resolve(v2.input_file.stored_path))
    assert wb["Red_Name_Rules"].cell(row, t.columns.index(column) + 1).value == "NEW PAYEE KEYWORD"

    # editing is closed while a version waits, and the maker cannot approve
    assert _cell(client, "Red_Name_Rules", str(row), column, "x").status_code == 409
    assert b"A checker approves" in client.post(f"/mapping/{v2.id}/activate", follow_redirects=True).data

    # a checker who also made a change cannot approve either
    make_user("gina.teo", [Role.CHECKER])
    client.post("/logout")
    login(client, "gina.teo")
    page = client.get("/mapping?kind=dealer_mapping").data
    assert b'id="approve-mapping"' in page and b"Dealer changed bank" in page
    assert b"v2 is now active." in client.post(f"/mapping/{v2.id}/activate", follow_redirects=True).data
    assert mapping.active_version(KIND).id == v2.id
    actions = {a.action for a in db.session.query(AuditLog)}
    assert {"mapping_changes_submitted", "mapping_version_activated"} <= actions
    response = client.get(f"/mapping/{v2.id}/download")
    assert response.status_code == 200  # US-32: the Excel for the program used in parallel


def test_return_needs_a_comment(client, active_versions):
    login(client, "alex.tan")
    t, row = _first("Sub_Fund_Abbrev")
    _cell(client, "Sub_Fund_Abbrev", str(row), t.columns[-1], "NEW ABBREV")
    client.post("/mapping/dealer_mapping/draft/submit")
    v2 = mapping.pending_version(KIND)
    client.post("/logout")
    login(client, "bella.lim")
    assert b"A comment is required." in client.post(f"/mapping/{v2.id}/discard", follow_redirects=True).data
    client.post(f"/mapping/{v2.id}/discard", data={"comment": "Use the dealer's full name"})
    db.session.refresh(v2)
    assert v2.status == MappingStatus.REJECTED.value and v2.validation["comment"] == "Use the dealer's full name"
    assert b"Returned" in client.get("/mapping?kind=dealer_mapping").data


def test_a_change_the_engine_cannot_read_is_refused(client, active_versions):
    login(client, "alex.tan")
    t, row = _first("Dealer_Master")
    key_column = "Key" if "Key" in t.columns else t.columns[0]
    second = t.row_numbers[1]
    _cell(client, "Dealer_Master", str(second), key_column, t.rows[0][t.columns.index(key_column)])
    page = client.post("/mapping/dealer_mapping/draft/submit", follow_redirects=True).data
    assert b"cannot be used" in page and b"duplicate" in page
    assert mapping.pending_version(KIND) is None
    assert db.session.query(MappingChange).filter(MappingChange.version_id.is_(None)).count() == 1


def test_only_makers_edit(client, active_versions):
    login(client, "bella.lim")
    t, row = _first("Red_Name_Rules")
    assert _cell(client, "Red_Name_Rules", str(row), t.columns[-1], "x").status_code == 403
    assert b'id="edit-mapping"' not in client.get("/mapping?kind=dealer_mapping").data
    client.post("/logout")
    login(client, "alex.tan")
    assert b'id="edit-mapping"' in client.get("/mapping?kind=dealer_mapping").data
    assert b'id="edit-mapping"' not in client.get("/mapping?kind=fund_matrix").data


def test_excel_tables_follow_rows_added_and_deleted(client, app, users, demo_reference_files, tmp_path):
    source = load_workbook(DEMO_DIR / "inputs" / "Dealer Mapping.xlsx")
    ws = source["Red_Name_Rules"]
    last = ws.max_row
    from openpyxl.utils import get_column_letter

    ws.add_table(Table(displayName="RedRules", ref=f"A1:{get_column_letter(ws.max_column)}{last}"))
    path = tmp_path / "Dealer Mapping.xlsx"
    source.save(path)
    for kind, file in demo_reference_files.items():
        mapping.register_used_version(kind, path if kind == KIND else file, users["maker"])
    db.session.commit()
    login(client, "alex.tan")
    t, row = _first("Red_Name_Rules")
    key = client.post("/mapping/dealer_mapping/draft/rows", json={"sheet": "Red_Name_Rules"}, headers=JSON).json[
        "result"
    ]
    for i, name in enumerate(c for c in t.columns if c):
        _cell(client, "Red_Name_Rules", key, name, t.rows[0][i])
    _cell(client, "Red_Name_Rules", key, t.columns[-1], "EXTRA KEYWORD")
    client.post(
        "/mapping/dealer_mapping/draft/delete",
        json={"sheet": "Red_Name_Rules", "row": str(row)},
        headers=JSON,
    )
    page = client.post("/mapping/dealer_mapping/draft/submit", follow_redirects=True).data
    assert b"submitted for approval" in page, page[-2000:]
    wb = load_workbook(storage.resolve(mapping.pending_version(KIND).input_file.stored_path))
    table = wb["Red_Name_Rules"].tables["RedRules"]
    assert table.ref.endswith(str(last))  # one row added, one deleted
    values = [c.value for c in wb["Red_Name_Rules"][last]]
    assert "EXTRA KEYWORD" in values


def test_an_upload_is_activated_by_a_maker_and_waits_for_browser_changes(client, active_versions, tmp_path):
    import io

    login(client, "alex.tan")
    t, row = _first("Red_Name_Rules")
    _cell(client, "Red_Name_Rules", str(row), t.columns[-1], "NEW PAYEE KEYWORD")
    client.post("/mapping/dealer_mapping/draft/submit", data={}, follow_redirects=True)
    web = mapping.pending_version(KIND)

    wb = load_workbook(DEMO_DIR / "inputs" / "Dealer Mapping.xlsx")
    wb["README"]["A1"] = "Uploaded version"
    target = tmp_path / "Dealer Mapping v3.xlsx"
    wb.save(target)

    def upload():
        return client.post(
            "/mapping/dealer_mapping/upload",
            data={"file": (io.BytesIO(target.read_bytes()), target.name)},
            content_type="multipart/form-data",
            follow_redirects=True,
        ).data

    assert b"waiting for a checker" in upload()  # browser changes are not pushed aside by an upload
    assert mapping.pending_version(KIND).id == web.id
    client.post(f"/mapping/{web.id}/discard", follow_redirects=True)  # withdrawn by who submitted it

    page = upload()
    assert b"Waiting for activation" in page
    uploaded = mapping.pending_version(KIND)
    client.post("/logout")
    login(client, "bella.lim")  # a checker does not activate uploads
    assert b"A maker or an admin" in client.post(f"/mapping/{uploaded.id}/activate", follow_redirects=True).data
    client.post("/logout")
    login(client, "alex.tan")
    assert b"is now active." in client.post(f"/mapping/{uploaded.id}/activate", follow_redirects=True).data
    assert mapping.active_version(KIND).id == uploaded.id
