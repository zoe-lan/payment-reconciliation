"""
report.py: writes the matching results to an Excel report (Recon Result - SD dd Mmm yyyy.xlsx).

Sheets of the report:
    Summary              pre-run checks, input files, counts per status, how to paste back into the P&R
    Redemption           one row per trade; on the left the program's columns, on the right every P&R column from
                         "Account #" (column G) on; the rows line up with the P&R, so columns can be copied back
    Redemption - Groups  one row per group (= per bank payment)

When subscriptions run as well (run_recon.py):
    Subscription            as above; on the right the P&R Subscription columns from "Account #" (column D) on
    Subscription - Groups   one row per group (= per bank credit)
    Bank Credits - SGD   Detail Credits with As of Date = SD, with every original Bank Statement column;
    Bank Credits - USD   coloured by status: yellow = Reconciled and used up today;
                            green = Matched - Pending Review; orange = partly used today, the rest an advance payment
                            for a later SD; white = Unmatched / Name Mismatch / Manual, not matched or only an
                            advance payment; grey = collection account.
                            One credit with several statuses: white > orange > green > yellow. Row 1 is the key.

Reason is split into "Reason Code" (the fixed label) and "Reason" (the details), left of Remarks;
Remarks stay in column D (pasting back into the P&R works as before).
"""
from datetime import date, datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import statuses as S
from .redemption import RESULT_COLUMNS
from .subscription import SUB_RESULT_COLUMNS

# ---------------- Styles (font, border, colour, number format) ----------------
FONT = Font(name="Arial", size=10)
BOLD = Font(name="Arial", size=10, bold=True)
BORDER = Border(*(Side(style="thin", color="BFBFBF"),) * 4)
NAVY = "1F3864"
LIGHT_BLUE = "DDEBF7"
NUM = "#,##0.00;[Red]-#,##0.00"   # thousands separator + two decimals, negatives in red
DATE = "dd-mmm-yyyy"

RESULT_WIDTHS = [30, 40, 9, 18, 18, 15, 15, 40, 36]
SUB_RESULT_WIDTHS = [26, 60, 9, 18, 18, 15, 15, 13, 40, 40, 50]
PR_START_COLUMN_NAME = "Account #"   # P&R columns are copied from this one on (column G on Redemption, D on Subscription)
YELLOW, GREY, ORANGE, GREEN = "FFFF00", "D9D9D9", "FFC000", "92D050"   # colours of Bank Credits (S.credit_colour)
LEAD = ["Status", "Reason Code", "Reason", "Remarks (Net amount)", S.PR_STATUS, "Group ID"]   # Remarks stays in D;
# v0.4: P&R Status in E, so D:E are pasted together
COL_WIDTHS = {"Status": 26, "Reason Code": 24, "Reason": 60, "Remarks (Net amount)": 18, S.PR_STATUS: 18, "Group ID": 9,
              "Suggested Bank Ref": 18, "Group Net Total": 15, "Bank Statement Amount": 15, "Bank Statement As of Date": 13,
              "Outstanding Check": 40, "Payer (ORG)": 40, "Mapping Rule": 50, "Bank Statement Beneficiary (BNF)": 40,
              "Mapping Keyword": 36}
NUM_COLUMNS = {"Group Net Total", "Bank Statement Amount"}
DATE_COLUMNS = {"Bank Statement As of Date"}
RED_TEXT = Font(name="Arial", size=10, bold=True, color="9C0006")


def _fill(hex_color):
    return PatternFill("solid", fgColor=hex_color)


def _header(cell, bg=NAVY, fg="FFFFFF"):
    cell.fill = _fill(bg)
    cell.font = Font(name="Arial", size=10, bold=True, color=fg)
    cell.border = BORDER
    cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _paint_status(ws, row, n_cols, status, status_col=1):
    """Border on the whole row; the Status cell coloured by status."""
    for c in range(1, n_cols + 1):
        ws.cell(row, c).border = BORDER
        ws.cell(row, c).font = FONT
    fill, font_color = S.COLORS[status]
    cell = ws.cell(row, status_col)
    cell.fill = _fill(fill)
    cell.font = Font(name="Arial", size=10, bold=True, color=font_color)


def _format_value(cell, value):
    if isinstance(value, (datetime, date)):
        cell.number_format = DATE
    elif isinstance(value, float):
        cell.number_format = NUM


