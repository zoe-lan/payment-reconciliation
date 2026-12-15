"""Matching results: saving an engine result into the database, and reading it back for the screens
(US-02, US-03, US-04, US-05, US-06, US-14)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import Select, func, select

from app import ui_colours
from app.engine_adapter import engine_statuses
from app.engine_adapter.result_workbook import (
    GROUP_DISPLAY_KEYS,
    SECTION_SHEETS,
    SOURCE_SHEETS,
    ParsedResult,
    read_result_workbook,
)
from app.extensions import db
from app.models import (
    CheckResult,
    EngineRun,
    EngineRunKind,
    EngineRunStatus,
    MappingKind,
    MappingVersion,
    MatchGroup,
    ResultRow,
    Run,
    RunStatus,
    TradeResult,
    User,
    utcnow,
)
from app.services import audit, finals, mapping, run_workflow, storage
from app.services.errors import ValidationFailed

# Program status -> screen fill and font, from the engine's own colour table (soft tints of the Excel colours)
STATUS_COLOURS = {
    name: {"fill": ui_colours.fill(fill), "font": ui_colours.font(font)}
    for name, (fill, font) in engine_statuses.COLORS.items()
}
SIDE_LABELS = {"RED": "Redemption", "SUB": "Subscription"}
SOURCE_TABS = [
    ("bank_credits", "Bank Statement credits"),
    ("cpf_listing", "CPF listing"),
    ("platform_a_breakdown", "Platform A breakdown"),
    ("platform_b_breakdown", "Platform B breakdown"),
]
SHEET_TITLES = {v: k for k, v in {**SOURCE_SHEETS, **SECTION_SHEETS}.items()}
RECONCILED = engine_statuses.RECONCILED


# ---------------------------------------------------------------- import


def import_result(
    result_path: Path,
    *,
    sd: date | None = None,
    user: User | None = None,
    reference_files: dict[MappingKind, Path] | None = None,
    message: str = "Imported from the result file",
    engine_run: EngineRun | None = None,
    action: str = "result_imported",
) -> EngineRun:
    """Save a result workbook as the run's current matching result. A re-import keeps the earlier
    result as history (superseded), the same as a re-run. engine_run: the execution that produced the
    file (a run started on the web); without it a new, finished execution is recorded. The caller commits."""
    result_path = Path(result_path)
    parsed = read_result_workbook(result_path)
    if sd is not None and parsed.sd != sd:
        raise ValidationFailed(f"The result file is for SD {parsed.sd:%d %b %Y}, not {sd:%d %b %Y}.")

    run = db.session.scalars(select(Run).where(Run.sd == parsed.sd)).first()
    if run is None:
        run = Run(sd=parsed.sd, status=RunStatus.DRAFT.value, created_by_id=user.id if user else None)
        db.session.add(run)
        db.session.flush()
    run_workflow.ensure_editable(run)

    now = utcnow()
    if engine_run is None:
        versions = {
            kind: mapping.register_used_version(kind, path, user) for kind, path in (reference_files or {}).items()
        }
        engine_run = EngineRun(
            run_id=run.id,
            kind=EngineRunKind.MATCH.value,
            requested_by_id=user.id if user else None,
            queued_at=now,
            started_at=now,
            dealer_mapping_version_id=_id(versions.get(MappingKind.DEALER_MAPPING)),
            fund_matrix_version_id=_id(versions.get(MappingKind.FUND_MATRIX)),
            fund_holiday_version_id=_id(versions.get(MappingKind.FUND_HOLIDAY)),
        )
        db.session.add(engine_run)
    elif engine_run.run_id != run.id:
        raise ValidationFailed("The result file belongs to another run.")
    engine_run.status = EngineRunStatus.SUCCEEDED.value
    engine_run.progress = 100
    engine_run.message = message
    engine_run.finished_at = now
    for earlier in run.engine_runs:
        if earlier is not engine_run and earlier.kind == EngineRunKind.MATCH.value and not earlier.superseded:
            earlier.superseded = True
    db.session.flush()

    _save_parsed(engine_run, parsed)
    stored = storage.save_output(parsed.sd, engine_run.id, result_path)
    run_workflow.record_matching(run, user)
    audit.record(
        action,
        "engine_run",
        engine_run.id,
        run=run,
        after={
            "file": stored.name,
            "sha256": storage.sha256_of(stored),
            "trades": len(parsed.trades),
            "groups": len(parsed.groups),
        },
        user=user,
    )
    return engine_run


def _id(version: MappingVersion | None) -> int | None:
    return version.id if version is not None else None


def _save_parsed(engine_run: EngineRun, parsed: ParsedResult) -> None:
    group_ids: dict[tuple[str, str], int] = {}
    for g in parsed.groups:
        group = MatchGroup(
            engine_run_id=engine_run.id,
            side=g.side,
            group_key=g.group_key,
            status=g.status,
            reason_code=g.reason_code,
            bank_ref=g.bank_ref,
            total=g.total,
        )
        group.checks = [
            CheckResult(check_name=c.name, expected=c.expected, actual=c.actual, result=c.result) for c in g.checks
        ]
        db.session.add(group)
        db.session.flush()
        group_ids[(g.side, g.group_key)] = group.id

    db.session.add_all(
        TradeResult(
            engine_run_id=engine_run.id,
            side=t.side,
            pr_row=t.pr_row,
            trans_number=t.trans_number,
            dealer_account=t.dealer_account,
            dealer_name=t.dealer_name,
            fund=t.fund,
            td=t.td,
            sd=t.sd,
            currency=t.currency,
            gross=t.gross,
            net=t.net,
            program_status=t.program_status,
            reason_code=t.reason_code,
            reason=t.reason,
            remarks=t.remarks,
            suggested_refs=t.suggested_refs,
            pr_status=t.pr_status,
            match_group_id=group_ids.get((t.side, t.group_key)) if t.group_key else None,
        )
        for t in parsed.trades
    )
    save_sheets(engine_run, parsed.sheets)


def save_sheets(engine_run: EngineRun, sheets: dict[str, Any]) -> None:
    """Display sheets of a workbook: row 0 holds the sheet's columns and notes, then one row per line."""
    rows = []
    for key, sheet in sheets.items():
        rows.append(ResultRow(engine_run_id=engine_run.id, sheet=key, row_no=0, data=sheet.meta()))
        for n, row in enumerate(sheet.rows, start=1):
            data: dict[str, Any] = {"values": row.values}
            if row.fill_row:
                data["fill_row"] = True
            if row.section is not None:
                data["section"] = row.section
            rows.append(ResultRow(engine_run_id=engine_run.id, sheet=key, row_no=n, colour=row.colour, data=data))
    db.session.add_all(rows)
    db.session.flush()


