"""Reports page (5.6, US-34–US-37) on the demo SDs: CNR and DNR trades, trend, dealers, controls and the CSV
exports."""

from __future__ import annotations

import csv
import io
from datetime import date, timedelta

from app.extensions import db
from app.services import outstanding, reports, results
from tests.conftest import login
from tests.integration.conftest import JSON
from tests.integration.test_outstanding_edit import _data, _fill, _save
from tests.integration.test_review_flow import SCENARIOS, SECOND, _story_finals, ready  # noqa: F401

RANGE = {"from": "2026-11-01", "to": "2026-11-30"}


def _csv(client, name: str, args=None) -> list[dict[str, str]]:
    response = client.get(f"/reports/{name}.csv", query_string=args or RANGE)
    assert response.status_code == 200
    assert response.mimetype == "text/csv"
    return list(csv.DictReader(io.StringIO(response.get_data(as_text=True).lstrip("﻿"))))


def test_the_period_comes_from_a_preset_or_the_dates():
    today = date(2026, 12, 11)
    default = reports.period(None, None, None, today)
    assert (default.start, default.end, default.preset) == (date(2026, 11, 22), today, "20")
    assert reports.period(None, None, "30", today).start == date(2026, 11, 12)
    assert reports.period(None, None, "90", today).start == date(2026, 9, 13)
    assert reports.period(None, None, "365", today).preset == "20"  # only the listed presets
    swapped = reports.period("2026-11-30", "2026-11-01", None, today)
    assert (swapped.start, swapped.end) == (date(2026, 11, 1), date(2026, 11, 30))
    assert reports.period("bad", "", None, today).preset == "20"


def test_presets_count_back_from_the_latest_sd(ready):  # noqa: F811
    assert reports.preset_end(date(2027, 3, 1)) == ready.sd  # a demo opened months later still shows its month
    assert reports.preset_end(ready.sd - timedelta(days=1)) == ready.sd - timedelta(days=1)  # no SD yet: today


def test_the_page_shows_every_report(client, ready):  # noqa: F811
    page = client.get("/reports", query_string=RANGE)
    assert page.status_code == 200
    text = page.get_data(as_text=True)
    for title in ("CNR and DNR trades", "Matching trend", "Dealer exceptions", "Controls"):
        assert title in text
    assert 'id="exceptions-chart"' in text and 'id="dealers-chart"' in text
    assert "aging" not in text.lower() and "365" not in text
    assert "Final report · SD 20 Nov 2026" in text
    nav = client.get("/").get_data(as_text=True)
    assert nav.index(">Reports<") < nav.index(">Mapping<")
    empty = client.get("/reports", query_string={"from": "2025-01-01", "to": "2025-01-31"}).get_data(as_text=True)
    assert "No Outstanding Report in this range" in empty and "No matching result in this range" in empty
    assert "chart.umd.js" not in empty


def test_cnr_and_dnr_trades_of_one_sd(client, ready):  # noqa: F811
    p = reports.period(RANGE["from"], RANGE["to"], None, date(2026, 12, 11))
    found = reports.delays(p)
    assert found.report.id == outstanding.latest_final(ready).id and found.source == "Final"
    got = {(d.kind, d.trans_number): (d.sd, d.days_late) for d in found.open}
    assert got == {("CNR", "3100016"): (date(2026, 11, 20), 0), ("DNR", "3100005"): (date(2026, 11, 20), 0)}
    assert all(d.dealer for d in found.open) and found.resolved == []
    assert (found.count("CNR"), found.count("DNR"), found.longest) == (1, 1, 0)
    rows = _csv(client, "cnr-dnr")
    assert [(r["Status"], r["Type"], r["Transaction Nb"]) for r in rows] == [
        ("Open", d.kind, d.trans_number) for d in found.open
    ]
    assert rows[0]["Report SD / Resolved SD"] == "2026-11-20"


