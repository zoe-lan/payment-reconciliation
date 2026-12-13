"""
commission.py — commission trades to paste into the Broker Fee Accumulation file, and the month-to-date amounts
for the Outstanding Report.

Pages (same 42 columns as the file: P&R "Account #" … "Reversal Code Description"):
    Comms-Fees           CPF trades only (Registration Agent Code, Dealer % ≠ 0) + redemptions with a redemption fee
    Broker A / Platform B / Broker C / Broker D - Comms-Fees   BRA / PLB / BRC / BRD trades with Dealer % ≠ 0
Rejected trades are left out; Credit Not Received trades are pasted and shown red.
Month to date = the Broker Fee file of that trade-date month + today's rows it does not have yet (merged by
Trans Number). Two checks: trades the file is missing (from the transaction extract) and previous Outstanding
amount = file total.
"""
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import openpyxl

from .. import statuses as S
from ..text_utils import clean_spaces

PAGES = [("Comms-Fees", "CPF"), ("Broker A - Comms-Fees", "BRA"), ("PLATFORM B -Comms-Fees", "PLB"),
         ("Broker C - Comms-Fees", "BRC"), ("Broker D - Comms-Fees", "BRD")]
BROKER_PAGE = {"BRA": "Broker A - Comms-Fees", "PLB": "PLATFORM B -Comms-Fees", "BRC": "Broker C - Comms-Fees",
               "BRD": "Broker D - Comms-Fees"}
FILE_NAME = re.compile(r"Broker Fee Accumulation\s*-\s*([A-Za-z]{3})", re.I)
FIRST, LAST = "Account #", "Reversal Code Description"


def nonzero(v) -> bool:
    return clean_spaces(v) not in ("", "0.00 %", "0 %", "0", "0.00%", "None")


def tn(v) -> str:
    try:
        return str(int(float(v)))
    except (TypeError, ValueError):
        return clean_spaces(v)


def num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def page_of(row: dict) -> str:
    """Which page a P&R / file row belongs to ('' = not pasted)."""
    if clean_spaces(row.get("Trans Type Desc")).upper().startswith("REDEMPTION") or \
            clean_spaces(row.get("Trans Type Desc")).upper().startswith("EXCHANGE OUT"):
        return "Comms-Fees" if nonzero(row.get("Redemption Fee %")) else ""
    if not nonzero(row.get("Dealer %")):
        return ""
    if clean_spaces(row.get("Registration Agent Code")):
        return "Comms-Fees"
    return BROKER_PAGE.get(clean_spaces(row.get("Dealer Code")).upper(), "other")


def raw_rows(pr_sheet) -> tuple:
    """(columns, [{column: raw value, 'excel_row': n}]) of a P&R tab, from 'Account #' to 'Reversal Code Description'."""
    ws, hdr = getattr(pr_sheet, "worksheet", None), getattr(pr_sheet, "header_row", None)
    if ws is None:                                  # backtest: only the trades table is available
        df = pr_sheet.trades
        names = list(df.columns)
        names = names[names.index(FIRST): names.index(LAST) + 1]
        return names, [dict(r, excel_row=int(r.get("excel_row", 0) or 0)) for r in df.to_dict("records")]
    cols = [(c, name) for c, name in pr_sheet.headers]
    a = next(c for c, n in cols if n == FIRST)
    b = next(c for c, n in cols if n == LAST)
    names = [n for c, n in cols if a <= c <= b]
    out = []
    for r in pr_sheet.trades["excel_row"]:
        row = {n: ws.cell(int(r), c).value for c, n in cols if a <= c <= b}
        row["excel_row"] = int(r)
        out.append(row)
    return names, out


@dataclass
class FileMonth:
    path: Path
    month: tuple                                   # (year, month)
    pages: dict = field(default_factory=dict)      # {page: [row dict]}


