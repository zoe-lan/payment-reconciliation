"""
common.py — helpers shared by the new modules.

Working days here = Monday–Friday minus Singapore public holidays (bank working days). Fund holidays are only
used where a rule says so (TD tolerance for breakdown lines).
"""
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd

from ..text_utils import clean_spaces
from ..workdays import add_business_days, is_business_day

LOOKBACK_WORKING_DAYS = 10          # how far back to look for breakdowns / listings


def fmt(d) -> str:
    return f"{d:%d %b}" if d is not None and not pd.isna(d) else "(blank)"


def money(x) -> str:
    return f"{x:,.2f}"


def r2(x) -> float:
    return round(float(x), 2)


def to_date(v):
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    if isinstance(v, date) and not isinstance(v, pd.Timestamp):
        return v
    d = pd.to_datetime(v, errors="coerce", dayfirst=True)
    return None if pd.isna(d) else d.date()


def add_working_days(d: date, n: int, public: set) -> date:
    return add_business_days(d, n, public)


def minus_working_days(d: date, n: int, public: set) -> date:
    day = d
    while n > 0:
        day -= timedelta(days=1)
        if is_business_day(day, public):
            n -= 1
    return day


def next_working_day(d: date, public: set) -> date:
    day = d + timedelta(days=1)
    while not is_business_day(day, public):
        day += timedelta(days=1)
    return day


def all_fund_holidays_between(start: date, end: date, fund_days: set) -> bool:
    """True when every weekday from start (inclusive) to end (exclusive) is a holiday of the fund."""
    if start >= end:
        return False
    day = start
    while day < end:
        if day.weekday() < 5 and day not in fund_days:
            return False
        day += timedelta(days=1)
    return True


def keep_rows(df: pd.DataFrame, test) -> pd.DataFrame:
    """Rows of df where test(row) is true (keeps the columns even when nothing is left)."""
    if df is None or not len(df):
        return df.iloc[0:0] if df is not None else df
    return df[[bool(test(r)) for _, r in df.iterrows()]]


def compact(text) -> str:
    """Upper case without spaces (keeps punctuation, so "(CPF)" and "(SRS)" stay different)."""
    return re.sub(r"\s+", "", str(text or "")).upper()


def contains(field_text, keyword) -> bool:
    keyword = compact(keyword)
    return bool(keyword) and keyword in compact(field_text)


def norm_id(v) -> str:
    """Account numbers / ISIN compared without spaces, dashes or dots (e.g. 0120-051697-6-223 = 01200516976223)."""
    s = clean_spaces(v).upper()
    s = re.sub(r"\.0$", "", s)
    return re.sub(r"[^0-9A-Z]", "", s)


def tee_differences(tt: dict, want: dict) -> list:
    """
    The one standard for "found in the transaction extract": every field in `want` must equal
    the extract row. want keys: agent, account, isin, fund, currency, td, gross, net, dealer (dealer account; a set
    of accounts is accepted). Returns the list of differences (empty = found).
    """
    diffs = []
    checks = [("agent", "Registration Agent Code", "agent code", norm_id),
              ("account", "CPF Invt/SRS A/c No", "CPF/SRS account", norm_id),
              ("isin", "ISIN", "ISIN", norm_id),
              ("fund", "Fund", "fund", lambda v: clean_spaces(v).upper()),
              ("currency", "Currency", "currency", lambda v: clean_spaces(v).upper() or "SGD")]
    for key, col, name, f in checks:
        if key in want and want[key] is not None and f(want[key]) != f(tt.get(col)):
            diffs.append(f"{name} {clean_spaces(tt.get(col)) or '(blank)'} ≠ {clean_spaces(want[key]) or '(blank)'}")
    if "dealer" in want and want["dealer"] is not None:
        accts = want["dealer"] if isinstance(want["dealer"], (set, list, tuple)) else {want["dealer"]}
        if clean_spaces(tt.get("Dealer Account Number")).upper() not in {clean_spaces(a).upper() for a in accts}:
            diffs.append(f"dealer account {tt.get('Dealer Account Number')} ≠ {'/'.join(sorted(accts))}")
    if "td" in want and want["td"] is not None and tt.get("Trade Date") != want["td"]:
        diffs.append(f"TD {fmt(tt.get('Trade Date'))} ≠ {fmt(want['td'])}")
    for key, col, name in (("gross", "Gross Amount", "Gross"), ("net", "Net Amount", "Net")):
        if key in want and want[key] is not None:
            got = tt.get(col)
            if got is None or got != got or r2(got) != r2(want[key]):
                diffs.append(f"{name} {money(got) if got == got and got is not None else '(blank)'} ≠ {money(want[key])}")
    return diffs


def credit_amount_cnr(scheme: str, gross, net) -> tuple:
    """Amount to record in Credits not received: CPF OA → Gross, SRS / dealers → Net."""
    if str(scheme).upper().endswith("OA"):
        return r2(gross), "Gross"
    return r2(net if net is not None and net == net else gross), "Net"


@dataclass
class Check:
    """One check on one trade or payment: shown in the result and saved to the database."""
    item: str
    result: str                 # "pass" | "fail" | "review" | "skip"
    expected: str = ""
    actual: str = ""
    note: str = ""