def test_cnr_and_dnr_trades_across_two_sds(client, ready):  # noqa: F811
    """On the second SD the CNR of the first one leaves the report (its money came): it is resolved one
    business day late (Fri 20 Nov → Mon 23 Nov); the DNR is still open, one business day late."""
    sd2 = SCENARIOS["second_day"]["sd"]
    client.post("/runs/new", data={"sd": sd2})
    for path in sorted(SECOND.glob("*.xlsx")):
        client.post(
            f"/runs/{sd2}/inputs",
            data={"file": (io.BytesIO(path.read_bytes()), path.name)},
            headers=JSON,
            content_type="multipart/form-data",
        )
    assert client.post(f"/runs/{sd2}/match", headers=JSON).json["status"] == "succeeded"
    run2 = results.get_run(date.fromisoformat(sd2))
    _story_finals(client, run2, SCENARIOS["second_day"]["trades"])
    assert client.post(f"/runs/{sd2}/close", headers=JSON).json["status"] == "succeeded"
    data = _data(client, run2)
    _fill(data, run2.sd)
    cnr = data["currencies"]["SGD"]["sections"]["cnr"]
    data["currencies"]["SGD"]["sections"]["cnr"] = [
        r for r in cnr if "3100016" not in str(r["values"].get("Description"))
    ]
    assert _save(client, run2, data).status_code == 200

    p = reports.period(RANGE["from"], RANGE["to"], None, date(2026, 12, 11))
    found = reports.delays(p)
    assert found.report_run.id == run2.id
    opened = {(d.kind, d.trans_number): d.days_late for d in found.open}
    assert opened == {("DNR", "3100005"): 1, ("CNR", "3200006"): 0}
    [done] = found.resolved
    assert (done.kind, done.trans_number, done.resolved_on, done.days_late) == ("CNR", "3100016", run2.sd, 1)
    assert found.average_resolved == 1
    dealer = next(d for d in reports.dealers(p, found) if d.account == done.dealer)
    assert sorted(dealer.delayed) == sorted([1, 1, 0]) and dealer.average_late == 0.7
    rows = _csv(client, "cnr-dnr")
    assert [r["Status"] for r in rows].count("Resolved") == 1
    # a range that starts on the second SD still sees what the first SD's report held
    later = reports.delays(reports.period(sd2, sd2, None, date(2026, 12, 11)))
    assert [d.trans_number for d in later.resolved] == ["3100016"]


def test_trend_and_dealers_follow_the_matching_result(client, ready):  # noqa: F811
    p = reports.period(RANGE["from"], RANGE["to"], None, date(2026, 12, 11))
    [point] = reports.trend(p)
    assert point.run.id == ready.id
    assert point.trades == point.reconciled + point.exceptions and point.exceptions > 0
    assert point.sgd_difference == 0 and point.usd_difference == 0
    ranked = reports.dealers(p)
    assert sum(d.exceptions for d in ranked) == point.exceptions
    assert ranked == sorted(ranked, key=lambda d: (-d.total, -d.exceptions, d.account))
    assert sum(point.by_result.values()) == point.exceptions
    rows = _csv(client, "trend")
    assert rows[0]["SD"] == "2026-11-20" and rows[0]["Exceptions"] == str(point.exceptions)
    dealers = _csv(client, "dealers")
    assert len(dealers) == len(ranked) and dealers[0]["Dealer"] == ranked[0].account


def test_controls_count_the_manual_work(client, ready, users):  # noqa: F811
    sd = ready.sd.isoformat()
    client.post(f"/runs/{sd}/review/submit")
    client.post("/logout")
    login(client, "bella.lim")
    client.post(f"/runs/{sd}/review/return", data={"comment": "Check the dealer's advice"})
    client.post("/logout")
    login(client, "alex.tan")
    client.post(f"/runs/{sd}/review/submit")
    client.post("/logout")
    login(client, "bella.lim")
    client.post(f"/runs/{sd}/review/approve")
    db.session.refresh(ready)
    assert ready.locked_at is not None

    p = reports.period(RANGE["from"], RANGE["to"], None, date(2026, 12, 11))
    c = reports.controls(p)
    [row] = c.rows
    assert row.manual_changes > 0 and row.returns == 1
    assert row.hours_to_lock is not None and c.locked == 1 and c.median_hours is not None
    assert row.outstanding_changes == len(outstanding.latest_final(ready).diffs)
    assert reports.delays(p).source == "Official"
    rows = _csv(client, "controls")
    assert rows[0]["Returns"] == "1" and rows[0]["Locked"]
    page = client.get("/reports", query_string=RANGE).get_data(as_text=True)
    assert "1 of 1 SDs locked" in page and "Official report" in page


def test_unknown_export_and_signed_out(client, ready):  # noqa: F811
    assert client.get("/reports/other.csv").status_code == 404
    client.post("/logout")
    assert client.get("/reports").status_code in {302, 401}