def find_files(folder: Path, sd: date) -> dict:
    """{(year, month): Path} of the Broker Fee Accumulation files in the folder (the newest file per month)."""
    out = {}
    if folder is None or not Path(folder).exists():
        return out
    for p in sorted(Path(folder).rglob("*.xls*"), key=lambda x: x.stat().st_mtime):
        if p.name.startswith("~$"):
            continue
        m = FILE_NAME.search(p.name)
        if not m:
            continue
        mon = datetime.strptime(m.group(1).title(), "%b").month
        year = sd.year if mon <= sd.month else sd.year - 1
        out[(year, mon)] = p
    return out


def read_file(path: Path, month: tuple) -> FileMonth:
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    f = FileMonth(path, month)
    for ws in wb.worksheets:
        title = ws.title.strip().upper()
        key = next((k for k, _ in PAGES if title.startswith(k.upper().split(" (")[0])), None)
        if key is None and title.startswith("COMMS-FEES"):
            key = "Comms-Fees"
        if key is None:
            continue
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            continue
        hdr = [clean_spaces(h) for h in rows[0]]
        if "Trans Number" not in hdr:
            continue
        i = hdr.index("Trans Number")
        f.pages[key] = [dict(zip(hdr, r)) for r in rows[1:] if r and r[i] not in (None, "")]
    return f


@dataclass
class CommissionResult:
    columns: list = field(default_factory=list)
    pages: dict = field(default_factory=dict)            # {page: [(row, final status)]}
    skipped: list = field(default_factory=list)          # rejected trades
    other: list = field(default_factory=list)            # commission > 0 but not CPF / the four brokers
    mtd: dict = field(default_factory=dict)              # {(year, month): {"broker", "rfee"}}
    files: dict = field(default_factory=dict)            # {(year, month): path}
    missing: list = field(default_factory=list)          # (page, trans, fund, TD, SD) the file does not have
    notes: list = field(default_factory=list)


def _tee_view(tee):
    """Live (not reversed) rows of the extract with the SD of the earliest snapshot, plus reversal rows."""
    if tee is None or not len(tee.latest):
        return None
    v = tee.latest.copy()
    v["SD first"] = tee.first["Settlement Date"].reindex(v.index)
    return v