# ---------------- Summary ----------------
def _status_table(ws, row, title, statuses, trades, groups):
    """A small table "status → trades / groups / amount / action"; Unmatched split by Reason label. Returns the last row."""
    ws.cell(row, 1, title).font = Font(name="Arial", size=12, bold=True)
    row += 1
    for c, t in enumerate(["Status", "Trades", "Groups", "Net Amount", "Action required"], 1):
        ws.cell(row, c, t)
        _header(ws.cell(row, c))
    for status in statuses:
        fill, font_color = S.COLORS[status]
        row += 1
        sub = trades[trades["Status"] == status]
        n_groups = (groups["Status"] == status).sum() if not groups.empty else 0
        for c, v in enumerate([status, len(sub), int(n_groups), abs(sub["Net Amount"].sum()), S.ACTIONS[status]], 1):
            cell = ws.cell(row, c, v)
            cell.font, cell.border = FONT, BORDER
        ws.cell(row, 4).number_format = NUM
        ws.cell(row, 1).fill = _fill(fill)
        ws.cell(row, 1).font = Font(name="Arial", size=10, bold=True, color=font_color)
        if status == S.UNMATCHED:
            labels = sub["Reason"].map(S.label_of)
            g_labels = groups.loc[groups["Status"] == status, "Reason"].map(S.label_of) if not groups.empty else []
            for tag, action in S.UNMATCHED_LABELS:
                part = sub[labels == tag]
                n_g = int((g_labels == tag).sum()) if len(g_labels) else 0
                if not len(part) and not n_g:
                    continue
                row += 1
                for c, v in enumerate([f"   └ Reason Code: {tag}", len(part), n_g, abs(part["Net Amount"].sum()), action], 1):
                    cell = ws.cell(row, c, v)
                    cell.font, cell.border = FONT, BORDER
                ws.cell(row, 4).number_format = NUM
    row += 1
    for c, v in enumerate(["Total", len(trades), len(groups), abs(trades["Net Amount"].sum()), ""], 1):
        cell = ws.cell(row, c, v)
        cell.font, cell.border = BOLD, BORDER
    ws.cell(row, 4).number_format = NUM
    return row


def _write_sub_summary(ws, row, sub):
    """The Subscription part of the Summary sheet (below the Redemption part)."""
    row += 3
    if sub.result is None:
        ws.cell(row, 1, "Subscription NOT run").font = Font(name="Arial", size=12, bold=True, color="9C0006")
        for line in str(sub.error).splitlines():
            row += 1
            ws.cell(row, 1, line).font = RED_TEXT
        row += 1
        ws.cell(row, 1, "Fix the input above, then run again (the result file will be overwritten).").font = RED_TEXT
        return row
    t, g = sub.result.trades, sub.result.groups
    row = _status_table(ws, row, "Subscription – status overview", S.SUB_STATUSES, t, g)
    first, last = int(t["excel_row"].min()), int(t["excel_row"].max())
    row += 2
    ws.cell(row, 1, (f"How to paste back: clear all filters in the P&R Subscription tab, copy columns D:E "
                     f"(Remarks and P&R Status) rows {first}–{last} of the 'Subscription' sheet, and paste into "
                     f"columns B:C of the P&R Subscription tab at the same rows.")).font = \
        Font(name="Arial", size=10, italic=True, color=NAVY)
    row += 1
    ws.cell(row, 1, ("Before pasting: Remarks is also filled for Matched - Pending Review (light blue) – please check "
                     "every row that is not grey first. Name Mismatch leaves Remarks blank: the bank ref is in "
                     "Suggested Bank Ref – fill it in yourself once checked. P&R Status is blank for every row that "
                     "still needs you: fill in Reconciled, Credit Not Received or Rejected before the closing run.")).font = RED_TEXT
    return row


