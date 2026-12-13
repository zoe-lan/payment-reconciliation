"""
report.py — the Closing workbook and the Late Payments sheet of the first run.
"""
from copy import copy
from datetime import date, datetime
from pathlib import Path

import openpyxl
import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .. import statuses as S
from ..ext import report as ext_report

NAVY = "1F3864"
HEAD = PatternFill("solid", fgColor=NAVY)
BOLD = Font(name="Arial", size=10, bold=True)
FONT = Font(name="Arial", size=10)
RED_FONT = Font(name="Arial", size=10, bold=True, color="9C0006")
GREEN_FONT = Font(name="Arial", size=10, bold=True, color="375623")
FILLS = {"yellow": "FFFF00", "orange": "FFC000", "blue": "9DC3E6", "white": None, "grey": "D9D9D9",
         "green": "92D050", "red": "FFC7CE"}
CNR_FILL = PatternFill("solid", fgColor="FFC7CE")


def _fill(name):
    c = FILLS.get(name)
    return PatternFill("solid", fgColor=c) if c else None


def _v(x):
    if x is None or (isinstance(x, float) and x != x):
        return None
    if isinstance(x, pd.Timestamp):
        return x.to_pydatetime()
    return x.item() if hasattr(x, "item") else x


def _table(ws, row: int, columns: list, rows: list, title: str = None, widths: dict = None) -> int:
    if title:
        ws.cell(row, 1, title).font = Font(name="Arial", size=11, bold=True, color=NAVY)
        row += 1
    for c, name in enumerate(columns, 1):
        cell = ws.cell(row, c, name)
        cell.font = Font(name="Arial", size=10, bold=True, color="FFFFFF")
        cell.fill = HEAD
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    row += 1
    if not rows:
        ws.cell(row, 1, "none").font = Font(name="Arial", size=10, italic=True, color="595959")
        return row + 2
    for r in rows:
        fill = r.pop("_fill", None) if isinstance(r, dict) else None
        vals = [r.get(c) for c in columns] if isinstance(r, dict) else list(r)
        for c, v in enumerate(vals, 1):
            cell = ws.cell(row, c, _v(v))
            cell.font = FONT
            if isinstance(cell.value, (date, datetime)):
                cell.number_format = "dd mmm yyyy"
            elif isinstance(cell.value, float):
                cell.number_format = "#,##0.00"
            if fill is not None:
                cell.fill = fill
        row += 1
    if widths:
        for i, name in enumerate(columns, 1):
            ws.column_dimensions[get_column_letter(i)].width = max(ws.column_dimensions[get_column_letter(i)].width
                                                                   or 0, widths.get(name, 12))
    return row + 1


def write_not_final(path: Path, sd: date, bad: list) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.cell(1, 1, f"Closing – SD {sd:%d %b %Y}: NOT RUN").font = Font(name="Arial", size=13, bold=True, color="9C0006")
    ws.cell(2, 1, (f"{len(bad)} trade(s) in the P&R are not final. Subscription: Reconciled, Credit Not Received or "
                   "Rejected; Redemption: Reconciled, Rejected or Debit Not Realized. Fix them in "
                   "the P&R, save, and run again. "
                   "Nothing else is produced until then (no Platform A Settlement, no Outstanding draft).")).font = RED_FONT
    cols = ["Tab", "P&R row", "Trans Number", "Dealer", "Fund", "Net Amount", "Status in P&R", "Remarks in P&R",
            "Allowed"]
    _table(ws, 4, cols, bad, widths={"Dealer": 36, "Status in P&R": 28, "Remarks in P&R": 22, "Allowed": 50})
    ws.column_dimensions["A"].width = 16
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def final_views(ext, final: dict) -> dict:
    """Module sheet rows with today's trades set to their final P&R result."""
    out = {}
    if ext is None:
        return out
    for m in ext.modules:
        rows = []
        for r in m.view:
            r = dict(r)
            key = str(r.get("TXN") or r.get("Trans Number") or "").replace(".0", "")
            f = final.get(key)
            if f is not None and r.get("Status") not in (S.ROW_RECONCILED_EARLIER, S.ROW_ADVANCE,
                                                         S.ROW_EARLIER_NOT_RECONCILED, "Summary"):
                st, ref = f
                r["Status"] = {S.RECONCILED: S.ROW_RECONCILED_TODAY, S.REJECTED: S.ROW_REJECTION,
                               S.CREDIT_NOT_RECEIVED: S.CREDIT_NOT_RECEIVED}.get(st, r.get("Status"))
                if st == S.RECONCILED and ref:
                    r["Bank Ref"] = ref
            rows.append(r)
        out[m.name] = rows
    return out