# ---------------------------------------------------------------- reading


def get_run(sd: date) -> Run | None:
    return db.session.scalars(select(Run).where(Run.sd == sd)).first()


def current_match(run: Run) -> EngineRun | None:
    return run.current_engine_run(EngineRunKind.MATCH)


def current_close(run: Run) -> EngineRun | None:
    return run.current_engine_run(EngineRunKind.CLOSE)


@dataclass
class RunFigures:
    """Counts shown on Home and Runs for the run's current matching result."""

    engine_run_id: int | None = None
    trades: dict[str, int] = field(default_factory=lambda: {"RED": 0, "SUB": 0})
    not_finalised: int = 0
    reconciled: int = 0
    by_status: dict[str, int] = field(default_factory=dict)
    dealer_mapping_version: int | None = None

    @property
    def total(self) -> int:
        return sum(self.trades.values())

    @property
    def auto_match_rate(self) -> float | None:
        return round(100 * self.reconciled / self.total, 1) if self.total else None


def _current_match_ids(run_ids: list[int]) -> dict[int, int]:
    if not run_ids:
        return {}
    stmt = (
        select(EngineRun.run_id, func.max(EngineRun.id))
        .where(
            EngineRun.run_id.in_(run_ids),
            EngineRun.kind == EngineRunKind.MATCH.value,
            EngineRun.status == EngineRunStatus.SUCCEEDED.value,
            EngineRun.superseded.is_(False),
        )
        .group_by(EngineRun.run_id)
    )
    return dict(db.session.execute(stmt).all())