def _write_summary(wb, sd, checks, inputs, trades, groups, first_row, last_row, sub_out=None):
    ws = wb.active
    ws.title = "Summary"
    ws.sheet_view.showGridLines = False
    for col, width in zip("ABCDE", [44, 12, 12, 18, 56]):
        ws.column_dimensions[col].width = width

    ws["A1"] = "Reconciliation Result"
    ws["A1"].font = Font(name="Arial", size=16, bold=True, color=NAVY)
    ws["A2"] = f"Settlement Date: {sd:%d %b %Y}    |    Run at: {datetime.now():%d %b %Y %H:%M}"
    ws["A2"].font = Font(name="Arial", size=10, color="595959")

    row = 4
    ws.cell(row, 1, "Pre-run checks").font = Font(name="Arial", size=12, bold=True)
    all_checks = list(checks) + (list(sub_out.checks) if sub_out is not None else [])
    for name, result in all_checks:
        row += 1
        ws.cell(row, 1, name).font = FONT
        ok = str(result).startswith("PASS")
        ws.cell(row, 2, result).font = Font(name="Arial", size=10, bold=True, color="375623" if ok else "9C0006")

    row += 2
    ws.cell(row, 1, "Input files").font = Font(name="Arial", size=12, bold=True)
    for name, path in list(inputs) + (list(sub_out.inputs) if sub_out is not None else []):
        row += 1
        ws.cell(row, 1, name).font = FONT
        ws.cell(row, 2, str(path)).font = Font(name="Arial", size=10, color="595959")

    row += 2
    row = _status_table(ws, row, "Redemption – status overview", S.RED_STATUSES, trades, groups)

    row += 2
    ws.cell(row, 1, (f"How to paste back: clear all filters in the P&R Redemption tab, copy columns D:E "
                     f"(Remarks and P&R Status) rows {first_row}–{last_row} of the 'Redemption' sheet, and paste into "
                     f"columns E:F of the P&R Redemption tab at the same rows.")).font = \
        Font(name="Arial", size=10, italic=True, color=NAVY)
    row += 1
    ws.cell(row, 1, ("Before pasting: Remarks is also filled for Matched - Pending Review (light blue) – please check "
                     "every row that is not grey first. Name Mismatch leaves Remarks blank: the bank ref is in "
                     "Suggested Bank Ref – fill it in yourself once checked. P&R Status is blank for every row that "
                     "still needs you: fill in Reconciled, Credit Not Received or Rejected before the closing run.")).font = \
        Font(name="Arial", size=10, bold=True, color="9C0006")
    if sub_out is not None:
        _write_sub_summary(ws, row, sub_out)


# ---------------- Redemption / Subscription (rows line up with the P&R) ----------------
def _write_redemption(wb, sd, pr_sheet, trades):
    _write_aligned(wb, "Redemption", sd, pr_sheet, trades, RESULT_COLUMNS, RESULT_WIDTHS)


def _display_columns(result_columns):
    """the engine order: Status, Reason Code, Reason, Remarks (column D, as before), Group ID, then the rest."""
    rest = [c for c in result_columns if c not in LEAD]
    return LEAD + rest


def _with_reason_code(df):
    df = df.copy()
    split = [S.split_reason(st, rs) for st, rs in zip(df["Status"], df["Reason"])]
    df["Reason Code"] = [a for a, _ in split]
    df["Reason"] = [b for _, b in split]
    if "Remarks (Net amount)" in df.columns:
        df[S.PR_STATUS] = [S.pr_status(st, rm) or None for st, rm in zip(df["Status"], df["Remarks (Net amount)"])]
    return df


