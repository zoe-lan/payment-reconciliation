"""Workspace of one SD: inputs and matching (US-08–US-10, US-27), results and final statuses (US-03, US-04,
US-13, US-15, US-16), sources (US-06), late payments (US-14), close and downloads (US-11, US-24, US-25)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from io import BytesIO
from typing import cast

from flask import (
    Blueprint,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import current_user, login_required
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from app import schemas, ui_colours
from app.extensions import db
from app.models import (
    EngineRun,
    EngineRunKind,
    FileType,
    OutstandingKind,
    OutstandingVersion,
    Role,
    Run,
)
from app.services import (
    audit,
    closing,
    decisions,
    edit_lock,
    final_export,
    finals,
    inputs,
    matching,
    outstanding,
    outstanding_edit,
    prerun,
    progress,
    results,
    review,
    run_workflow,
    storage,
)
from app.services.errors import ConflictError, PermissionDenied, ServiceError
from app.services.permissions import roles_required
from app.services.run_workflow import Action

bp = Blueprint("workspace", __name__, url_prefix="/runs")

SOURCE_KEYS = {
    "bank_credits": ("bank_credits_sgd", "bank_credits_usd"),
    "cpf_listing": ("cpf_listing",),
    "platform_a_breakdown": ("platform_a_breakdown",),
    "platform_b_breakdown": ("platform_b_breakdown",),
}
CURRENCIES = {"SGD": "bank_credits_sgd", "USD": "bank_credits_usd"}
# Bank Statement credit colours (Excel colours; shown on screen as their soft tints)
CREDIT_LEGEND = [
    (ui_colours.fill(excel), label)
    for excel, label in [
        ("FFFF00", "Fully used today"),
        ("92D050", "Pending Review"),
        ("FFC000", "Partly used; balance is advance"),
        (None, "Unmatched or advance only"),
        ("D9D9D9", "Collection account"),
    ]
]


def _load(sd: date) -> tuple[Run, EngineRun | None]:
    run = results.get_run(sd)
    if run is None:
        abort(404)
    return run, results.current_match(run)


def _header(run: Run, engine_run: EngineRun | None) -> dict:
    figures = results.figures_for([run])[run.id]
    editor = edit_lock.touch_on_view(run, current_user)
    return {
        "run": run,
        "engine_run": engine_run,
        "figures": figures,
        "editor": editor,
        "progress": progress.progress(run, current_user),
        "tab_endpoints": TAB_ENDPOINTS,
    }


TAB_ENDPOINTS = {
    "inputs": "workspace.inputs_page",
    "results": "workspace.results_page",
    "late": "workspace.late",
    "close": "workspace.close_page",
    "outstanding": "workspace.outstanding_page",
    "review": "workspace.review_page",
}


def next_url(run: Run) -> str | None:
    """Where the signed-in user goes next for this SD (used after matching finishes)."""
    found = progress.progress(run, current_user)
    if not found.action_tab:
        return None
    return url_for(TAB_ENDPOINTS[found.action_tab], sd=run.sd, **(found.action_query or {}))


@bp.route("/<sd:sd>")
@login_required
def workspace(sd: date):
    run, engine_run = _load(sd)
    page = "workspace.results_page" if engine_run else "workspace.inputs_page"
    return redirect(url_for(page, sd=sd))


# ---------------------------------------------------------------- inputs and matching (5.2)


def _can_change(run: Run) -> bool:
    if not current_user.has_role(Role.MAKER):
        return False
    try:
        run_workflow.check(run, Action.RUN_MATCHING, current_user)
    except ServiceError:
        return False
    return matching.active(run) is None


def _panel(run: Run) -> dict:
    checks = prerun.run_checks(run)
    can_change = _can_change(run)
    return {
        "run": run,
        "checks": checks,
        "can_change": can_change,
        "can_run": can_change and checks.ready,
        "latest": matching.latest(run),
        "labels": prerun.STATUS_LABELS,
    }


def _panel_html(run: Run) -> str:
    return render_template("workspace/_inputs_panel.html", **_panel(run))


def _error_status(err: ServiceError) -> int:
    if isinstance(err, PermissionDenied):
        return 403
    if isinstance(err, ConflictError):
        return 409
    return 400


def _wants_json() -> bool:
    return request.accept_mimetypes.best == "application/json" or request.is_json


@bp.route("/<sd:sd>/inputs")
@login_required
def inputs_page(sd: date):
    run, engine_run = _load(sd)
    return render_template("workspace/inputs.html", tab="inputs", **{**_panel(run), **_header(run, engine_run)})


@bp.route("/<sd:sd>/inputs", methods=["POST"])
@roles_required(Role.MAKER)
def upload_input(sd: date):
    run, _ = _load(sd)
    file = request.files.get("file")
    if file is None or not file.filename:
        return jsonify(error="No file was sent."), 400
    slot = request.form.get("slot", "")
    expected = FileType(slot) if slot in {k.value for k in inputs.ROWS} else None
    try:
        result = inputs.upload(run, file, current_user, expected)
        db.session.commit()
    except ServiceError as err:
        db.session.rollback()
        return jsonify(error=str(err)), _error_status(err)
    return jsonify(
        result={"name": result.name, "outcome": result.outcome, "message": result.message},
        panel=_panel_html(run),
    )


@bp.route("/<sd:sd>/inputs/<int:run_input_id>/remove", methods=["POST"])
@roles_required(Role.MAKER)
def remove_input(sd: date, run_input_id: int):
    run, _ = _load(sd)
    try:
        name = inputs.remove(run, run_input_id, current_user)
        db.session.commit()
        message, ok = f"{name} removed.", True
    except ServiceError as err:
        db.session.rollback()
        message, ok = str(err), False
    if _wants_json():
        return jsonify(message=message, ok=ok, panel=_panel_html(run)), 200 if ok else 400
    flash(message, "success" if ok else "danger")
    return redirect(url_for("workspace.inputs_page", sd=sd))


@bp.route("/<sd:sd>/match", methods=["POST"])
@roles_required(Role.MAKER)
def start_matching(sd: date):
    run, _ = _load(sd)
    try:
        engine_run = matching.start(run, current_user)
    except ServiceError as err:
        db.session.rollback()
        if _wants_json():
            return jsonify(error=str(err)), _error_status(err)
        flash(str(err), "danger")
        return redirect(url_for("workspace.inputs_page", sd=sd))
    if _wants_json():
        return jsonify(matching.status_json(engine_run))
    return redirect(url_for("workspace.inputs_page", sd=sd))


@bp.route("/<sd:sd>/results")
@login_required
def results_page(sd: date):
    run, engine_run = _load(sd)
    side = request.args.get("side", "RED")
    if side not in results.SIDE_LABELS:
        side = "RED"
    open_counts = results.not_finalised_by_status(run, engine_run) if engine_run else {}
    return render_template(
        "workspace/results.html",
        tab="results",
        side=side,
        sides=results.SIDE_LABELS,
        open_counts=open_counts,
        can_decide=_can_decide(run),
        has_pnr=bool(engine_run and finals.pnr_used(run, engine_run)),
        has_result_file=bool(engine_run and storage.outputs(run.sd, engine_run.id)),
        status_filter=request.args.get("status", "")[:60],
        **_header(run, engine_run),
    )


def _can_decide(run: Run) -> bool:
    """The signed-in user may take decisions on this run now (maker, run open, no engine running)."""
    if not current_user.has_role(Role.MAKER):
        return False
    try:
        run_workflow.ensure_editable(run)
        run_workflow.check(run, Action.FINALISE, current_user)
    except ServiceError:
        return False
    return matching.active(run) is None and edit_lock.held_by_other(run, current_user) is None


def _decision_reply(run: Run, engine_run: EngineRun | None, side: str, trans_number: str):
    if engine_run is None:
        abort(404)
    open_counts = results.not_finalised_by_status(run, engine_run)
    return jsonify(
        trade=results.trade_detail(engine_run, side, trans_number, run),
        open_total=sum(open_counts.values()),
        run_status=run.status,
    )


@bp.route("/<sd:sd>/trades/<side>/<trans_number>/final", methods=["POST"])
@roles_required(Role.MAKER)
def save_final(sd: date, side: str, trans_number: str):
    run, engine_run = _load(sd)
    try:
        body = schemas.parse(schemas.FinalDecisionIn, request.get_json(silent=True))
        decisions.save_final(
            run,
            side,
            trans_number,
            status=body.status,
            bank_ref=body.bank_ref,
            reason=body.reason,
            user=current_user,
            version=body.version,
        )
        db.session.commit()
    except ServiceError as err:
        db.session.rollback()
        return jsonify(error=str(err)), _error_status(err)
    return _decision_reply(run, engine_run, side, trans_number)


@bp.route("/<sd:sd>/trades/<side>/<trans_number>/final/remove", methods=["POST"])
@roles_required(Role.MAKER)
def remove_final(sd: date, side: str, trans_number: str):
    run, engine_run = _load(sd)
    try:
        body = schemas.parse(schemas.RemoveFinalIn, request.get_json(silent=True))
        decisions.remove_final(run, side, trans_number, reason=body.reason, user=current_user)
        db.session.commit()
    except ServiceError as err:
        db.session.rollback()
        return jsonify(error=str(err)), _error_status(err)
    return _decision_reply(run, engine_run, side, trans_number)


@bp.route("/<sd:sd>/downloads/pnr-with-finals")
@login_required
def download_pnr_with_finals(sd: date):
    """The P&R record with every final status known now written in (US-16)."""
    run, engine_run = _load(sd)
    if engine_run is None:
        abort(404)
    path = final_export.pnr_with_finals(run, engine_run)
    if path is None:
        abort(404)
    return send_file(path, as_attachment=True, download_name=path.name)


@bp.route("/<sd:sd>/sources")
@login_required
def sources(sd: date):
    run, engine_run = _load(sd)
    tab = request.args.get("sheet", "bank_credits")
    if tab not in SOURCE_KEYS:
        tab = "bank_credits"
    currency = request.args.get("currency", "SGD")
    if currency not in CURRENCIES:
        currency = "SGD"
    key = CURRENCIES[currency] if tab == "bank_credits" else SOURCE_KEYS[tab][0]
    available = results.sheet_keys(engine_run) if engine_run else set()
    return render_template(
        "workspace/sources.html",
        tab="sources",
        source_tabs=results.SOURCE_TABS,
        sheet=tab,
        currency=currency,
        currencies=list(CURRENCIES),
        sheet_key=key if key in available else None,
        legend=CREDIT_LEGEND if tab == "bank_credits" else None,
        **_header(run, engine_run),
    )


@bp.route("/<sd:sd>/sources/<key>.xlsx")
@login_required
def download_sheet(sd: date, key: str):
    run, engine_run = _load(sd)
    found = results.sheet(engine_run, key) if engine_run else None
    if found is None or key not in results.SHEET_TITLES:
        abort(404)
    meta, rows = found
    wb = Workbook()  # the download keeps the Excel colours, as in the engine's own files
    ws = cast(Worksheet, wb.active)  # a new workbook always has one worksheet
    ws.title = meta.get("title", key)[:31]
    ws.append(meta.get("columns", []))
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F3864")
    money = {i + 1 for i, c in enumerate(meta.get("columns", [])) if c in meta.get("money_columns", [])}
    for row in rows:
        ws.append(row.data.get("values", []))
        if row.colour:
            fill = PatternFill("solid", fgColor=row.colour)
            targets = ws[ws.max_row] if row.data.get("fill_row") else [ws.cell(ws.max_row, 1)]
            for cell in targets:
                cell.fill = fill
        for col in money:
            ws.cell(ws.max_row, col).number_format = "#,##0.00"
    for i in range(1, len(meta.get("columns", [])) + 1):
        ws.column_dimensions[get_column_letter(i)].width = 16
    ws.freeze_panes = "A2"
    buffer = BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    name = f"{meta.get('title', key)} - SD {run.sd:%d %b %Y}.xlsx"
    return send_file(
        buffer,
        as_attachment=True,
        download_name=name,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@bp.route("/<sd:sd>/late")
@login_required
def late(sd: date):
    run, engine_run = _load(sd)
    found = results.sheet(engine_run, "late_payments") if engine_run else None
    sections = []
    if found:
        meta, rows = found
        for i, section in enumerate(meta.get("sections", [])):
            sections.append(
                {
                    "title": section.get("title"),
                    "columns": section.get("columns", []),
                    "money_columns": set(section.get("money_columns", [])),
                    "rows": [r for r in rows if r.data.get("section") == i],
                }
            )
    items = {item.key: item for item in decisions.late_items(run, engine_run)} if engine_run else {}
    for section in sections:
        section["items"] = {}
        for row in section["rows"]:
            values = dict(zip(section["columns"], row.data.get("values", []), strict=False))
            trs = ",".join(t.strip() for t in str(values.get("TR") or "").split(",") if t.strip())
            ref = " ".join(str(values.get("Bank Reference") or "").split())
            item = items.get(f"late:{trs}:{ref}") or items.get(f"dnr:{trs}")
            if item is not None:
                section["items"][row.id] = item
    return render_template(
        "workspace/late.html",
        tab="late",
        sections=sections,
        can_decide=_can_decide(run),
        open_late=sum(1 for i in items.values() if i.open),
        **_header(run, engine_run),
    )


@bp.route("/<sd:sd>/late/decision", methods=["POST"])
@roles_required(Role.MAKER)
def decide_late(sd: date):
    run, _ = _load(sd)
    key = request.form.get("key", "")
    try:
        if request.form.get("action") == "remove":
            decisions.remove_late(run, key, user=current_user)
            message = "Decision removed."
        else:
            decisions.save_late(
                run,
                key,
                decision=request.form.get("decision", ""),
                bank_ref=request.form.get("bank_ref"),
                reason=request.form.get("reason"),
                user=current_user,
            )
            message = "Decision saved."
        db.session.commit()
        flash(message, "success")
    except ServiceError as err:
        db.session.rollback()
        flash(str(err), "danger")
    return redirect(url_for("workspace.late", sd=sd))


@bp.route("/<sd:sd>/downloads/result")
@login_required
def download_result(sd: date):
    return download_output(sd, "result")


@bp.route("/<sd:sd>/downloads/<kind>")
@login_required
def download_output(sd: date, kind: str):
    run, _ = _load(sd)
    if kind not in closing.DOWNLOADS:
        abort(404)
    path = closing.output_file(run, kind)
    if path is None:
        abort(404)
    return send_file(path, as_attachment=True, download_name=path.name)


# ---------------------------------------------------------------- close and downloads (5.2)

CLOSE_VIEWS = {
    "summary": "Summary",
    "settlement": "Platform A Settlement",
    "commission": "Commission",
    "bank_statement": "Bank Credits (Final)",
    "late": "Late payments",
    "changes": "Outstanding changes",
}
COMMISSION_PAGES = {
    "commission_main": "Comms-Fees",
    "commission_broker_a": "Broker A",
    "commission_platform_b": "Platform B",
    "commission_broker_c": "Broker C",
    "commission_broker_d": "Broker D",
}
FINAL_BANK_STATEMENT = {"SGD": "final_bank_statement_sgd", "USD": "final_bank_statement_usd"}


def _sections(engine_run: EngineRun | None, key: str) -> list[dict]:
    found = results.sheet(engine_run, key) if engine_run else None
    if not found:
        return []
    meta, rows = found
    return [
        {
            "title": section.get("title"),
            "columns": section.get("columns", []),
            "money_columns": set(section.get("money_columns", [])),
            "rows": [r for r in rows if r.data.get("section") == i],
        }
        for i, section in enumerate(meta.get("sections", []))
    ]


def _can_close(run: Run) -> bool:
    if not current_user.has_role(Role.MAKER):
        return False
    try:
        run_workflow.check(run, Action.RUN_CLOSE, current_user)
    except ServiceError:
        return False
    return matching.active(run) is None


@bp.route("/<sd:sd>/close")
@login_required
def close_page(sd: date):
    run, engine_run = _load(sd)
    view = request.args.get("view", "summary")
    if view not in CLOSE_VIEWS:
        view = "summary"
    close = results.current_close(run)
    found = closing.checks(run) if engine_run else None
    latest = matching.latest(run, EngineRunKind.CLOSE)
    sheet_key, sub_tabs, sub = None, {}, None
    if view == "commission":
        sub_tabs = COMMISSION_PAGES
        sub = request.args.get("page", "commission_main")
        sub = sub if sub in sub_tabs else "commission_main"
        sheet_key = sub
    elif view == "bank_statement":
        sub_tabs = {c: c for c in FINAL_BANK_STATEMENT}
        sub = request.args.get("currency", "SGD")
        sub = sub if sub in FINAL_BANK_STATEMENT else "SGD"
        sheet_key = FINAL_BANK_STATEMENT[sub]
    elif view == "changes":
        sheet_key = "outstanding_changes"
    if close is None or (sheet_key and sheet_key not in results.sheet_keys(close)):
        sheet_key = None
    sections = _sections(close, "platform_a_settlement" if view == "settlement" else "closing_late") if close else []
    can_close = _can_close(run) and engine_run is not None
    return render_template(
        "workspace/close.html",
        tab="close",
        view=view,
        views=CLOSE_VIEWS,
        close=close,
        latest=latest,
        running=latest is not None and latest.status in matching.ACTIVE,
        checks=found,
        can_close=can_close,
        can_run=can_close and found is not None and found.ready,
        facts=closing.summary(run),
        downloads={k: label for k, label in closing.DOWNLOADS.items() if closing.output_file(run, k)},
        sheet_key=sheet_key,
        sub_tabs=sub_tabs,
        sub=sub,
        sections=sections if view in {"settlement", "late"} else [],
        **_header(run, engine_run),
    )


@bp.route("/<sd:sd>/close", methods=["POST"])
@roles_required(Role.MAKER)
def start_close(sd: date):
    run, _ = _load(sd)
    try:
        engine_run = closing.start(run, current_user)
    except ServiceError as err:
        db.session.rollback()
        if _wants_json():
            return jsonify(error=str(err)), _error_status(err)
        flash(str(err), "danger")
        return redirect(url_for("workspace.close_page", sd=sd))
    if _wants_json():
        return jsonify(matching.status_json(engine_run))
    return redirect(url_for("workspace.close_page", sd=sd))


# ---------------------------------------------------------------- final Outstanding Report (5.3, US-26)


@bp.route("/<sd:sd>/outstanding")
@login_required
def outstanding_page(sd: date):
    run, engine_run = _load(sd)
    close = results.current_close(run)
    finals_list = outstanding.versions(run, OutstandingKind.FINAL)
    latest = finals_list[0] if finals_list else None
    return render_template(
        "workspace/outstanding.html",
        tab="outstanding",
        close=close,
        draft_available=closing.output_file(run, "outstanding_draft") is not None,
        latest=latest,
        current=outstanding.is_current(latest, run),
        earlier=finals_list[1:],
        missing=outstanding.missing_reasons(latest) if latest else 0,
        can_upload=outstanding.can_upload(run, current_user),
        can_edit=_can_decide(run) and outstanding.is_current(latest, run),
        labels=outstanding.CHANGE_LABELS,
        **_header(run, engine_run),
    )


@bp.route("/<sd:sd>/outstanding", methods=["POST"])
@roles_required(Role.MAKER)
def upload_outstanding(sd: date):
    run, _ = _load(sd)
    file = request.files.get("file")
    if file is None or not file.filename:
        flash("Choose the final Outstanding Report to upload.", "danger")
        return redirect(url_for("workspace.outstanding_page", sd=sd))
    try:
        version = outstanding.upload_final(run, file, current_user)
        db.session.commit()
        n = len(version.diffs)
        flash(f"Final report uploaded: {n} difference{'s' if n != 1 else ''} from the draft.", "success")
    except ServiceError as err:
        db.session.rollback()
        flash(str(err), "danger")
    return redirect(url_for("workspace.outstanding_page", sd=sd))


@bp.route("/<sd:sd>/outstanding/edit")
@roles_required(Role.MAKER)
def edit_outstanding(sd: date):
    run, engine_run = _load(sd)
    if not outstanding.can_upload(run, current_user):
        flash("The final report cannot be changed now.", "danger")
        return redirect(url_for("workspace.outstanding_page", sd=sd))
    return render_template("workspace/outstanding_edit.html", tab="outstanding", **_header(run, engine_run))


@bp.route("/<sd:sd>/outstanding/edit/data")
@roles_required(Role.MAKER)
def outstanding_editor_data(sd: date):
    run, _ = _load(sd)
    try:
        return jsonify(outstanding_edit.editor_data(run))
    except ServiceError as err:
        return jsonify(error=str(err)), _error_status(err)


@bp.route("/<sd:sd>/outstanding/edit", methods=["POST"])
@roles_required(Role.MAKER)
def save_outstanding_edit(sd: date):
    run, _ = _load(sd)
    try:
        body = schemas.parse(schemas.OutstandingEditIn, request.get_json(silent=True))
        version = outstanding_edit.save(run, body.model_dump(), current_user)
        db.session.commit()
    except ServiceError as err:
        db.session.rollback()
        return jsonify(error=str(err)), _error_status(err)
    n = len(version.diffs)
    flash(f"Final report saved: {n} difference{'s' if n != 1 else ''} from the draft.", "success")
    return jsonify(redirect=url_for("workspace.outstanding_page", sd=sd))


@bp.route("/<sd:sd>/outstanding/reasons", methods=["POST"])
@roles_required(Role.MAKER)
def save_outstanding_reasons(sd: date):
    run, _ = _load(sd)
    reasons = {
        int(key.split("-", 1)[1]): value
        for key, value in request.form.items()
        if key.startswith("reason-") and key.split("-", 1)[1].isdigit()
    }
    try:
        changed = outstanding.save_reasons(run, reasons, current_user)
        db.session.commit()
        flash(f"{changed} reason{'s' if changed != 1 else ''} saved.", "success")
    except ServiceError as err:
        db.session.rollback()
        flash(str(err), "danger")
    return redirect(url_for("workspace.outstanding_page", sd=sd))


@bp.route("/<sd:sd>/outstanding/<int:version_id>/download")
@login_required
def download_outstanding(sd: date, version_id: int):
    run, _ = _load(sd)
    version = db.session.get(OutstandingVersion, version_id)
    if version is None or version.run_id != run.id:
        abort(404)
    found = outstanding.file_of(version)
    if found is None:
        abort(404)
    path, name = found
    return send_file(path, as_attachment=True, download_name=name)


# ---------------------------------------------------------------- review and audit trail (5.4)


@bp.route("/<sd:sd>/review")
@login_required
def review_page(sd: date):
    run, engine_run = _load(sd)
    return render_template(
        "workspace/review.html",
        tab="review",
        conditions=review.conditions(run),
        can_submit=review.can_submit(run, current_user),
        allowed=review.can_review(run, current_user),
        checklist=review.checklist(run),
        official=review.official(run),
        balances=closing.summary(run).get("balances", []),
        labels=outstanding.CHANGE_LABELS,
        **_header(run, engine_run),
    )


def _review_action(sd: date, action: Callable[[Run], str]) -> object:
    run, _ = _load(sd)
    try:
        message = action(run)
        db.session.commit()
        flash(message, "success")
    except ServiceError as err:
        db.session.rollback()
        flash(str(err), "danger")
    return redirect(url_for("workspace.review_page", sd=sd))


@bp.route("/<sd:sd>/review/submit", methods=["POST"])
@roles_required(Role.MAKER)
def submit_run(sd: date):
    def act(run: Run) -> str:
        review.submit(run, current_user)
        return "Submitted for review."

    return _review_action(sd, act)


@bp.route("/<sd:sd>/review/approve", methods=["POST"])
@roles_required(Role.CHECKER)
def approve_run(sd: date):
    def act(run: Run) -> str:
        review.approve(run, current_user)
        return "Approved and locked."

    return _review_action(sd, act)


@bp.route("/<sd:sd>/review/return", methods=["POST"])
@roles_required(Role.CHECKER)
def return_run(sd: date):
    comment = request.form.get("comment")

    def act(run: Run) -> str:
        review.return_run(run, current_user, comment)
        return "Returned to the maker."

    return _review_action(sd, act)


@bp.route("/<sd:sd>/downloads/official-outstanding")
@login_required
def download_official(sd: date):
    run, _ = _load(sd)
    version = review.official(run)
    found = outstanding.file_of(version) if version else None
    if version is None or found is None:
        abort(404)
    return send_file(found[0], as_attachment=True, download_name=(version.validation or {})["name"])


@bp.route("/<sd:sd>/audit")
@login_required
def audit_page(sd: date):
    run, engine_run = _load(sd)
    action = request.args.get("action") or None
    user_id = request.args.get("user", type=int)
    entries = audit.for_run(run, action, user_id)
    if request.args.get("format") == "csv":
        return _audit_csv(run, entries)
    everything = audit.for_run(run)
    return render_template(
        "workspace/audit.html",
        tab="audit",
        entries=entries,
        actions=sorted({e.action for e in everything}, key=audit.label),
        people=sorted({(e.user_id, e.user.display_name) for e in everything if e.user}, key=lambda x: x[1]),
        action_filter=action,
        user_filter=user_id,
        label=audit.label,
        **_header(run, engine_run),
    )


def _audit_csv(run: Run, entries):
    import csv
    import json
    from io import StringIO

    from flask import Response

    out = StringIO()
    writer = csv.writer(out)
    writer.writerow(["Time (UTC)", "User", "Action", "Object", "Before", "After", "Reason"])
    for e in entries:
        writer.writerow(
            [
                e.at.isoformat(timespec="seconds"),
                e.user.display_name if e.user else "System",
                audit.label(e.action),
                f"{e.object_type} {e.object_id or ''}".strip(),
                json.dumps(e.before, ensure_ascii=False, default=str) if e.before is not None else "",
                json.dumps(e.after, ensure_ascii=False, default=str) if e.after is not None else "",
                e.reason or "",
            ]
        )
    return Response(
        out.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename=Audit trail - SD {run.sd:%d %b %Y}.csv"},
    )
