"""5.1 read-only screens: importing a result, the pages and the JSON behind the grids."""

from __future__ import annotations

from io import BytesIO

import pytest
from openpyxl import load_workbook
from sqlalchemy import func, select

from app import ui_colours
from app.engine_adapter.result_workbook import read_result_workbook
from app.extensions import db
from app.models import (
    AuditLog,
    EngineRun,
    MappingKind,
    MappingStatus,
    MappingVersion,
    ResultRow,
    Run,
    RunStatus,
    TradeResult,
)
from app.services import mapping, results
from app.services.errors import ValidationFailed, WorkflowError
from tests.conftest import login


@pytest.fixture
def viewer(client, users):
    login(client, "chris.wong")
    return client


# ---------------------------------------------------------------- import


def test_import_saves_every_trade_as_in_the_workbook(imported, demo_result):
    parsed = read_result_workbook(demo_result)
    saved = {
        (t.side, t.trans_number): (t.program_status, t.remarks, t.pr_status, t.net, t.reason_code)
        for t in db.session.scalars(select(TradeResult).where(TradeResult.engine_run_id == imported.id))
    }
    expected = {
        (t.side, t.trans_number): (t.program_status, t.remarks, t.pr_status, t.net, t.reason_code)
        for t in parsed.trades
    }
    assert saved == expected
    run = imported.run
    assert run.status == RunStatus.PROCESSED.value and run.sd == parsed.sd
    assert imported.dealer_mapping_version_id is not None
    stored = results.sheet(imported, "bank_credits_sgd")
    assert stored is not None and len(stored[1]) == len(parsed.sheets["bank_credits_sgd"].rows)


def test_reimport_keeps_history(imported, demo_result, demo_reference_files):
    second = results.import_result(demo_result, reference_files=demo_reference_files)
    db.session.commit()
    assert db.session.get(EngineRun, imported.id).superseded is True
    assert results.current_match(second.run).id == second.id
    # the same reference files are recognised, not stored again as new versions
    assert second.dealer_mapping_version_id == imported.dealer_mapping_version_id
    assert db.session.scalar(select(func.count(MappingVersion.id))) == 3
    actions = db.session.scalars(select(AuditLog.action).where(AuditLog.run_id == second.run.id)).all()
    assert actions.count("result_imported") == 2


def test_import_refused_for_locked_run(imported, demo_result):
    run = imported.run
    run.status = RunStatus.LOCKED.value
    db.session.commit()
    with pytest.raises(WorkflowError):
        results.import_result(demo_result)


def test_import_checks_the_settlement_date(app, demo_result, demo_sd):
    with pytest.raises(ValidationFailed):
        results.import_result(demo_result, sd=demo_sd.replace(day=demo_sd.day - 1))
    assert db.session.scalar(select(func.count(Run.id))) == 0


def test_new_mapping_file_becomes_the_next_version(app, tmp_path, demo_reference_files):
    first = mapping.register_used_version(MappingKind.DEALER_MAPPING, demo_reference_files[MappingKind.DEALER_MAPPING])
    wb = load_workbook(demo_reference_files[MappingKind.DEALER_MAPPING])
    wb.worksheets[1].append(["NEW0000001", "New dealer"])
    changed = tmp_path / "Dealer Mapping.xlsx"
    wb.save(changed)
    second = mapping.register_used_version(MappingKind.DEALER_MAPPING, changed)
    db.session.commit()
    assert (first.version_no, second.version_no) == (1, 2)
    assert first.status == MappingStatus.SUPERSEDED.value and second.status == MappingStatus.ACTIVE.value
    assert mapping.summary_text(second) == "+1 / −0 rows in 1 sheet"


def test_cli_import_and_load_demo(app, demo_result, users):
    runner = app.test_cli_runner()
    out = runner.invoke(args=["import-result", str(demo_result), "--user", "alex.tan"])
    assert out.exit_code == 0, out.output
    run = db.session.scalars(select(Run)).one()
    assert run.maker.username == "alex.tan"
    out = runner.invoke(args=["load-demo", "--if-empty"])
    assert "nothing to do" in out.output
    out = runner.invoke(args=["import-result", str(demo_result), "--sd", "2026-01-02"])
    assert out.exit_code != 0 and "not" in out.output


# ---------------------------------------------------------------- pages


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/runs",
        "/runs?status=processed&sd_from=2026-11-01&sd_to=2026-11-30",
        "/runs/{sd}/results",
        "/runs/{sd}/results?side=SUB",
        "/runs/{sd}/sources",
        "/runs/{sd}/sources?sheet=cpf_listing",
        "/runs/{sd}/sources?sheet=bank_credits&currency=USD",
        "/runs/{sd}/late",
        "/mapping",
        "/mapping?kind=fund_matrix",
        "/mapping?kind=fund_holiday&sheet=Holiday_List",
    ],
)
def test_pages_render(viewer, imported, path):
    response = viewer.get(path.format(sd=imported.run.sd.isoformat()))
    assert response.status_code == 200, path


def test_home_shows_open_items_and_trend(viewer, imported):
    page = viewer.get("/").get_data(as_text=True)
    figures = results.figures_for([imported.run])[imported.run.id]
    assert f">{figures.not_finalised}<" in page
    assert "auto-match-chart" in page


def test_runs_list_figures(viewer, imported):
    page = viewer.get("/runs").get_data(as_text=True)
    figures = results.figures_for([imported.run])[imported.run.id]
    assert f"{figures.trades['RED']} / {figures.trades['SUB']}" in page
    assert "v1" in page


def test_unknown_run_is_404(viewer, imported):
    assert viewer.get("/runs/2020-01-01/results").status_code == 404
    assert viewer.get("/runs/2026-13-45/results").status_code == 404
    assert viewer.get("/api/runs/2020-01-01/trades").status_code == 404


