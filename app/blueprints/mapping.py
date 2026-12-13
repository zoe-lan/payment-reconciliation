"""Mapping page (US-07, US-30–US-32): the active version of each reference workbook, its history and sheets;
uploading a new version; changing Dealer Mapping in the web as a draft; approving (a checker, for Dealer
Mapping) or activating (a maker or admin, for Fund Matrix and Fund Holiday) a version waiting."""

from __future__ import annotations

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from app import schemas
from app.extensions import db
from app.models import MappingKind, MappingVersion, Role
from app.services import mapping, mapping_edit, storage
from app.services.errors import ConflictError, ServiceError, ValidationFailed
from app.services.permissions import roles_required

bp = Blueprint("mapping", __name__, url_prefix="/mapping")


@bp.route("")
@login_required
def index():
    try:
        kind = MappingKind(request.args.get("kind", MappingKind.DEALER_MAPPING.value))
    except ValueError:
        kind = MappingKind.DEALER_MAPPING
    all_versions = mapping.versions(kind)
    shown = None
    if request.args.get("version", type=int):
        shown = next((v for v in all_versions if v.id == request.args.get("version", type=int)), None)
    active = mapping.active_version(kind)
    shown = shown or active
    tables = mapping.tables(shown) if shown else ()
    sheet = request.args.get("sheet")
    names = [t.name for t in tables]
    if sheet not in names:
        sheet = names[0] if names else None
    pending = mapping.pending_version(kind)
    can_edit = (
        mapping_edit.editable(kind) and current_user.has_role(Role.MAKER) and pending is None and active is not None
    )
    editing = can_edit and bool(request.args.get("edit")) and shown is active
    return render_template(
        "mapping/index.html",
        kind=kind,
        kinds=mapping.LABELS,
        active=active,
        pending=pending,
        pending_changes=mapping_edit.changes_of(pending) if pending else [],
        pending_rows=(
            mapping_edit.row_differences(pending)
            if pending and (pending.validation or {}).get("source") != "web"
            else []
        ),
        can_approve=bool(pending and mapping_edit.can_approve(pending, current_user)),
        needs_checker=bool(pending and mapping_edit.needs_checker(pending)),
        draft=mapping_edit.draft_shown(kind) if mapping_edit.editable(kind) else [],
        can_edit=can_edit,
        editing=editing,
        not_editable_sheets=mapping_edit.NOT_EDITABLE_SHEETS,
        can_change=current_user.has_role(Role.MAKER, Role.ADMIN),
        shown=shown,
        versions=all_versions,
        summary=mapping.summary_text,
        summary_detail=mapping.summary_detail,
        sheet_names=names,
        sheet=sheet,
        sheet_index=names.index(sheet) if sheet else None,
    )


@bp.route("/<int:version_id>/download")
@login_required
def download(version_id: int):
    version = db.session.get(MappingVersion, version_id)
    if version is None:
        abort(404)
    f = version.input_file
    label = mapping.LABELS[MappingKind(version.kind)]
    path = storage.resolve(f.stored_path)
    return send_file(path, as_attachment=True, download_name=f"{label} v{version.version_no}{path.suffix}")


def _version(version_id: int) -> MappingVersion:
    version = db.session.get(MappingVersion, version_id)
    if version is None:
        abort(404)
    return version


@bp.route("/<kind>/upload", methods=["POST"])
@roles_required(Role.MAKER, Role.ADMIN)
def upload(kind: str):
    try:
        mapping_kind = MappingKind(kind)
    except ValueError:
        abort(404)
    file = request.files.get("file")
    if file is None or not file.filename:
        flash("Choose a file.", "danger")
        return redirect(url_for("mapping.index", kind=kind))
    try:
        version = mapping.upload_version(mapping_kind, file, current_user)
        db.session.commit()
    except ValidationFailed as err:
        db.session.rollback()
        flash(f"{mapping.LABELS[mapping_kind]} not accepted: {err}", "danger")
        return redirect(url_for("mapping.index", kind=kind))
    except ConflictError as err:
        db.session.rollback()
        flash(str(err), "danger")
        return redirect(url_for("mapping.index", kind=kind))
    flash(f"{mapping.LABELS[mapping_kind]} v{version.version_no} uploaded.", "success")
    return redirect(url_for("mapping.index", kind=kind, version=version.id))