def figures_for(runs: list[Run]) -> dict[int, RunFigures]:
    """Figures for many runs with a few grouped queries (no query per run)."""
    match_ids = _current_match_ids([r.id for r in runs])
    result = {r.id: RunFigures() for r in runs}
    if not match_ids:
        return result
    run_of = {er_id: run_id for run_id, er_id in match_ids.items()}
    for run_id, er_id in match_ids.items():
        result[run_id].engine_run_id = er_id

    stmt = (
        select(
            TradeResult.engine_run_id,
            TradeResult.side,
            TradeResult.program_status,
            func.count(TradeResult.id),
        )
        .where(TradeResult.engine_run_id.in_(list(run_of)))
        .group_by(TradeResult.engine_run_id, TradeResult.side, TradeResult.program_status)
    )
    for er_id, side, status, count in db.session.execute(stmt):
        f = result[run_of[er_id]]
        f.trades[side] = f.trades.get(side, 0) + count
        f.by_status[status] = f.by_status.get(status, 0) + count
        if status == RECONCILED:
            f.reconciled += count
    by_id = {r.id: r for r in runs}
    for run_id, er_id in match_ids.items():
        engine_run = db.session.get(EngineRun, er_id)
        if engine_run is not None:
            open_counts = finals.open_by_status(by_id[run_id], engine_run)
            result[run_id].not_finalised = sum(open_counts.values())

    versions = db.session.execute(
        select(EngineRun.id, MappingVersion.version_no)
        .join(MappingVersion, MappingVersion.id == EngineRun.dealer_mapping_version_id)
        .where(EngineRun.id.in_(list(run_of)))
    )
    for er_id, number in versions:
        result[run_of[er_id]].dealer_mapping_version = number
    return result


def not_finalised_by_status(run: Run, engine_run: EngineRun) -> dict[str, int]:
    """Trades without a final status, by program result (US-15)."""
    return finals.open_by_status(run, engine_run)


def trades(engine_run: EngineRun, side: str) -> list[TradeResult]:
    stmt = (
        select(TradeResult)
        .where(TradeResult.engine_run_id == engine_run.id, TradeResult.side == side)
        .order_by(TradeResult.pr_row)
    )
    return list(db.session.scalars(stmt))


def trade_json(t: TradeResult, final: finals.TradeFinal | None = None) -> dict[str, Any]:
    data = {
        "id": t.id,
        "side": t.side,
        "pr_row": t.pr_row,
        "trans_number": t.trans_number,
        "dealer_account": t.dealer_account,
        "dealer_name": t.dealer_name,
        "fund": t.fund,
        "td": t.td.isoformat() if t.td else None,
        "sd": t.sd.isoformat() if t.sd else None,
        "currency": t.currency,
        "gross": float(t.gross) if t.gross is not None else None,
        "net": float(t.net) if t.net is not None else None,
        "program_status": t.program_status,
        "reason_code": t.reason_code,
        "remarks": t.remarks,
        "pr_status": t.pr_status,
        "finalised": t.pr_status is not None,
    }
    if final is not None:
        f, d = final.final, final.decision
        data.update(
            final_status=f.status if f else None,
            final_remarks=f.remarks if f else None,
            final_source=finals.SOURCE_LABELS[f.source] if f else None,
            finalised=f is not None,
            override=bool(d and d.is_override),
            program_changed=final.program_changed,
            decision=(
                {
                    "version": d.version,
                    "reason": d.reason,
                    "by": d.decided_by.display_name if d.decided_by else None,
                    "at": d.decided_at.isoformat(timespec="minutes") if d.decided_at else None,
                    "program_status": d.program_status_at_decision,
                }
                if d
                else None
            ),
            base=(
                {
                    "status": final.base.status,
                    "remarks": final.base.remarks,
                    "source": finals.SOURCE_LABELS[final.base.source],
                }
                if final.base
                else None
            ),
        )
    return data


def trades_json(run: Run, engine_run: EngineRun, side: str) -> list[dict[str, Any]]:
    detail = finals.details(run, engine_run)
    return [trade_json(t, detail.get(t.id)) for t in trades(engine_run, side)]


def sheet_keys(engine_run: EngineRun) -> set[str]:
    stmt = select(ResultRow.sheet).where(ResultRow.engine_run_id == engine_run.id, ResultRow.row_no == 0)
    return set(db.session.scalars(stmt))