def test_pages_and_api_need_sign_in(client, imported):
    sd = imported.run.sd.isoformat()
    assert client.get(f"/runs/{sd}/results").status_code == 302
    response = client.get(f"/api/runs/{sd}/trades")
    assert response.status_code == 401 and response.is_json


# ---------------------------------------------------------------- JSON


def test_trades_json_matches_the_database(viewer, imported):
    sd = imported.run.sd.isoformat()
    data = viewer.get(f"/api/runs/{sd}/trades?side=SUB").get_json()
    in_db = db.session.scalar(
        select(func.count(TradeResult.id)).where(TradeResult.engine_run_id == imported.id, TradeResult.side == "SUB")
    )
    assert len(data["rows"]) == in_db
    assert data["status_colours"]["Reconciled"]["fill"] == ui_colours.fill("D9D9D9")
    assert viewer.get(f"/api/runs/{sd}/trades?side=XYZ").status_code == 400


def test_trade_detail(viewer, imported):
    sd = imported.run.sd.isoformat()
    trade = db.session.scalars(
        select(TradeResult).where(
            TradeResult.engine_run_id == imported.id, TradeResult.program_status == "Name Mismatch"
        )
    ).first()
    detail = viewer.get(f"/api/runs/{sd}/trades/{trade.side}/{trade.trans_number}").get_json()
    assert detail["trans_number"] == trade.trans_number and detail["reason"]
    assert detail["group"]["row"]["Group ID"] == detail["group"]["key"]
    assert any(c["result"] == "fail" for c in detail["group"]["checks"])
    sub = db.session.scalars(
        select(TradeResult).where(
            TradeResult.engine_run_id == imported.id,
            TradeResult.side == "SUB",
            TradeResult.program_status == "Reconciled",
            TradeResult.remarks.is_not(None),
            TradeResult.match_group_id.is_not(None),
        )
    ).first()
    detail = viewer.get(f"/api/runs/{sd}/trades/SUB/{sub.trans_number}").get_json()
    bank_statement = [s for s in detail["sources"] if s["key"].startswith("bank_credits")]
    assert bank_statement and bank_statement[0]["rows"][0]["colour"] == ui_colours.fill("FFFF00")  # soft tint on screen
    assert viewer.get(f"/api/runs/{sd}/trades/SUB/999").status_code == 404


def test_sheet_json_and_download(viewer, imported):
    sd = imported.run.sd.isoformat()
    sheet = viewer.get(f"/api/runs/{sd}/sheets/bank_credits_sgd").get_json()
    stored = db.session.scalar(
        select(func.count(ResultRow.id)).where(
            ResultRow.engine_run_id == imported.id,
            ResultRow.sheet == "bank_credits_sgd",
            ResultRow.row_no > 0,
        )
    )
    assert len(sheet["rows"]) == stored and sheet["columns"][0] == "Recon Status"

    response = viewer.get(f"/runs/{sd}/sources/bank_credits_sgd.xlsx")
    assert response.status_code == 200
    ws = load_workbook(BytesIO(response.data)).active
    assert ws.max_row == stored + 1
    yellow = [r for r in ws.iter_rows(min_row=2) if r[0].value == "Reconciled"]
    assert yellow and yellow[0][0].fill.fgColor.rgb.endswith("FFFF00")  # Excel keeps the Excel colour
    assert viewer.get(f"/runs/{sd}/sources/redemption_groups.xlsx").status_code == 404


def test_result_file_download(viewer, imported):
    response = viewer.get(f"/runs/{imported.run.sd.isoformat()}/downloads/result")
    assert response.status_code == 200
    assert "Recon Result" in response.headers["Content-Disposition"]


def test_mapping_sheet_json_and_download(viewer, imported):
    version = mapping.active_version(MappingKind.DEALER_MAPPING)
    names = [t.name for t in mapping.tables(version)]
    data = viewer.get(f"/api/mapping/{version.id}/sheets/0").get_json()
    assert data["title"] == names[0] and data["columns"]
    assert viewer.get(f"/api/mapping/{version.id}/sheets/{len(names)}").status_code == 404
    response = viewer.get(f"/mapping/{version.id}/download")
    assert response.status_code == 200 and "Dealer Mapping v1.xlsx" in response.headers["Content-Disposition"]


# ---------------------------------------------------------------- Home chart (change #5)


def test_stage_breakdown(imported):
    breakdown = results.stage_breakdown(imported.run)
    stages = breakdown["stages"]
    assert breakdown["default"] == "match" and stages["close"] is None
    figures = results.figures_for([imported.run])[imported.run.id]
    assert [r["count"] for r in stages["inputs"]["rows"]] == [figures.trades["RED"], figures.trades["SUB"]]
    match = stages["match"]
    assert sum(r["count"] for r in match["rows"]) == figures.total
    assert match["centre"] == figures.not_finalised
    assert match["rows"][0]["label"] == "Reconciled"  # done first, then what needs attention
    assert all(r["colour"] for r in match["rows"])


def test_home_chart_links_to_filtered_results(viewer, imported):
    page = viewer.get("/").get_data(as_text=True)
    assert 'id="stage-chart"' in page and 'data-default="match"' in page
    sd = imported.run.sd.isoformat()
    assert f"/runs/{sd}/results?side=RED&amp;status=Name+Mismatch" in page or "status=Name+Mismatch" in page
    results_page = viewer.get(f"/runs/{sd}/results?side=RED&status=Name+Mismatch").get_data(as_text=True)
    assert 'data-status="Name Mismatch"' in results_page
    assert "status=Name+Mismatch" in results_page  # kept when switching side
