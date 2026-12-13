"""The JSON bodies the browser posts are checked for type and size before any service code runs."""

from __future__ import annotations

import pytest

from app import schemas
from app.services.errors import ValidationFailed


def test_a_final_status_body_is_read():
    body = schemas.parse(schemas.FinalDecisionIn, {"status": "Reconciled", "bank_ref": "1A", "version": "3"})
    assert (body.status, body.bank_ref, body.reason, body.version) == ("Reconciled", "1A", None, 3)
    assert schemas.parse(schemas.RemoveFinalIn, None).reason is None


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"status": "Reconciled", "admin": True}, "admin: Extra inputs are not permitted"),
        ({"status": 5}, "status: Input should be a valid string"),
        ({"status": "Reconciled", "reason": "x" * 2001}, "reason: String should have at most 2000"),
        ({"status": "Reconciled", "version": "two"}, "version: Input should be a valid integer"),
        (["Reconciled"], "body: Input should be a valid dictionary"),
    ],
)
def test_a_wrong_final_status_body_is_refused_with_the_field_named(body, message):
    with pytest.raises(ValidationFailed, match="Invalid request: ") as err:
        schemas.parse(schemas.FinalDecisionIn, body)
    assert message in str(err.value)


def test_mapping_bodies():
    cell = schemas.parse(schemas.MappingCellIn, {"sheet": "Dealer_Master", "row": 12, "column": "Key", "value": 3})
    assert (cell.row, cell.value) == ("12", 3)
    assert schemas.parse(schemas.MappingRowIn, {"sheet": "S", "row": "new-4"}).row == "new-4"
    for bad in ({"sheet": ""}, {"sheet": "S" * 65}, {}):
        with pytest.raises(ValidationFailed, match="sheet"):
            schemas.parse(schemas.MappingSheetIn, bad)
    with pytest.raises(ValidationFailed, match="row"):
        schemas.parse(schemas.MappingRowIn, {"sheet": "S", "row": True})


def test_outstanding_bodies():
    rows = [{"src": 4, "values": {"Comments": "paid", "Amount": 2900.5}}, {"src": None, "values": None}]
    body = schemas.parse(schemas.OutstandingEditIn, {"base_version_id": 0, "currencies": {"SGD": {"cnr": rows}}})
    assert body.model_dump()["currencies"]["SGD"]["cnr"][0] == {"src": 4, "values": rows[0]["values"]}
    for bad, field in [
        ({"base_version_id": "0", "currencies": {}}, "base_version_id"),
        ({"base_version_id": 0, "currencies": {"SGD": {"advance": []}}}, "advance"),
        ({"base_version_id": 0, "currencies": {"SGD": {"cnr": [{"src": "4"}]}}}, "src"),
        ({"base_version_id": 0, "currencies": {"SGD": {"cnr": [{"values": {"Comments": [1]}}]}}}, "Comments"),
    ]:
        with pytest.raises(ValidationFailed, match=field):
            schemas.parse(schemas.OutstandingEditIn, bad)
