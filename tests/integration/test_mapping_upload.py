"""Uploading, activating and discarding reference workbook versions (US-07)."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from app.extensions import db
from app.models import AuditLog, MappingKind, MappingStatus, MappingVersion
from app.services import mapping
from tests.conftest import DEMO_DIR, login

INPUTS = DEMO_DIR / "inputs"


@pytest.fixture
def active_versions(app, users, demo_reference_files):
    for kind, path in demo_reference_files.items():
        mapping.register_used_version(kind, path, users["maker"])
    db.session.commit()


def _upload(client, kind: str, path: Path, name: str | None = None):
    return client.post(
        f"/mapping/{kind}/upload",
        data={"file": (io.BytesIO(path.read_bytes()), name or path.name)},
        content_type="multipart/form-data",
        follow_redirects=True,
    )


def _edited_mapping(tmp_path: Path, change) -> Path:
    wb = load_workbook(INPUTS / "Dealer Mapping.xlsx")
    change(wb)
    target = tmp_path / "Dealer Mapping v2.xlsx"
    wb.save(target)
    return target


def _versions(kind: MappingKind) -> list[MappingVersion]:
    return db.session.query(MappingVersion).filter_by(kind=kind.value).order_by(MappingVersion.version_no).all()


def test_upload_check_and_activate(client, active_versions, tmp_path):
    def add_rule(wb):
        ws = wb["Red_Name_Rules"]
        ws.append([ws.cell(2, c).value for c in range(1, ws.max_column + 1)][:-1] + ["NEW KEYWORD"])

    login(client, "alex.tan")
    page = _upload(client, "dealer_mapping", _edited_mapping(tmp_path, add_rule))
    assert b"Dealer Mapping v2 uploaded." in page.data
    assert b"Waiting for activation" in page.data  # an uploaded workbook is activated by a maker (US-07)
    v1, v2 = _versions(MappingKind.DEALER_MAPPING)
    assert (v1.status, v2.status) == (MappingStatus.ACTIVE.value, MappingStatus.PENDING.value)
    assert v2.diff_summary["sheets"]["Red_Name_Rules"]["added"] == 1
    assert mapping.active_version(MappingKind.DEALER_MAPPING).id == v1.id

    page = client.post(f"/mapping/{v2.id}/activate", follow_redirects=True)
    assert b"v2 is now active." in page.data
    db.session.refresh(v1)
    db.session.refresh(v2)
    assert (v1.status, v2.status) == (MappingStatus.SUPERSEDED.value, MappingStatus.ACTIVE.value)
    actions = [a.action for a in db.session.query(AuditLog)]
    assert "mapping_version_uploaded" in actions and "mapping_version_activated" in actions


def test_a_workbook_the_engine_cannot_use_is_refused(client, active_versions, tmp_path):
    login(client, "alex.tan")
    empty = tmp_path / "Dealer Mapping.xlsx"
    Workbook().save(empty)
    page = _upload(client, "dealer_mapping", empty)
    assert b"not accepted: Missing sheets" in page.data

    def duplicate(wb):
        ws = wb["Dealer_Master"]
        ws.append([ws.cell(2, c).value for c in range(1, ws.max_column + 1)])

    page = _upload(client, "dealer_mapping", _edited_mapping(tmp_path, duplicate))
    assert b"duplicate keys" in page.data

    wrong_matrix = tmp_path / "Fund Matrix.xlsx"
    Workbook().save(wrong_matrix)
    assert b"Missing sheet: Fund Matrix" in _upload(client, "fund_matrix", wrong_matrix).data
    assert len(_versions(MappingKind.DEALER_MAPPING)) == 1


def test_same_file_again(client, active_versions):
    login(client, "alex.tan")
    page = _upload(client, "fund_holiday", INPUTS / "Fund Holiday 2026.xlsx")
    assert b"This file is already version 1." in page.data


def test_discard_and_newer_upload_replaces_pending(client, active_versions, tmp_path):
    login(client, "alex.tan")

    def note(text):
        def change(wb):
            wb["README"]["A1"] = text

        return change

    _upload(client, "dealer_mapping", _edited_mapping(tmp_path, note("first")))
    second = tmp_path / "second.xlsx"
    _edited_mapping(tmp_path, note("second")).rename(second)
    _upload(client, "dealer_mapping", second)
    statuses = [v.status for v in _versions(MappingKind.DEALER_MAPPING)]
    assert statuses == ["active", "rejected", "pending"]
    pending = mapping.pending_version(MappingKind.DEALER_MAPPING)
    page = client.post(f"/mapping/{pending.id}/discard", follow_redirects=True)
    assert b"discarded" in page.data
    assert mapping.pending_version(MappingKind.DEALER_MAPPING) is None


def test_only_maker_or_admin_changes_mapping(client, active_versions):
    login(client, "chris.wong")
    assert _upload(client, "fund_holiday", INPUTS / "Fund Holiday 2026.xlsx").status_code == 403
    page = client.get("/mapping")
    assert b"Upload new version" not in page.data
    client.post("/logout")
    login(client, "admin")
    assert b"Upload new version" in client.get("/mapping").data
