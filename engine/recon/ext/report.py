"""
report.py — adds the new modules' parts to the result workbook written by the engine:
  Summary (bottom)  New modules: what was read for each input, reading problems and reminders (missing files,
                    unreadable listing pages, fund names not in the mapping), earlier P&R files used
  CPF Listing       only the faxes (agent code + TD) with a trade of today's SD; one summary row per fax
  Platform A Breakdown   only the breakdowns with a trade of today's SD; status of every line
  Platform B Breakdown same for Platform B
Line status: Reconciled earlier / Reconciled today (or today's status) / Advance payment /
Earlier SD – not reconciled / Unmatched; CPF Listing also Rejection / Left out of payment.
The breakdown and listing files themselves are not changed.
"""
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .. import statuses as S

HEADER_FILL = PatternFill("solid", fgColor="1F3864")
FONT = Font(name="Arial", size=10)
ROW_FILL = {S.ROW_RECONCILED_EARLIER: "D9D9D9", S.ROW_RECONCILED_TODAY: "D9D9D9", S.ROW_REJECTION: "D9D9D9",
            S.ROW_ADVANCE: None, S.ROW_EARLIER_NOT_RECONCILED: "FFC7CE", S.ROW_LEFT_OUT: "F8CBAD",
            "Summary": "DDEBF7"}
CPF_COLUMNS = ["Status", "SD (TEE)", "Value Payment Date", "Agent Code", "Listing File", "TD", "Fund", "ISIN",
               "Account #", "TXN", "Gross", "Bank Ref", "Reason Code", "Reason"]
BD_COLUMNS = ["Status", "SD (TEE)", "Breakdown File", "Payment Date", "Dealer Account Number", "Fund", "TD", "Net",
              "Trans Number", "Bank Ref", "Reason Code", "Reason"]
WIDTHS = {"Status": 26, "Listing File": 40, "Breakdown File": 40, "Fund": 42, "Reason": 70, "Reason Code": 24,
          "Bank Ref": 16, "Account #": 12, "Dealer Account Number": 14, "ISIN": 14}


def _fill_of(status):
    if status in ROW_FILL:
        return ROW_FILL[status]
    return S.COLORS.get(status, (None,))[0]


def _table(ws, rows: list, columns: list, empty_text: str):
    ws.append(columns)
    for c in ws[1]:
        c.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
        c.fill = HEADER_FILL
        c.alignment = Alignment(wrap_text=True, vertical="center")
    if not rows:
        ws.append([empty_text])
        return
    for r in rows:
        ws.append([(v.item() if hasattr(v, "item") else v) for v in (r.get(c) for c in columns)])
        row = ws[ws.max_row]
        for cell in row:
            cell.font = FONT
            if isinstance(cell.value, (date, datetime)):
                cell.number_format = "dd mmm yyyy"
            elif isinstance(cell.value, float):
                cell.number_format = "#,##0.00"
        fill = _fill_of(r.get("Status"))
        if fill:
            row[0].fill = PatternFill("solid", fgColor=fill)
        if r.get("Status") == "Summary":
            for cell in row:
                cell.font = Font(name="Arial", size=10, italic=True)
                cell.fill = PatternFill("solid", fgColor=ROW_FILL["Summary"])
    for i, name in enumerate(columns, 1):
        ws.column_dimensions[get_column_letter(i)].width = WIDTHS.get(name, 13)
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{ws.max_row}"


def _summary_section(wb, ext):
    ws = wb["Summary"]
    row = ws.max_row + 3
    ws.cell(row, 1, "New modules – CPF/SRS agent banks, Platform A / Platform B, Platform C").font = \
        Font(name="Arial", size=12, bold=True)
    row += 1
    ws.cell(row, 1, "Input").font = Font(name="Arial", size=10, bold=True)
    ws.cell(row, 2, "What was read").font = Font(name="Arial", size=10, bold=True)
    for k, v in ext.inputs.files.items():
        row += 1
        ws.cell(row, 1, k).font = FONT
        ws.cell(row, 2, v).font = Font(name="Arial", size=10, color="595959")
    earlier = ext.inputs.earlier
    if earlier is not None and earlier.notes:
        for sd, note in sorted(earlier.notes.items()):
            row += 1
            ws.cell(row, 1, f"Earlier P&R (SD {sd:%d %b})").font = FONT
            ws.cell(row, 2, note).font = Font(name="Arial", size=10, color="595959")
    problems = list(dict.fromkeys(ext.inputs.problems))
    row += 2
    ws.cell(row, 1, "Reminders and reading problems (check these)" if problems else
            "Reminders and reading problems: none").font = Font(name="Arial", size=10, bold=True,
                                                               color="9C0006" if problems else "375623")
    for p in problems:
        row += 1
        ws.cell(row, 1, p).font = Font(name="Arial", size=10, color="9C0006")


def add_module_sheets(path: Path, ext) -> None:
    wb = load_workbook(path)
    for name in ("New Modules", "CPF Listing", "Platform A Breakdown", "Platform B Breakdown"):
        if name in wb.sheetnames:
            del wb[name]
    _summary_section(wb, ext)
    views = {m.name: m.view for m in ext.modules}
    ws = wb.create_sheet("CPF Listing")
    _table(ws, views.get("CPF/SRS", []), CPF_COLUMNS, "No CPF/SRS trade with today's SD")
    lines = views.get("Breakdown", [])
    for dealer in ("Platform A", "Platform B"):
        ws = wb.create_sheet(f"{dealer} Breakdown")
        _table(ws, [r for r in lines if r["Dealer"] == dealer], BD_COLUMNS, f"No {dealer} trade with today's SD")
    wb.save(path)