def sheet(engine_run: EngineRun, key: str) -> tuple[dict[str, Any], list[ResultRow]] | None:
    stmt = (
        select(ResultRow)
        .where(ResultRow.engine_run_id == engine_run.id, ResultRow.sheet == key)
        .order_by(ResultRow.row_no)
    )
    rows = list(db.session.scalars(stmt))
    if not rows or rows[0].row_no != 0:
        return None
    return rows[0].data, rows[1:]


def sheet_json(meta: dict[str, Any], rows: list[ResultRow]) -> dict[str, Any]:
    """A stored sheet for the screen grids; colours are given as their screen tints."""
    return {
        "title": meta.get("title"),
        "columns": meta.get("columns", []),
        "note": meta.get("note"),
        "money_columns": meta.get("money_columns", []),
        "date_columns": meta.get("date_columns", []),
        "sections": meta.get("sections", []),
        "rows": [
            {
                "values": r.data.get("values", []),
                "colour": ui_colours.fill(r.colour),
                "fill_row": bool(r.data.get("fill_row")),
                "section": r.data.get("section"),
            }
            for r in rows
        ],
    }


def _row_dict(meta: dict[str, Any], row: ResultRow) -> dict[str, Any]:
    return dict(zip(meta.get("columns", []), row.data.get("values", []), strict=False))


def trade_detail(engine_run: EngineRun, side: str, trans_number: str, run: Run | None = None) -> dict[str, Any] | None:
    """Everything the match-detail panel shows for one trade (US-04)."""
    trade = db.session.scalars(
        select(TradeResult).where(
            TradeResult.engine_run_id == engine_run.id,
            TradeResult.side == side,
            TradeResult.trans_number == trans_number,
        )
    ).first()
    if trade is None:
        return None
    final = finals.details(run, engine_run).get(trade.id) if run is not None else None
    detail = trade_json(trade, final)
    detail.update(reason=trade.reason, suggested_refs=trade.suggested_refs or [])
    if run is not None:
        detail["allowed"] = list(finals.ALLOWED[side])

    group = trade.group
    detail["group"] = None
    if group is not None:
        group_trades = db.session.scalars(
            select(TradeResult.trans_number).where(TradeResult.match_group_id == group.id)
        ).all()
        group_row = None
        found = sheet(engine_run, GROUP_DISPLAY_KEYS[side])
        if found:
            meta, rows = found
            group_row = next(
                (_row_dict(meta, r) for r in rows if _row_dict(meta, r).get("Group ID") == group.group_key),
                None,
            )
        detail["group"] = {
            "key": group.group_key,
            "status": group.status,
            "reason_code": group.reason_code,
            "bank_ref": group.bank_ref,
            "total": float(group.total) if group.total is not None else None,
            "trades": list(group_trades),
            "row": group_row,
            "checks": [
                {"name": c.check_name, "expected": c.expected, "actual": c.actual, "result": c.result}
                for c in group.checks
            ],
        }
    detail["sources"] = _related_source_rows(engine_run, trade, group)
    return detail


def _related_source_rows(engine_run: EngineRun, trade: TradeResult, group: MatchGroup | None) -> list[dict[str, Any]]:
    """Rows of the source sheets that mention the trade, or carry its bank reference."""
    refs = {r for r in [trade.remarks, group.bank_ref if group else None, *(trade.suggested_refs or [])] if r}
    wanted_tr = trade.trans_number
    stmt = (
        select(ResultRow)
        .where(
            ResultRow.engine_run_id == engine_run.id,
            ResultRow.sheet.in_(list(SOURCE_SHEETS.values())),
        )
        .order_by(ResultRow.sheet, ResultRow.row_no)
    )
    by_sheet: dict[str, list[ResultRow]] = defaultdict(list)
    for row in db.session.scalars(stmt):
        by_sheet[row.sheet].append(row)

    found = []
    for key, rows in by_sheet.items():
        meta = rows[0].data if rows and rows[0].row_no == 0 else {}
        columns = meta.get("columns", [])
        hits = []
        for row in rows[1:]:
            values = row.data.get("values", [])
            as_text = {str(v) for v in values if v is not None}
            matched_trs = {
                part.strip()
                for v, name in zip(values, columns, strict=False)
                if name == "Matched Trans Number(s)" and v
                for part in str(v).split(",")
            }
            ref_columns = {
                str(v) for v, name in zip(values, columns, strict=False) if name in {"Bank Reference", "Bank Ref"}
            }
            if wanted_tr in as_text or wanted_tr in matched_trs or (refs & ref_columns):
                hits.append(row)
        if hits:
            found.append({"key": key, **sheet_json(meta, hits)})
    return found