def _write_aligned(wb, tab, sd, pr_sheet, trades, result_columns, result_widths, num_cols=(), date_cols=()):
    """
    On the left the program's result columns, on the right every column of this P&R tab from "Account #" on;
    the rows line up with the P&R (same header row, each trade on its row), so whole columns can be pasted back.
    """
    ws = wb.create_sheet(tab)
    src = pr_sheet.worksheet
    hdr = pr_sheet.header_row
    result_columns = _display_columns(result_columns)
    result_widths = [COL_WIDTHS.get(c, 15) for c in result_columns]
    trades = _with_reason_code(trades)
    num_cols = [i for i, c in enumerate(result_columns, 1) if c in NUM_COLUMNS]
    date_cols = [i for i, c in enumerate(result_columns, 1) if c in DATE_COLUMNS]
    n_res = len(result_columns)

    # P&R columns from "Account #" to the last one
    start_col = next(col for col, name in pr_sheet.headers if name == PR_START_COLUMN_NAME)
    pr_cols = [col for col, _ in pr_sheet.headers if col >= start_col]
    n_total = n_res + len(pr_cols)

    # Above the header: title and section labels (only when the header is not on row 1)
    if hdr >= 3:
        ws.cell(1, 1, f"{tab} Reconciliation – SD {sd:%d %b %Y}").font = Font(name="Arial", size=12, bold=True, color=NAVY)
        ws.cell(1, n_res + 1, f"Rows are aligned with the P&R {tab} tab (same row numbers).").font = \
            Font(name="Arial", size=9, italic=True, color="595959")
    if hdr >= 2:
        ws.cell(hdr - 1, 1, "Added by reconciliation")
        ws.merge_cells(start_row=hdr - 1, start_column=1, end_row=hdr - 1, end_column=n_res)
        _header(ws.cell(hdr - 1, 1))
        ws.cell(hdr - 1, n_res + 1, f"Original P&R {tab} columns {get_column_letter(start_col)} → "
                                    f"{get_column_letter(pr_cols[-1])} (unchanged)")
        ws.merge_cells(start_row=hdr - 1, start_column=n_res + 1, end_row=hdr - 1, end_column=n_total)
        _header(ws.cell(hdr - 1, n_res + 1), bg=LIGHT_BLUE, fg=NAVY)

    # Header
    for c, (title, width) in enumerate(zip(result_columns, result_widths), 1):
        ws.cell(hdr, c, title)
        _header(ws.cell(hdr, c))
        ws.column_dimensions[get_column_letter(c)].width = width
    for offset, col in enumerate(pr_cols):
        c = n_res + 1 + offset
        title = src.cell(hdr, col).value
        ws.cell(hdr, c, title)
        _header(ws.cell(hdr, c), bg=LIGHT_BLUE, fg=NAVY)
        ws.column_dimensions[get_column_letter(c)].width = min(max(len(str(title or "")) + 2, 10), 38)
    ws.row_dimensions[hdr].height = 32

    # Data, row by row, on the same rows as the P&R
    by_row = trades.set_index("excel_row")
    last_row = int(trades["excel_row"].max())
    for r in range(hdr + 1, last_row + 1):
        for offset, col in enumerate(pr_cols):
            value = src.cell(r, col).value
            cell = ws.cell(r, n_res + 1 + offset, value)
            _format_value(cell, value)
        if r in by_row.index:
            t = by_row.loc[r]
            for c, col_name in enumerate(result_columns, 1):
                value = t[col_name]
                ws.cell(r, c, None if value is None or value != value else value)   # value != value is true only for NaN
            for c in num_cols:
                ws.cell(r, c).number_format = NUM
            for c in date_cols:
                ws.cell(r, c).number_format = DATE
            _paint_status(ws, r, n_total, t["Status"])

    ws.freeze_panes = ws.cell(hdr + 1, 4)   # freeze the header and the first 3 columns, so the status stays in view
    ws.auto_filter.ref = f"A{hdr}:{get_column_letter(n_total)}{last_row}"


# ---------------- Groups ----------------
def _write_groups(wb, groups):
    ws = wb.create_sheet("Redemption - Groups")
    cols = ["Status", "Group ID", "Match Key Type", "Match Key", "Currency", "Settlement Cycle", "No. of Trades",
            "Funds", "Group Net Total", "Remarks (Net amount)", "Suggested Bank Ref", "Bank Statement Amount",
            "Bank Statement Beneficiary (BNF)", "Mapping Keyword", "Reason Code", "Reason"]
    widths = [30, 9, 14, 34, 9, 10, 9, 40, 16, 18, 18, 16, 42, 36, 24, 50]
    groups = _with_reason_code(groups) if len(groups) else groups.assign(**{"Reason Code": []})
    for c, (title, width) in enumerate(zip(cols, widths), 1):
        ws.cell(1, c, title)
        _header(ws.cell(1, c))
        ws.column_dimensions[get_column_letter(c)].width = width
    for r, (_, g) in enumerate(groups.iterrows(), 2):
        for c, col in enumerate(cols, 1):
            value = g[col]
            ws.cell(r, c, None if value is None or value != value else value)
        _paint_status(ws, r, len(cols), g["Status"])
        ws.cell(r, 9).number_format = NUM
        ws.cell(r, 12).number_format = NUM
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{max(ws.max_row, 2)}"


# ---------------- Subscription - Groups ----------------
SUB_GROUP_COLS = ["Status", "Group ID", "Rule", "Group By", "Currency", "No. of Trades", "Funds", "Trade Dates",
                  "Group Net Total", "Remarks (Net amount)", "Suggested Bank Ref", "Bank Statement Amount",
                  "Bank Statement As of Date", "Expected Arrival", "Payer (ORG)", "Outstanding Check", "Reason Code", "Reason"]