def build(sd: date, pr_sub, pr_red, final_sub: dict, final_red: dict, folder: Path, tee, prev_amounts: dict,
          simulate: bool = False) -> CommissionResult:
    """
    final_sub / final_red: {trans number (str): final status}. prev_amounts: {(year, month): {"broker", "rfee"}}
    from the previous Outstanding Report.
    """
    res = CommissionResult()
    cols, sub_rows = raw_rows(pr_sub)
    _, red_rows = raw_rows(pr_red)
    res.columns = cols
    res.pages = {k: [] for k, _ in PAGES}
    today = []
    for rows, final in ((sub_rows, final_sub), (red_rows, final_red)):
        for r in rows:
            page = page_of(r)
            if not page:
                continue
            st = final.get(tn(r.get("Trans Number")), "")
            if st == S.REJECTED:
                res.skipped.append(f"{tn(r.get('Trans Number'))} {r.get('Fund')} – Rejected, not pasted")
                continue
            if page == "other":
                res.other.append(f"{tn(r.get('Trans Number'))} {r.get('Dealer Code')} {r.get('Dealer Name')} "
                                 f"Dealer % {r.get('Dealer %')} – not CPF and not Broker A / Platform B / Broker C / Broker D")
                continue
            res.pages[page].append((r, st))
            today.append((page, r))
    # month to date from the files
    res.files = find_files(folder, sd)
    months = {(sd.year, sd.month)}
    prev = (sd.year - 1, 12) if sd.month == 1 else (sd.year, sd.month - 1)
    months.add(prev)
    for page, r in today:
        td = _date(r.get("Trade Date"))
        if td:
            months.add((td.year, td.month))
    files = {m: read_file(p, m) for m, p in res.files.items() if m in months}
    for m in sorted(months):
        f = files.get(m)
        main = {tn(r.get("Trans Number")): r for r in (f.pages.get("Comms-Fees", []) if f else [])}
        if simulate:          # backtest: History keeps only the month-end file → use the rows settled before today
            main = {k: r for k, r in main.items() if (_date(r.get("Settlement Date")) or sd) < sd}
        before = [r for r in main.values() if (_date(r.get("Settlement Date")) or sd) < sd]   # rows up to yesterday
        file_broker = round(sum(num(r.get("Dealer $")) for r in before if clean_spaces(r.get("Registration Agent Code"))), 2)
        file_rfee = round(abs(sum(num(r.get("Redemption Fee Amount")) for r in before)), 2)
        added = {}
        for page, r in today:
            td = _date(r.get("Trade Date"))
            if page == "Comms-Fees" and td and (td.year, td.month) == m and tn(r.get("Trans Number")) not in main:
                added[tn(r.get("Trans Number"))] = r
        if f is None and not added:
            continue
        add_broker = sum(num(r.get("Dealer $")) for r in added.values() if clean_spaces(r.get("Registration Agent Code")))
        add_fee = sum(num(r.get("Redemption Fee Amount")) for r in added.values())
        label = f"{date(m[0], m[1], 1):%b %Y}"
        p = prev_amounts.get(m)
        if f is None and p is not None:
            # no file for a month the report already has: previous Outstanding amount + today's trades (flagged)
            broker = round(p.get("broker", 0.0) + add_broker, 2)
            rfee = round(p.get("rfee", 0.0) + abs(add_fee), 2)
            res.notes.append(f"{label}: no Broker Fee Accumulation file – previous Outstanding amount + today's trades used")
        else:
            broker = round(sum(num(r.get("Dealer $")) for r in main.values() if clean_spaces(r.get("Registration Agent Code")))
                           + add_broker, 2)
            rfee = round(abs(sum(num(r.get("Redemption Fee Amount")) for r in main.values()) + add_fee), 2)
            if f is None:
                res.notes.append(f"{label}: no Broker Fee Accumulation file in the folder – only today's trades counted")
        res.mtd[m] = {"broker": broker, "rfee": rfee, "rows": len(main) + len(added)}
        if f is not None and p is not None:
            for kind, have in (("broker", file_broker), ("rfee", file_rfee)):
                if p.get(kind) is not None and abs(p[kind] - have) > 0.005:
                    res.notes.append(f"{label} {'commission' if kind == 'broker' else 'redemption fee'}: file total "
                                     f"(SD before today) {have:,.2f} ≠ previous Outstanding {p[kind]:,.2f} – check")
        if not simulate:
            _missing(res, sd, m, f, tee)
    return res


def _date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _missing(res: CommissionResult, sd: date, m: tuple, f, tee):
    """Trades with commission (extract, SD before today, TD in month m) that the file does not have."""
    v = _tee_view(tee)
    if v is None or f is None:
        return
    start = date(m[0], m[1], 1)
    tds = v["Trade Date"].dropna()
    if not len(tds) or tds.min() > start:
        res.notes.append(f"{start:%b %Y}: the transaction extract starts on {tds.min():%d %b} – missing-paste check "
                         f"covers trades from that date only" if len(tds) else "no extract rows")
    have = {page: {tn(r.get("Trans Number")) for r in rows} for page, rows in f.pages.items()}
    reversed_ = set(tee.reversals.index) if len(tee.reversals) else set()
    for t_no, r in v.iterrows():
        if t_no in reversed_:
            continue
        td, s = r["Trade Date"], r["SD first"] if r["SD first"] == r["SD first"] else r["Settlement Date"]
        if td is None or (td.year, td.month) != m or s is None or not s < sd:
            continue
        row = {"Trans Type Desc": r["Trans Type Desc"], "Dealer %": r.get("Dealer %"),
               "Redemption Fee %": r.get("Redemption Fee %"), "Registration Agent Code": r["Registration Agent Code"],
               "Dealer Code": r.get("Dealer Code")}
        page = page_of(row)
        if not page or page == "other":
            continue
        if str(t_no) not in have.get(page, set()):
            res.missing.append((page, str(t_no), r["Fund"], td, s))