# Display order of program statuses on the Home chart: done first, then what needs attention
STATUS_ORDER = [name for name, *_ in engine_statuses.STATUS_TABLE]


def stage_breakdown(run: Run) -> dict[str, Any]:
    """Home chart for one SD (US-05, change #5): trades by stage.

    inputs: Redemption / Subscription trades; match: program result of the current matching;
    close: final statuses after close (filled in once closing runs in the system, 5.2–5.3).
    Each row carries the side and status so the page can link to Results filtered.
    """
    stages: dict[str, Any] = {"inputs": None, "match": None, "close": None}
    engine_run = current_match(run)
    if engine_run is not None:
        stmt = (
            select(TradeResult.side, TradeResult.program_status, func.count(TradeResult.id))
            .where(TradeResult.engine_run_id == engine_run.id)
            .group_by(TradeResult.side, TradeResult.program_status)
        )
        by_side: dict[str, int] = defaultdict(int)
        by_status: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for side, status, count in db.session.execute(stmt):
            by_side[side] += count
            by_status[status][side] += count
        detail = finals.details(run, engine_run)
        open_count = sum(1 for d in detail.values() if d.final is None)
        if by_side:
            stages["inputs"] = {
                "centre": sum(by_side.values()),
                "centre_label": "trades",
                "rows": [
                    {"label": SIDE_LABELS[side], "count": by_side[side], "side": side, "status": None}
                    for side in ("RED", "SUB")
                    if by_side.get(side)
                ],
            }
            order = STATUS_ORDER + sorted(s for s in by_status if s not in STATUS_ORDER)
            stages["match"] = {
                "centre": open_count,
                "centre_label": "to finalise",
                "rows": [
                    {
                        "label": status,
                        "count": sum(by_status[status].values()),
                        "side": "RED" if by_status[status].get("RED") else "SUB",
                        "status": status,
                    }
                    for status in order
                    if status in by_status
                ],
            }
        if current_close(run) is not None:
            side_of = dict(
                db.session.execute(
                    select(TradeResult.id, TradeResult.side).where(TradeResult.engine_run_id == engine_run.id)
                ).all()
            )
            final_counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
            for tid, d in detail.items():
                label = d.final.status if d.final else "Not final"
                final_counts[label][side_of[tid]] += 1
            order = ["Reconciled", "Credit Not Received", "Debit Not Realized", "Rejected", "Not final"]
            stages["close"] = {
                "centre": open_count,
                "centre_label": "not final",
                "rows": [
                    {
                        "label": label,
                        "count": sum(final_counts[label].values()),
                        "side": "RED" if final_counts[label].get("RED") else "SUB",
                        "status": None,
                    }
                    for label in order + sorted(s for s in final_counts if s not in order)
                    if label in final_counts
                ],
            }
    for stage in stages.values():
        for row in (stage or {}).get("rows", []):
            row["colour"] = ui_colours.chart_fill(row["label"])
    reached = [name for name in ("inputs", "match", "close") if stages[name]]
    return {"stages": stages, "default": reached[-1] if reached else None}


def runs_with_figures(stmt: Select[Run]) -> list[tuple[Run, RunFigures]]:
    runs = list(db.session.scalars(stmt))
    figures = figures_for(runs)
    return [(r, figures[r.id]) for r in runs]


def auto_match_series(limit: int = 30) -> list[dict[str, Any]]:
    """Share of trades the program reconciled, for the last `limit` SDs with a result (US-05)."""
    recent = list(db.session.scalars(select(Run).order_by(Run.sd.desc()).limit(limit)))
    figures = figures_for(recent)
    series = [
        {"sd": r.sd.isoformat(), "label": r.sd.strftime("%d %b"), "rate": figures[r.id].auto_match_rate}
        for r in sorted(recent, key=lambda r: r.sd)
        if figures[r.id].total
    ]
    return series