def write_closing(path: Path, sd: date, run_info: dict, settle: dict, comm, credits_final: dict, late: dict,
                  os_res, views: dict, draft_path: Path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.column_dimensions["A"].width = 46
    ws.column_dimensions["B"].width = 120
    ws.cell(1, 1, f"Closing – SD {sd:%d %b %Y}").font = Font(name="Arial", size=13, bold=True, color=NAVY)
    r = 2
    auto = list(getattr(os_res, "auto", []))
    ws.cell(r, 1, f"Deleted automatically today: {len(auto)}").font = RED_FONT if auto else BOLD
    ws.cell(r, 2, ("Late payments received, held-back redemptions paid, last month's commission / exit fee paid – "
                   "please check each one" if auto else "none")).font = FONT
    for cur, what, key, amt, how in auto:
        r += 1
        ws.cell(r, 1, f"{cur} {key}").font = Font(name="Arial", size=10, bold=True, color="9C0006")
        ws.cell(r, 2, f"{what}: {float(amt or 0):,.2f} – {how}").font = Font(name="Arial", size=10, color="9C0006")
    r += 2
    for k, v in run_info.items():
        ws.cell(r, 1, k).font = BOLD
        ws.cell(r, 2, str(v)).font = FONT
        r += 1
    ws.cell(r, 1, "Colours in the Outstanding draft").font = BOLD
    ws.cell(r, 2, "yellow = empty cell the program could not fill – a person must fill it; light red = the program kept "
                  "the row – a person checks it and decides (see Changes for the reason)").font = FONT
    r += 2
    ws.cell(r, 1, "Balance check (Credits not received + Debits not realized = Bank Statement Closing Ledger Balance)").font = BOLD
    r += 1
    for cur, (cn, dn, cl, diff) in os_res.totals.items():
        ok = diff is not None and abs(diff) < 0.005
        ws.cell(r, 1, cur).font = BOLD
        ws.cell(r, 2, f"{cn:,.2f} + {dn:,.2f} = {cn + dn:,.2f}; closing {cl:,.2f} → difference {diff:,.2f} "
                      f"{'(balanced)' if ok else '(NOT BALANCED – see Changes)'}" if cl is not None else
                      "closing balance not in Bank Statement").font = GREEN_FONT if ok else RED_FONT
        r += 1
    r += 1
    ws.cell(r, 1, "Commission / exit fee month to date").font = BOLD
    r += 1
    for (y, m), v in sorted(comm.mtd.items()):
        ws.cell(r, 1, f"{date(y, m, 1):%b %Y}").font = FONT
        ws.cell(r, 2, f"broker commission {v['broker']:,.2f}; redemption fee {v['rfee']:,.2f}").font = FONT
        r += 1
    notes = (list(comm.notes) + [f"Missing paste: {p} {t} {f} TD {td:%d %b} SD {s:%d %b}" for p, t, f, td, s in comm.missing]
             + list(settle["notes"]) + list(os_res.manual) + [f"To fill: {t}" for t in os_res.to_fill])
    r += 1
    ws.cell(r, 1, "Please check" if notes else "Please check: nothing").font = RED_FONT if notes else GREEN_FONT
    for n in notes:
        r += 1
        ws.cell(r, 2, n).font = Font(name="Arial", size=10, color="9C0006")
    r += 2
    dn = late.get("dnr", {}) or {}
    ws.cell(r, 1, "Held-back redemptions (Debit Not Realized)").font = BOLD
    ws.cell(r, 2, f"paid today {len(dn.get('paid', []))}; to check {len(dn.get('review', []))}; still held back "
                  f"{len(dn.get('waiting', []))}").font = FONT
    r += 1
    rec = late.get("received", [])
    ws.cell(r, 1, "Late payments received today").font = BOLD
    ws.cell(r, 2, f"{sum(1 for d in rec if d['Result'] == 'matched')} matched, "
                  f"{sum(1 for d in rec if d['Result'] == 'review')} to confirm; still waiting "
                  f"{len(late.get('waiting', []))}").font = FONT
    r += 1
    ws.cell(r, 1, "Outstanding draft").font = BOLD
    ws.cell(r, 2, str(draft_path)).font = FONT
    r += 1
    ws.cell(r, 2, "Review it, fill the yellow cells, then copy it to the Outstanding Reporting folder under its usual "
                  "name. The program never writes into that folder.").font = Font(name="Arial", size=10, italic=True)

    # Platform A Settlement
    s = wb.create_sheet("Platform A Settlement")
    cols = ["Step", "Currency", "Platform A Trans Type", "Formula", "P&R trades", "E/T", "Rejected", "PAC", "DNR", "CNR",
            "To settle", "Platform A shows (fill in)", "Tally"]
    row = _table(s, 1, cols, [dict(x) for x in settle["steps"]], title="Number of records to settle",
                 widths={"Platform A Trans Type": 30, "Formula": 40, "Platform A shows (fill in)": 16})
    row = _table(s, row, ["Trans Number", "Original SD", "Fund", "Amount", "Bank Ref", "How"], settle.get("dnr_paid", []),
                 title="1a / 2a – earlier SD, Debit Not Realized paid today: settle these one by one")
    row = _table(s, row, ["Trans Number", "Original SD", "Fund", "Dealer", "Amount", "Bank Ref", "Received"],
                 settle["late"], title="3a – earlier SD, late payment received today: settle these one by one")
    row = _table(s, row, ["Trans Number", "Fund", "Dealer Code", "Dealer Name", "Gross", "Dealer %", "Net"],
                 sorted(settle["net"], key=lambda x: str(x["Trans Number"])),
                 title="Change G/N to Net: net-settlement brokers BRA / BRC / PLB / BRD")
    ex = settle["excluded"]
    ex_rows = [{"Tab": t["Tab"], "Trans Number": t["Trans Number"], "Reason": t["Cat"], "Fund": t.get("Fund"),
                "Dealer": t.get("Dealer Name"), "Net": t.get("Net Amount"), "Currency": t.get("Currency")}
               for _, t in ex.iterrows()]
    row = _table(s, row, ["Tab", "Trans Number", "Reason", "Fund", "Dealer", "Net", "Currency"], ex_rows,
                 title="Not settled in steps 1–4 (E/T and PAC Wire: steps 5/6; Rejected; DNR: when paid; CNR: when the money arrives)")
    for name, df in settle["lists"].items():
        rows_ = [{"Trans Number": t["Trans Number"], "Fund": t.get("Fund"), "Dealer": t.get("Dealer Name"),
                  "Net": t.get("Net Amount")} for _, t in df.iterrows()]
        row = _table(s, row, ["Trans Number", "Fund", "Dealer", "Net"], rows_, title=f"Step {name}: trades")
    s.column_dimensions["A"].width = 14

    # Commission pages
    mon = f"{sd:%b %Y}"
    for page, _ in [("Comms-Fees", ""), ("Broker A - Comms-Fees", ""), ("PLATFORM B -Comms-Fees", ""),
                    ("Broker C - Comms-Fees", ""), ("Broker D - Comms-Fees", "")]:
        c = wb.create_sheet(f"{page} ({mon})"[:31])
        for i, h in enumerate(comm.columns, 1):
            cell = c.cell(1, i, h)
            cell.font = BOLD
        for j, (rr, st) in enumerate(comm.pages.get(page, []), 2):
            for i, h in enumerate(comm.columns, 1):
                cell = c.cell(j, i, _v(rr.get(h)))
                cell.font = FONT
                if st == S.CREDIT_NOT_RECEIVED:
                    cell.fill = CNR_FILL
        c.freeze_panes = "A2"
    cs = wb["Summary"]
    r = cs.max_row + 2
    cs.cell(r, 1, "Commission pages (paste below the last row of the same sheet in the Broker Fee file)").font = BOLD
    for page, rows_ in comm.pages.items():
        r += 1
        cs.cell(r, 1, page).font = FONT
        dealer = round(sum(float(x.get("Dealer $") or 0) for x, _ in rows_), 2)
        fee = round(sum(float(x.get("Redemption Fee Amount") or 0) for x, _ in rows_), 2)
        cs.cell(r, 2, f"{len(rows_)} trade(s); Dealer $ {dealer:,.2f}; Redemption Fee {fee:,.2f}"
                      + ("; red = Credit Not Received" if any(st == S.CREDIT_NOT_RECEIVED for _, st in rows_) else "")).font = FONT
    for t in comm.skipped + comm.other:
        r += 1
        cs.cell(r, 2, t).font = Font(name="Arial", size=10, color="9C0006")

    # Bank Credits (Final)
    for cur, rows_ in credits_final.items():
        c = wb.create_sheet(f"Bank Credits (Final) - {cur}")
        c.cell(1, 1, ("Colours after the P&R is final: yellow = used up today (incl. late payment "
                      "received); orange = partly used, the rest is in the Outstanding Report; blue = whole credit is "
                      "an advance payment already in the Outstanding Report; white = not accounted for yet (fill it "
                      "in); grey = collection account.")).font = Font(name="Arial", size=9, italic=True)
        cols = ["Final Status", "Trans Number(s)", "Detail", "As of Date", "Amount", "Bank Reference", "Payer", "Text"]
        _table(c, 2, cols, rows_, widths={"Final Status": 26, "Detail": 60, "Payer": 40, "Text": 60,
                                         "Trans Number(s)": 24, "Bank Reference": 16})

    # Late payments
    write_late_sheet(wb, late)

    # Changes
    c = wb.create_sheet("Changes")
    rows_ = [{"Currency": a, "Section": b, "Action": x, "Bank ref / TR": y, "Amount": z, "Detail": w}
             for a, b, x, y, z, w in os_res.changes]
    _table(c, 1, ["Currency", "Section", "Action", "Bank ref / TR", "Amount", "Detail"], rows_,
           title="Outstanding Report – every row that changed and why",
           widths={"Section": 20, "Action": 46, "Bank ref / TR": 18, "Detail": 110})
    if os_res.candidates:
        r = c.max_row + 2
        _table(c, r, ["Currency", "Bank ref", "Amount", "Payer", "Possible trades"],
               [{"Currency": a, "Bank ref": b, "Amount": x, "Payer": y, "Possible trades": z}
                for a, b, x, y, z in os_res.candidates], title="Yellow rows – what the program found (pick one)")

    # module sheets with final statuses
    for name, cols, key, dealer in (("CPF Listing", ext_report.CPF_COLUMNS, "CPF/SRS", None),
                                    ("Platform A Breakdown", ext_report.BD_COLUMNS, "Breakdown", "Platform A"),
                                    ("Platform B Breakdown", ext_report.BD_COLUMNS, "Breakdown", "Platform B")):
        rows_ = views.get(key, [])
        if dealer:
            rows_ = [x for x in rows_ if x.get("Dealer") == dealer]
        ext_report._table(wb.create_sheet(name), rows_, cols, f"No {name.split()[0]} trade with today's SD")
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def write_late_sheet(wb, late: dict, title: str = "Late Payments"):
    if title in wb.sheetnames:
        del wb[title]
    ws = wb.create_sheet(title)
    rec = [dict(d) for d in late.get("received", [])]
    for d in rec:
        d["_fill"] = _fill({"matched": "yellow", "review": "green"}.get(d["Result"], None) or "white")
        d.pop("trs", None)
    row = _table(ws, 1, ["Result", "TR", "SD", "Fund", "Dealer", "Amount", "Bank Reference", "Received", "Action",
                         "Checks"], rec, title="Late payments received today",
                 widths={"TR": 18, "Dealer": 30, "Action": 60, "Checks": 120, "Bank Reference": 16})
    row = _table(ws, row, ["TR", "SD", "Fund", "Amount", "Days", "Comments", "Note"],
                 [dict(d) for d in late.get("waiting", [])],
                 title="Still waiting (Credits not received – late payments)", widths={"Comments": 60, "Note": 40})
    dn = late.get("dnr", {}) or {}
    for key, title, colour in (("paid", "Held-back redemptions paid today (Debit Not Realized → deleted)", "yellow"),
                               ("review", "Held-back redemptions – a debit may be the payment: check", "white"),
                               ("waiting", "Held-back redemptions still not paid", None)):
        rows_ = []
        for d in dn.get(key, []):
            x = {k: d.get(k) for k in ("TR", "SD", "Fund", "Currency", "Amount", "Bank Reference", "How")}
            if colour:
                x["_fill"] = _fill(colour)
            rows_.append(x)
        row = _table(ws, row, ["TR", "SD", "Fund", "Currency", "Amount", "Bank Reference", "How"], rows_, title=title,
                     widths={"How": 80})
    return ws


def add_late_to_result(path: Path, late: dict):
    """First run: Late Payments sheet + one line on the Summary."""
    dn = (late or {}).get("dnr", {}) or {}
    if not late or (not late.get("received") and not late.get("waiting") and not any(dn.values())):
        return
    wb = openpyxl.load_workbook(path)
    write_late_sheet(wb, late)
    ws = wb["Summary"]
    r = ws.max_row + 2
    rec = late.get("received", [])
    n_m = sum(1 for d in rec if d["Result"] == "matched")
    n_r = sum(1 for d in rec if d["Result"] == "review")
    ws.cell(r, 1, (f"Late payments received today: {n_m + n_r} ({n_r} to confirm – see the Late Payments sheet); "
                   f"still waiting: {len(late.get('waiting', []))}")).font = RED_FONT if n_r else BOLD
    if any(dn.values()):
        ws.cell(r + 1, 1, (f"Held-back redemptions (Debit Not Realized) paid today: {len(dn.get('paid', []))}; "
                           f"to check: {len(dn.get('review', []))} – see the Late Payments sheet")).font = \
            RED_FONT if dn.get("review") else BOLD
    wb.save(path)