@dataclass
class Outcome:
    """Collects hard failures, review items and notes, then decides the status (same priority as the engine)."""
    fails: list = field(default_factory=list)
    reviews: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    checks: list = field(default_factory=list)

    def add(self, item, ok, text, kind="fail", expected="", actual=""):
        self.checks.append(Check(item, "pass" if ok else kind, str(expected), str(actual), "" if ok else text))
        if not ok:
            (self.fails if kind == "fail" else self.reviews).append(text)


@dataclass
class ExtInputs:
    """Everything the new modules read for one SD."""
    sd: date
    run_date: date                       # the morning the SD is reconciled (next working day)
    credits: pd.DataFrame                # Bank Statement Detail Credits up to SD (prepared by the engine, collection-account transfers removed)
    outstanding: pd.DataFrame            # previous working day's "Debits not realized"
    outstanding_vd: date
    holidays: object                     # readers.Holidays
    funds: dict                          # Fund Matrix
    tee: object                          # tee.TeeStore
    listings: pd.DataFrame
    rejections: pd.DataFrame
    breakdowns: pd.DataFrame             # Platform A + Platform B lines
    mapping: object                      # mapping.NewModuleMapping
    files: dict = field(default_factory=dict)        # what was read (for the Summary / database)
    problems: list = field(default_factory=list)     # reading problems (shown on the Summary)
    used_refs: set = field(default_factory=set)      # bank refs the engine already used today (not offered again)
    earlier: object = None                           # earlier.EarlierResults: was a trade of an earlier SD reconciled?

    @property
    def public(self) -> set:
        return self.holidays.public


@dataclass
class ModuleResult:
    """Output of one module: per-trade results, group rows, a view sheet and the bank refs it used."""
    name: str
    trades: dict = field(default_factory=dict)       # {P&R row index: {result column: value}}
    checks: dict = field(default_factory=dict)       # {P&R row index: [Check, ...]}
    groups: list = field(default_factory=list)       # group rows (same columns as Subscription - Groups)
    view: list = field(default_factory=list)         # rows for the module's own sheet
    credits: dict = field(default_factory=dict)      # {bank ref: (status, [trans numbers], reason)}
    payments: dict = field(default_factory=dict)     # {bank ref: {"amount", "today", "today_status", "unconfirmed",
                                                     #   "later": [(trans, sd, amount)], "earlier": [...], "docs"}}
    held: dict = field(default_factory=dict)         # {bank ref: (name, [trans numbers], reason)} kept for a Name Mismatch
    problems: list = field(default_factory=list)     # notes for the Summary page (missing files, unknown names …)
    note: str = ""                                   # why the module could not check anything


def outstanding_rows(outstanding: pd.DataFrame, ref: str, currency: str = "SGD") -> pd.DataFrame:
    if outstanding is None or outstanding.empty or not ref:
        return pd.DataFrame()
    ref = clean_spaces(ref).upper()
    o = outstanding[(outstanding["Currency"] == currency)
                    & (outstanding["Transaction Nb"].map(lambda v: clean_spaces(v).upper()) == ref)]
    return o


def four_item_check(sd: date, outstanding_vd, outstanding: pd.DataFrame, ref: str, currency: str,
                    doc_ok: bool, doc_text: str, tee_ok: bool, tee_text: str,
                    remaining_expected, remaining_text: str) -> tuple:
    """
    Money arrived before SD. Returns (summary, problems, checks).
      ① the payment document has the trade        (doc_ok)
      ② the transaction extract confirms it       (tee_ok; SD from the earliest snapshot must equal today's SD)
      ③ the previous day's Outstanding still holds this bank ref
      ④ Outstanding balance for the ref = the payment's trades with SD on or after today
    """
    problems, checks = [], []
    checks.append(Check("① payment document", "pass" if doc_ok else "review", note="" if doc_ok else doc_text))
    if not doc_ok:
        problems.append(doc_text)
    checks.append(Check("② transaction extract", "pass" if tee_ok else "review", note="" if tee_ok else tee_text))
    if not tee_ok:
        problems.append(tee_text)
    rows = outstanding_rows(outstanding, ref, currency)
    vd = fmt(outstanding_vd) if outstanding_vd else "previous day"
    if rows.empty:
        checks.append(Check("③ previous Outstanding holds ref", "review", ref, "not found"))
        problems.append(f"bank ref {ref} is not in the previous day's Outstanding (VD {vd})")
        checks.append(Check("④ balance", "skip"))
    else:
        checks.append(Check("③ previous Outstanding holds ref", "pass", ref, ref))
        os_amount = r2(rows["Amount"].fillna(0).sum())
        if remaining_expected is None:
            checks.append(Check("④ balance", "review", "", money(os_amount), remaining_text))
            problems.append(remaining_text)
        elif r2(remaining_expected) != os_amount:
            checks.append(Check("④ balance", "review", money(remaining_expected), money(os_amount)))
            problems.append(f"Outstanding (VD {vd}) shows {money(os_amount)} left on {ref}, but the trades of this "
                            f"payment with SD on or after today add up to {money(remaining_expected)} ({remaining_text})")
        else:
            checks.append(Check("④ balance", "pass", money(remaining_expected), money(os_amount)))
    summary = (f"VD {vd}: four-item check passed (document, transaction extract, ref, balance {money(remaining_expected)})"
               if not problems else f"VD {vd}: " + "; ".join(problems))
    return summary, problems, checks