@bp.route("/<int:version_id>/activate", methods=["POST"])
@roles_required(Role.MAKER, Role.ADMIN, Role.CHECKER)
def activate(version_id: int):
    version = _version(version_id)
    try:
        mapping_edit.approve(version, current_user)
        db.session.commit()
        flash(f"v{version.version_no} is now active.", "success")
    except ServiceError as err:
        db.session.rollback()
        flash(str(err), "danger")
    return redirect(url_for("mapping.index", kind=version.kind))


@bp.route("/<int:version_id>/discard", methods=["POST"])
@roles_required(Role.MAKER, Role.ADMIN, Role.CHECKER)
def discard(version_id: int):
    version = _version(version_id)
    word = "returned" if mapping_edit.needs_checker(version) else "discarded"
    try:
        mapping_edit.return_version(version, current_user, request.form.get("comment"))
        db.session.commit()
        flash(f"v{version.version_no} {word}.", "success")
    except ServiceError as err:
        db.session.rollback()
        flash(str(err), "danger")
    return redirect(url_for("mapping.index", kind=version.kind))


# ---------------------------------------------------------------- draft changes made in the web (5.5)


def _kind(kind: str) -> MappingKind:
    try:
        return MappingKind(kind)
    except ValueError:
        abort(404)


def _json_reply(action, kind: MappingKind):
    try:
        result = action()
        db.session.commit()
    except ServiceError as err:
        db.session.rollback()
        return jsonify(error=str(err)), 409 if isinstance(err, ConflictError) else 400
    return jsonify(result=result, draft_count=len(mapping_edit.draft(kind)))


@bp.route("/<kind>/draft/sheet")
@login_required
def draft_sheet(kind: str):
    return jsonify(mapping_edit.sheet_with_draft(_kind(kind), request.args.get("sheet", "")))


@bp.route("/<kind>/draft/cell", methods=["POST"])
@roles_required(Role.MAKER)
def draft_cell(kind: str):
    k, data = _kind(kind), request.get_json(silent=True)

    def action():
        body = schemas.parse(schemas.MappingCellIn, data)
        mapping_edit.set_cell(k, body.sheet, body.row, body.column, body.value, current_user)
        return "saved"

    return _json_reply(action, k)


@bp.route("/<kind>/draft/rows", methods=["POST"])
@roles_required(Role.MAKER)
def draft_add_row(kind: str):
    k, data = _kind(kind), request.get_json(silent=True)

    def action():
        body = schemas.parse(schemas.MappingSheetIn, data)
        return f"new-{mapping_edit.add_row(k, body.sheet, current_user).id}"

    return _json_reply(action, k)


@bp.route("/<kind>/draft/delete", methods=["POST"])
@roles_required(Role.MAKER)
def draft_delete_row(kind: str):
    k, data = _kind(kind), request.get_json(silent=True)

    def action():
        body = schemas.parse(schemas.MappingRowIn, data)
        mapping_edit.delete_row(k, body.sheet, body.row, current_user)
        return "deleted"

    return _json_reply(action, k)


def _form_action(kind: MappingKind, action, message: str, sheet: str | None = None):
    try:
        result = action()
        db.session.commit()
        flash(message.format(result=result), "success")
    except ServiceError as err:
        db.session.rollback()
        flash(str(err), "danger")
    return redirect(url_for("mapping.index", kind=kind.value, sheet=sheet))


@bp.route("/<kind>/draft/<int:change_id>/undo", methods=["POST"])
@roles_required(Role.MAKER)
def draft_undo(kind: str, change_id: int):
    k = _kind(kind)
    return _form_action(k, lambda: mapping_edit.undo(k, change_id, current_user), "Change undone.")


@bp.route("/<kind>/draft/discard", methods=["POST"])
@roles_required(Role.MAKER)
def draft_discard(kind: str):
    k = _kind(kind)
    return _form_action(k, lambda: mapping_edit.discard_draft(k, current_user), "{result} changes discarded.")


@bp.route("/<kind>/draft/submit", methods=["POST"])
@roles_required(Role.MAKER)
def draft_submit(kind: str):
    k = _kind(kind)
    reasons = {
        int(key.split("-", 1)[1]): value
        for key, value in request.form.items()
        if key.startswith("reason-") and key.split("-", 1)[1].isdigit()
    }

    def action():
        return mapping_edit.submit(k, reasons, current_user).version_no

    return _form_action(k, action, "v{result} submitted for approval.")