SUB_GROUP_WIDTHS = [26, 8, 50, 14, 8, 8, 22, 18, 15, 16, 18, 15, 12, 14, 36, 40, 24, 70]


def _write_sub_groups(wb, groups):
    ws = wb.create_sheet("Subscription - Groups")
    if len(groups):
        groups = _with_reason_code(groups)
    for c, (title, width) in enumerate(zip(SUB_GROUP_COLS, SUB_GROUP_WIDTHS), 1):
        ws.cell(1, c, title)
        _header(ws.cell(1, c))
        ws.column_dimensions[get_column_letter(c)].width = width
    for r, (_, g) in enumerate(groups.iterrows(), 2):
        for c, col in enumerate(SUB_GROUP_COLS, 1):
            value = g.get(col)
            cell = ws.cell(r, c, None if value is None or value != value else value)
            _format_value(cell, value)
        _paint_status(ws, r, len(SUB_GROUP_COLS), g["Status"])
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(SUB_GROUP_COLS))}{max(ws.max_row, 2)}"


# ---------------- Bank Credits - SGD / USD ----------------
CREDIT_ADDED = ["Recon Status", "Matched Trans Number(s)", "Reason"]
CREDIT_HIDDEN = {"BNF", "BBK", "ORG", "OGB", "Payer", "Collection", "_color"}   # helper columns added by the program, not written out


def _write_credits(wb, credits, currency, sd):
    ws = wb.create_sheet(f"Bank Credits - {currency}")
    day = credits[credits["Currency"] == currency]
    cols = CREDIT_ADDED + [c for c in credits.columns if c not in CREDIT_ADDED and c not in CREDIT_HIDDEN]
    ws.cell(1, 1, S.CREDIT_COLOUR_LEGEND).font = Font(name="Arial", size=10, italic=True, color=NAVY)   # colour legend
    for c, title in enumerate(cols, 1):
        ws.cell(2, c, title)
        _header(ws.cell(2, c), bg=NAVY if title in CREDIT_ADDED else LIGHT_BLUE, fg="FFFFFF" if title in CREDIT_ADDED else NAVY)
        width = {"Recon Status": 26, "Matched Trans Number(s)": 22, "Reason": 60, "Text": 60}.get(title, 14)
        ws.column_dimensions[get_column_letter(c)].width = width
    for r, (_, row) in enumerate(day.iterrows(), 3):
        fill = {"matched": YELLOW, "review": GREEN, "partial": ORANGE, "collection": GREY}.get(row["_color"])
        for c, col in enumerate(cols, 1):
            value = row[col]
            cell = ws.cell(r, c, None if value is None or value != value else value)
            cell.font, cell.border = FONT, BORDER
            _format_value(cell, value)
            if col == "Text":
                cell.alignment = Alignment(wrap_text=False)
            if fill:
                cell.fill = _fill(fill)
    if day.empty:
        ws.cell(3, 1, f"No {currency} Detail Credits with As of Date {sd:%d %b %Y}").font = FONT
    ws.freeze_panes = "B3"
    ws.auto_filter.ref = f"A2:{get_column_letter(len(cols))}{max(ws.max_row, 3)}"


# ---------------- Main function ----------------
def write_report(output_file, sd, checks, inputs, pr_red, trades, groups, sub=None):
    """
    Write the sheets in order, then save.
    sub = None: redemptions only (run_redemption.py, as before);
    sub = SubOutput (run_recon.py): plus the subscription sheets; when Sub did not run, the Summary says why in red.
    """
    wb = Workbook()
    first_row = int(trades["excel_row"].min())   # P&R row of the first trade
    last_row = int(trades["excel_row"].max())    # P&R row of the last trade
    _write_summary(wb, sd, checks, inputs, trades, groups, first_row, last_row, sub)
    _write_redemption(wb, sd, pr_red, trades)
    _write_groups(wb, groups)
    if sub is not None and sub.result is not None:
        _write_aligned(wb, "Subscription", sd, sub.pr_sheet, sub.result.trades, SUB_RESULT_COLUMNS,
                       SUB_RESULT_WIDTHS)
        _write_sub_groups(wb, sub.result.groups)
        for currency in ("SGD", "USD"):
            _write_credits(wb, sub.result.credits, currency, sd)
    output_file.parent.mkdir(parents=True, exist_ok=True)   # create the Output folder if it is missing
    wb.save(output_file)
