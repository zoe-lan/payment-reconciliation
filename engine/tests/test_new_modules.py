"""
test_new_modules.py — rule tests for the new modules, built on small made-up data so they run
anywhere (no company files needed). Cases follow the UAT list in .

Run:  python3 tests/test_new_modules.py        (or: python3 -m pytest tests/test_new_modules.py)
"""
import sqlite3
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from recon import statuses as S                                     # noqa: E402
from recon.ext import agent_bank, breakdown                        # noqa: E402
from recon.ext.apply import _credit_colour                         # noqa: E402
from recon.ext.common import (ExtInputs, credit_amount_cnr, four_item_check, tee_differences)  # noqa: E402
from recon.ext.earlier import EarlierResults                       # noqa: E402
from recon.ext.mapping import read_new_mapping, fund_key          # noqa: E402
from recon.ext.platform_c import PlatformCChecks                    # noqa: E402
from recon.ext.sources import LISTING_ROW, _Cache, parse_listing_pages   # noqa: E402
from recon.ext.tee import KEEP, TeeStore                           # noqa: E402
from recon.readers import Holidays                                 # noqa: E402

D = date
PUBLIC = {D(2026, 10, 1)}           # pretend 1 Oct is a public holiday in a few tests
FUNDS = {"NWPC": {"name": "Northwind Pacific Equity Fund", "sub_cycle": "T+4", "isins": []},
         "NWIF": {"name": "Northwind Indonesia Equity Fund", "sub_cycle": "T+4", "isins": []},
         "NWCO": {"name": "Northwind All China Sustainable Equity Fund", "sub_cycle": "T+4", "isins": []},
         "NWTF": {"name": "Northwind Thailand Equity Fund", "sub_cycle": "T+4", "isins": []}}
FUND_NAMES = {"NWPC": "Northwind Pacific Equity Fund", "NWIF": "Northwind Indonesia Equity Fund",
              "NWCO": "Northwind All China Sustainable Equity Fund", "NWTF": "Northwind Thailand Equity Fund"}


# ------------------------------------------------------------------ builders
def tee_rows(rows):
    """rows: dicts with Trans Number, Fund, TD, SD, Gross, Net, Dealer, RAC, Reversed (optional)."""
    out = []
    for r in rows:
        x = {c: None for c in KEEP}
        x.update({"Trans Number": r["tn"], "Trans Type Desc": "PURCHASE", "Dealer Account Number": r.get("dealer", ""),
                  "Registration Agent Code": r.get("rac", ""), "CPF Invt/SRS A/c No": r.get("acct", "ACC-1"),
                  "ISIN": r.get("isin", "SG0000000001"), "Account #": "1000001",
                  "Fund": r["fund"], "Fund Name": FUND_NAMES[r["fund"]],
                  "Currency": "SGD", "Trade Date": r["td"], "Settlement Date": r["sd"],
                  "Gross Amount": r.get("gross", r.get("net")), "Net Amount": r.get("net", r.get("gross")),
                  "Reversal Code Description": r.get("rev", "")})
        x["Reversed"] = bool(x["Reversal Code Description"])
        out.append(x)
    return pd.DataFrame(out)


def store(*snaps, until=None):
    return TeeStore([(datetime.strptime(ts, "%Y-%m-%d %H:%M"), tee_rows(rows), Path(ts)) for ts, rows in snaps],
                    until=until)


def credit(ref, day, amount, payer, text_extra=""):
    text = f"ORG={payer}\n{text_extra}"
    if payer == ALD:
        text += "\nOGB=ALD BANK LTD"
    return {"Bank Reference": ref, "As of Date": day, "Amount": amount, "Currency": "SGD", "Text": text,
            "Payer": payer, "OGB": "", "Collection": False}


def listing(code, td, vpd, txn, amount, fund="Northwind Pacific Equity Fund/SGD Class", acct="ACC-1"):
    scheme = "SRS" if code.endswith("SRS") else "OA"
    return {"Agent Code": code, "Bank": code[:-len(scheme)], "Scheme": scheme,
            "TD": td, "VPD": vpd, "VPD Problem": "", "Fund": fund, "ISIN": "SG0000000001", "TXN": txn,
            "Amount": amount, "Account": acct, "File": "test.pdf", "Page": 1, "Resubmitted": False}


def pr(rows):
    base = {"Registration Agent Code": "", "Dealer Account Number": "", "Account Name": "", "Currency": "SGD",
            "Status": None, "Reason": None}
    out = []
    for r in rows:
        x = dict(base)
        x.update({"Trans Number": r["tn"], "Fund": r["fund"], "Trade Date": r["td"], "Settlement Date": r["sd"],
                  "Gross Amount": r.get("gross", r.get("net")), "Net Amount": r.get("net", r.get("gross")),
                  "Registration Agent Code": r.get("rac", ""), "Dealer Account Number": r.get("dealer", ""),
                  "CPF Invt/SRS A/c No": r.get("acct", "ACC-1"), "ISIN": "SG0000000001"})
        x["Status"] = S.MANUAL_CPF if x["Registration Agent Code"] else S.MANUAL_BREAKDOWN
        out.append(x)
    return pd.DataFrame(out)


def inputs(sd, tee, credits=(), outstanding=None, listings=(), rejections=(), breakdowns=None, vd=None):
    os_cols = ["Currency", "Fund", "Transaction Nb", "TD", "SD", "Amount", "Post Date", "Description"]
    return ExtInputs(
        sd=sd, run_date=sd, credits=pd.DataFrame(list(credits), columns=["Bank Reference", "As of Date", "Amount",
                                                                          "Currency", "Text", "Payer", "OGB", "Collection"]),
        outstanding=pd.DataFrame(outstanding or [], columns=os_cols), outstanding_vd=vd,
        holidays=Holidays(by_fund={}, public=set(PUBLIC)), funds=FUNDS, tee=tee,
        listings=pd.DataFrame(list(listings)), rejections=pd.DataFrame(list(rejections), columns=["TXN", "TD", "Gross", "Reason", "File"]),
        breakdowns=breakdowns if breakdowns is not None else pd.DataFrame(), mapping=read_new_mapping(None))


ALD = "RETAIL CPF SRS OPS"
SRS_OBI = "OBI=BEING PAYMENT (SRS)"
BRCH_TEXT = "OGB=BIRCH BANKING CORPORATION CORPORATION\nOBI=BRCH SRS APPLICATION"


# ------------------------------------------------------------------ transaction extract
def test_tee_sd_from_first_snapshot():
    """UAT-19: later snapshots show the arrival date as SD; the first snapshot keeps the real SD (option B)."""
    t = store(("2026-10-02 04:00", [dict(tn=2660974, fund="NWPC", td=D(2026, 9, 30), sd=D(2026, 10, 6), gross=1000)]),
              ("2026-10-06 04:00", [dict(tn=2660974, fund="NWPC", td=D(2026, 9, 30), sd=D(2026, 10, 5), gross=1000)]))
    row = t.trade(2660974)
    assert row["Settlement Date"] == D(2026, 10, 5)            # latest snapshot
    assert row["SD (first snapshot)"] == D(2026, 10, 6)        # option B


def test_tee_only_snapshots_up_to_run_date():
    t = store(("2026-10-02 04:00", [dict(tn=1, fund="NWPC", td=D(2026, 9, 30), sd=D(2026, 10, 6), gross=1)]),
              ("2026-10-09 04:00", [dict(tn=2, fund="NWPC", td=D(2026, 10, 7), sd=D(2026, 10, 13), gross=1)]),
              until=D(2026, 10, 5))
    assert t.trade(1) is not None and t.trade(2) is None


def test_tee_reversal():
    t = store(("2026-10-05 04:00", [dict(tn=5, fund="NWPC", td=D(2026, 10, 2), sd=D(2026, 10, 8), gross=1000),
                                    dict(tn=5, fund="NWPC", td=D(2026, 10, 2), sd=D(2026, 10, 8), gross=-1000,
                                         rev="Insufficient funds")]))
    assert t.reversal(5) == "Insufficient funds"
    assert t.purchases().empty                                 # reversed trades are not offered to breakdown lines


# ------------------------------------------------------------------ four-item check
def test_four_item_check():
    os_ = pd.DataFrame([{"Currency": "SGD", "Fund": "Multiple", "Transaction Nb": "REF1", "TD": None, "SD": None,
                         "Amount": 12871.65, "Post Date": None, "Description": ""}])
    _, problems, _ = four_item_check(D(2026, 11, 13), D(2026, 11, 12), os_, "REF1", "SGD", True, "", True, "",
                                     12871.65, "")
    assert problems == []
    _, problems, _ = four_item_check(D(2026, 11, 13), D(2026, 11, 12), os_, "REF1", "SGD", True, "", True, "",
                                     12000.00, "")
    assert len(problems) == 1 and "12,871.65" in problems[0]
    _, problems, _ = four_item_check(D(2026, 11, 13), D(2026, 11, 12), os_, "REF2", "SGD", True, "", True, "",
                                     1.0, "")
    assert "not in the previous day's Outstanding" in problems[0]


# ------------------------------------------------------------------ agent banks
TD, SD = D(2026, 11, 6), D(2026, 11, 12)          # TD Fri 6 Nov → fax 10 Nov → pays 11 Nov (TD + 3), SD 12 Nov


def _agent_case(listing_rows, credits, trades, rejections=(), outstanding=None, tee_extra=(), sd=SD):
    tee_list = [dict(tn=r["TXN"], fund="NWPC", td=r["TD"], sd=r["VPD"], gross=r["Amount"], rac=r["Agent Code"],
                     acct=r["Account"]) for r in listing_rows] + list(tee_extra)
    X = inputs(sd, store(("2026-11-09 04:00", tee_list)), credits=credits, outstanding=outstanding,
               listings=listing_rows, rejections=rejections, vd=D(2026, 11, 11))
    return agent_bank.run(pr(trades), X)


def test_agent_bank_paid_before_sd_four_item():
    """UAT-05: four trades, one payment the day before SD; Outstanding still holds it → Reconciled."""
    L = [listing("ALDSRS", TD, SD, 100 + i, a) for i, a in enumerate([10000, 500, 1500, 1000])]
    T = [dict(tn=100 + i, fund="NWPC", td=TD, sd=SD, gross=a, net=a, rac="ALDSRS") for i, a in enumerate([10000, 500, 1500, 1000])]
    os_ = [{"Currency": "SGD", "Fund": "Multiple", "Transaction Nb": "6212316D0W77", "TD": TD, "SD": SD, "Amount": 13000.0}]
    r = _agent_case(L, [credit("6212316D0W77", D(2026, 11, 11), 13000.0, ALD, SRS_OBI)], T, outstanding=os_)
    assert all(v["Status"] == S.RECONCILED and v["Remarks (Net amount)"] == "6212316D0W77" for v in r.trades.values())


def test_agent_bank_outstanding_balance_differs():
    L = [listing("ALDSRS", TD, SD, 100, 1000)]
    T = [dict(tn=100, fund="NWPC", td=TD, sd=SD, gross=1000, rac="ALDSRS")]
    os_ = [{"Currency": "SGD", "Fund": "NWPC", "Transaction Nb": "R1", "TD": TD, "SD": SD, "Amount": 900.0}]
    r = _agent_case(L, [credit("R1", D(2026, 11, 11), 1000.0, ALD, SRS_OBI)], T, outstanding=os_)
    assert r.trades[0]["Status"] == S.PENDING_REVIEW and r.trades[0]["Remarks (Net amount)"] == "R1"


def test_agent_bank_rejection_pdf_and_tee():
    """UAT-06 / UAT-07: rejected by advice PDF, or only by a reversal row in the extract → Remarks 'Rejection'."""
    sd = D(2026, 11, 11)                       # T+3 fund: SD = payment day (TD + 3)
    L = [listing("ALDSRS", TD, sd, 100, 1000), listing("ALDSRS", TD, sd, 101, 2000), listing("ALDSRS", TD, sd, 102, 500)]
    T = [dict(tn=t, fund="NWPC", td=TD, sd=sd, gross=a, rac="ALDSRS") for t, a in ((100, 1000), (101, 2000), (102, 500))]
    rev = [dict(tn=102, fund="NWPC", td=TD, sd=sd, gross=-500, rac="ALDSRS", rev="Insufficient funds")]
    r = _agent_case(L, [credit("R1", sd, 2000.0, ALD, SRS_OBI)], T,
                    rejections=[{"TXN": 100, "TD": TD, "Gross": 1000, "Reason": "Insufficient funds", "File": "x"}],
                    tee_extra=rev, sd=sd)
    assert r.trades[0]["Remarks (Net amount)"] == S.REJECTION_REMARK and r.trades[0]["Status"] == S.REJECTED
    assert r.trades[2]["Remarks (Net amount)"] == S.REJECTION_REMARK
    assert r.trades[1]["Status"] == S.RECONCILED and r.trades[1]["Remarks (Net amount)"] == "R1"   # 2000 = listing − rejected


def test_agent_bank_listing_amount_differs():
    """UAT-27 family: listing disagrees with P&R → Unmatched, Listing Not Found (no ref in Remarks)."""
    L = [listing("ALDSRS", TD, SD, 100, 1000)]
    T = [dict(tn=100, fund="NWPC", td=TD, sd=SD, gross=1001, rac="ALDSRS")]
    r = _agent_case(L, [credit("R1", D(2026, 11, 11), 1000.0, ALD, SRS_OBI)], T)
    assert r.trades[0]["Status"] == S.UNMATCHED and r.trades[0]["Reason"].startswith(S.LISTING_NOT_FOUND + ":")
    assert not r.trades[0]["Remarks (Net amount)"]


def test_agent_bank_listing_account_differs():
    """UAT-27: listing account ≠ P&R account → Unmatched, Listing Not Found, Reason names the account."""
    L = [listing("ALDSRS", TD, SD, 100, 1000, acct="ACC-2")]
    T = [dict(tn=100, fund="NWPC", td=TD, sd=SD, gross=1000, rac="ALDSRS", acct="ACC-1")]
    r = _agent_case(L, [credit("R1", D(2026, 11, 11), 1000.0, ALD, SRS_OBI)], T)
    assert r.trades[0]["Status"] == S.UNMATCHED and "account" in r.trades[0]["Reason"]


def test_agent_bank_money_not_on_td_plus_3():
    """UAT-28: the right amount arrives on TD + 4 (not a resubmission) → not a candidate, Amount Not Found."""
    L = [listing("ALDSRS", TD, SD, 100, 1000)]
    T = [dict(tn=100, fund="NWPC", td=TD, sd=SD, gross=1000, rac="ALDSRS")]
    r = _agent_case(L, [credit("R1", SD, 1000.0, ALD, SRS_OBI)], T)
    assert r.trades[0]["Reason"].startswith(S.AMOUNT_NOT_FOUND + ":") and "R1" in r.trades[0]["Suggested Bank Ref"]


def test_agent_bank_no_listing_files():
    """UAT-29: no listing PDF at all → Unmatched, Listing Not Found (no longer Manual)."""
    X = inputs(SD, store(("2026-11-09 04:00", [dict(tn=100, fund="NWPC", td=TD, sd=SD, gross=1000, rac="ALDSRS")])))
    r = agent_bank.run(pr([dict(tn=100, fund="NWPC", td=TD, sd=SD, gross=1000, rac="ALDSRS")]), X)
    assert r.trades[0]["Status"] == S.UNMATCHED and r.trades[0]["Reason"].startswith(S.LISTING_NOT_FOUND + ":")


def test_agent_bank_value_payment_date_differs():
    """UAT-11: listing Value Payment Date ≠ P&R SD → Pending Review."""
    L = [listing("ALDSRS", TD, D(2026, 11, 13), 100, 1000)]
    T = [dict(tn=100, fund="NWPC", td=TD, sd=SD, gross=1000, rac="ALDSRS")]
    r = _agent_case(L, [credit("R1", D(2026, 11, 11), 1000.0, ALD, SRS_OBI)], T,
                    outstanding=[{"Currency": "SGD", "Fund": "NWPC", "Transaction Nb": "R1", "TD": TD, "SD": SD,
                                  "Amount": 1000.0}])
    assert r.trades[0]["Status"] == S.PENDING_REVIEW


def test_agent_bank_vpd_unreadable():
    """UAT-32 (rule): Value Payment Date unreadable → only that item is Pending Review, the money is still found."""
    L = [dict(listing("ALDSRS", TD, None, 100, 1000), **{"VPD Problem": "Value Payment Date unreadable – see x.pdf page 1"})]
    T = [dict(tn=100, fund="NWPC", td=TD, sd=SD, gross=1000, rac="ALDSRS")]
    tee_list = [dict(tn=100, fund="NWPC", td=TD, sd=SD, gross=1000, rac="ALDSRS")]
    X = inputs(SD, store(("2026-11-09 04:00", tee_list)), credits=[credit("R1", D(2026, 11, 11), 1000.0, ALD, SRS_OBI)],
               listings=L, vd=D(2026, 11, 11),
               outstanding=[{"Currency": "SGD", "Fund": "NWPC", "Transaction Nb": "R1", "TD": TD, "SD": SD, "Amount": 1000.0}])
    r = agent_bank.run(pr(T), X)
    assert r.trades[0]["Status"] == S.PENDING_REVIEW and r.trades[0]["Remarks (Net amount)"] == "R1"
    assert "unreadable" in r.trades[0]["Reason"]


def test_agent_bank_listing_not_found():
    L = [listing("ALDSRS", TD, SD, 100, 1000)]
    T = [dict(tn=999, fund="NWPC", td=TD, sd=SD, gross=50, rac="ALDSRS")]
    r = _agent_case(L, [], T)
    assert r.trades[0]["Reason"].startswith(S.LISTING_NOT_FOUND + ":")


def test_agent_bank_short_by_one_trade_then_resubmitted():
    """UAT-08: bank pays one trade less; that trade comes later together with the next listing → all Pending Review."""
    td2, sd2 = D(2026, 11, 9), D(2026, 11, 13)
    L = [listing("ALDSRS", TD, SD, 100, 5000), listing("ALDSRS", TD, SD, 101, 15300),
         listing("ALDSRS", td2, sd2, 200, 11650.25)]
    T = [dict(tn=100, fund="NWPC", td=TD, sd=SD, gross=5000, rac="ALDSRS"),
         dict(tn=101, fund="NWPC", td=TD, sd=SD, gross=15300, rac="ALDSRS")]
    C = [credit("R1", D(2026, 11, 11), 5000.0, ALD, SRS_OBI), credit("R2", SD, 26950.25, ALD, SRS_OBI)]
    os_ = [{"Currency": "SGD", "Fund": "NWPC", "Transaction Nb": "R1", "TD": TD, "SD": SD, "Amount": 5000.0}]
    r = _agent_case(L, C, T, outstanding=os_)
    assert r.trades[0]["Status"] == S.PENDING_REVIEW and r.trades[0]["Remarks (Net amount)"] == "R1"
    assert r.trades[1]["Status"] == S.PENDING_REVIEW and r.trades[1]["Remarks (Net amount)"] == "R2"


def test_agent_bank_short_trade_not_paid_by_sd():
    L = [listing("ALDSRS", TD, SD, 100, 5000), listing("ALDSRS", TD, SD, 101, 15300)]
    T = [dict(tn=101, fund="NWPC", td=TD, sd=SD, gross=15300, rac="ALDSRS")]
    r = _agent_case(L, [credit("R1", D(2026, 11, 11), 5000.0, ALD, SRS_OBI)], T)
    assert r.trades[0]["Status"] == S.CREDIT_NOT_RECEIVED and not r.trades[0]["Remarks (Net amount)"]
    assert "15,300.00 (Net)" in r.trades[0]["Reason"]        # SRS → Net (here Net = Gross in the test data)


def test_agent_bank_two_equal_credits():
    """UAT-09: BRCH OA and SRS credits look the same → Multiple Matches."""
    L = [listing("BRCHOA", TD, SD, 100, 1000), listing("BRCHSRS", TD, SD, 101, 1000)]
    T = [dict(tn=100, fund="NWPC", td=TD, sd=SD, gross=1000, rac="BRCHOA")]
    C = [credit("R1", D(2026, 11, 11), 1000.0, "BRCH BANK - CPF / SRS OPS 529680", BRCH_TEXT),
         credit("R2", D(2026, 11, 11), 1000.0, "BIRCH BANKING CORPORATION CORPORATION 529680", BRCH_TEXT)]
    r = _agent_case(L, C, T)
    assert r.trades[0]["Reason"].startswith(S.MULTIPLE_MATCHES + ":")


def test_agent_bank_payment_short_not_one_trade():
    L = [listing("ALDSRS", TD, SD, 100, 200), listing("ALDSRS", TD, SD, 101, 200), listing("ALDSRS", TD, SD, 102, 350)]
    T = [dict(tn=102, fund="NWPC", td=TD, sd=SD, gross=350, rac="ALDSRS")]
    r = _agent_case(L, [credit("R1", D(2026, 11, 11), 350.0, ALD, SRS_OBI)], T)
    assert r.trades[0]["Reason"].startswith(S.AGENT_BANK_PAYMENT_SHORT + ":")


def test_agent_bank_no_payment_on_td_plus_3():
    """TD + 3 (11 Nov) is before SD and nothing arrived → Unmatched Amount Not Found, not Credit Not Received
."""
    L = [listing("ALDOA", TD, SD, 100, 1000)]
    T = [dict(tn=100, fund="NWPC", td=TD, sd=SD, gross=1000, net=990, rac="ALDOA")]
    r = _agent_case(L, [], T)
    assert r.trades[0]["Status"] == S.UNMATCHED and r.trades[0]["Reason"].startswith(S.AMOUNT_NOT_FOUND + ":")


def test_agent_bank_due_after_sd():
    """UAT-10: listing TD + 3 is after SD (TD 10 Nov → pays 13 Nov, SD 12 Nov), nothing by SD → Credit Not Received
    (OA: Gross)."""
    td = D(2026, 11, 10)
    L = [listing("ALDOA", td, SD, 100, 1000)]
    T = [dict(tn=100, fund="NWPC", td=td, sd=SD, gross=1000, net=990, rac="ALDOA")]
    r = _agent_case(L, [], T)
    assert r.trades[0]["Status"] == S.CREDIT_NOT_RECEIVED and "1,000.00 (Gross)" in r.trades[0]["Reason"]


def test_agent_bank_due_after_sd_but_money_already_here():
    """TD + 3 after SD, but the same amount from the bank arrived by SD → not Credit Not Received: Amount Not Found,
    the credit shown in Suggested Bank Ref."""
    td = D(2026, 11, 10)
    L = [listing("ALDOA", td, SD, 100, 1000)]
    T = [dict(tn=100, fund="NWPC", td=td, sd=SD, gross=1000, rac="ALDOA")]
    r = _agent_case(L, [credit("R1", SD, 1000.0, ALD, "OBI=PAYMENT (CPF)")], T)
    v = r.trades[0]
    assert v["Status"] == S.UNMATCHED and v["Reason"].startswith(S.AMOUNT_NOT_FOUND + ":") and v["Suggested Bank Ref"] == "R1"


def test_agent_bank_payer_keywords():
    """ALD payer = ORG + OGB + OBI: a credit of the right amount on TD + 3 without the OGB line → Name Mismatch,
    Remarks blank, the ref in Suggested Bank Ref and the Reason, kept for this listing."""
    L = [listing("ALDSRS", TD, SD, 100, 1000)]
    T = [dict(tn=100, fund="NWPC", td=TD, sd=SD, gross=1000, rac="ALDSRS")]
    c = credit("R1", D(2026, 11, 11), 1000.0, ALD, SRS_OBI)
    c["Text"] = c["Text"].replace("OGB=ALD BANK LTD", "")
    r = _agent_case(L, [c], T)
    v = r.trades[0]
    assert v["Status"] == S.NAME_MISMATCH and not v["Remarks (Net amount)"] and v["Suggested Bank Ref"] == "R1"
    assert "OGB" in v["Reason"] and "R1" in v["Reason"] and "R1" in r.held and not r.payments


def test_agent_bank_colour_payments():
    """UAT-33 (agent bank): money of today for tomorrow's SD → advance payment (white), today's → used."""
    td2 = D(2026, 11, 9)                     # TD + 3 = 12 Nov = today; trades SD 13 Nov
    L = [listing("ALDOA", td2, D(2026, 11, 13), 300, 25000)]
    X = inputs(SD, store(("2026-11-10 04:00", [dict(tn=300, fund="NWPC", td=td2, sd=D(2026, 11, 13), gross=25000,
                                                     rac="ALDOA")])),
               credits=[credit("R9", SD, 25000.0, ALD, "OBI=PAYMENT (CPF)")], listings=L)
    r = agent_bank.run(pr([dict(tn=999, fund="NWPC", td=TD, sd=SD, gross=1, rac="ALDOA")]), X)
    colour, prefix, detail = _credit_colour(r.payments["R9"])
    assert colour == "white" and prefix == "Advance payment" and "25,000.00" in detail


# ------------------------------------------------------------------ breakdowns
def bd_line(dealer, pay, doc, n, td, fund_name, net, method="", total=None):
    return {"Dealer": dealer, "Pay Date": pay, "Document": doc, "Line": n, "TD": td, "Breakdown SD": None,
            "Fund Name": fund_name, "Payment Method": method, "Currency": "SGD", "Gross": net, "Commission": 0.0,
            "Net": net, "Total Row": total}


PLATFORM_A = "PLATFORM A FINANCIAL PTE LTD"
SCB = "OGB= HARBOUR TRUST BANK"


def _platform_a_credit(ref, day, amount):
    c = credit(ref, day, amount, PLATFORM_A)
    c["Text"] = f"ORG={PLATFORM_A}\n{SCB}"
    return c


def test_breakdown_paid_on_sd():
    pay = D(2026, 11, 13)
    lines = pd.DataFrame([bd_line("Platform A", pay, "Nov / 13 Nov", 1, D(2026, 11, 9), "Northwind Pacific Equity SGD", 300.0, "Cash"),
                          bd_line("Platform A", pay, "Nov / 13 Nov", 2, D(2026, 11, 9), "Northwind Indonesia Equity SGD", 700.0, "Non-Cash")])
    tee = store(("2026-11-10 04:00", [dict(tn=1, fund="NWPC", td=D(2026, 11, 9), sd=pay, net=300.0, dealer="PLA0000004"),
                                      dict(tn=2, fund="NWIF", td=D(2026, 11, 9), sd=pay, net=700.0, dealer="PLA0000003")]))
    X = inputs(pay, tee, credits=[_platform_a_credit("C1", pay, 1000.0)], breakdowns=lines)
    r = breakdown.run(pr([dict(tn=1, fund="NWPC", td=D(2026, 11, 9), sd=pay, net=300.0, dealer="PLA0000004"),
                          dict(tn=2, fund="NWIF", td=D(2026, 11, 9), sd=pay, net=700.0, dealer="PLA0000003")]), X)
    assert all(v["Status"] == S.RECONCILED and v["Remarks (Net amount)"] == "C1" for v in r.trades.values())


def test_breakdown_total_mismatch():
    """UAT-13: lines do not add up to the payment → every trade Unmatched, no ref."""
    pay = D(2026, 11, 13)
    lines = pd.DataFrame([bd_line("Platform A", pay, "Nov / 13 Nov", 1, D(2026, 11, 9), "Northwind Pacific Equity SGD", 300.0, "Cash")])
    tee = store(("2026-11-10 04:00", [dict(tn=1, fund="NWPC", td=D(2026, 11, 9), sd=pay, net=300.0, dealer="PLA0000004")]))
    X = inputs(pay, tee, credits=[_platform_a_credit("C1", pay, 18500.70)], breakdowns=lines)
    r = breakdown.run(pr([dict(tn=1, fund="NWPC", td=D(2026, 11, 9), sd=pay, net=300.0, dealer="PLA0000004")]), X)
    assert r.trades[0]["Reason"].startswith(S.BREAKDOWN_TOTAL_MISMATCH + ":") and not r.trades[0]["Remarks (Net amount)"]


def test_breakdown_td_on_fund_holiday():
    """UAT-14: breakdown TD is a fund holiday, extract TD is the next dealing day → Pending Review with ref."""
    pay, sd = D(2026, 10, 13), D(2026, 10, 13)
    lines = pd.DataFrame([bd_line("Platform B", pay, "VD 20261013.xls", 1, D(2026, 10, 7), "Northwind All China Sustainable Equity Fund", 500.0)])
    tee = store(("2026-10-09 04:00", [dict(tn=9, fund="NWCO", td=D(2026, 10, 8), sd=sd, net=500.0, dealer="PLB0000002")]))
    X = inputs(sd, tee, credits=[credit("P1", pay, 500.0, "PLATFORM B SECURITIES PTE LTD", "OGB= CUSTODY BANK NA")],
               breakdowns=lines)
    X.holidays.by_fund["NWCO"] = {D(2026, 10, 7)}
    r = breakdown.run(pr([dict(tn=9, fund="NWCO", td=D(2026, 10, 8), sd=sd, net=500.0, dealer="PLB0000002")]), X)
    assert r.trades[0]["Status"] == S.PENDING_REVIEW and r.trades[0]["Remarks (Net amount)"] == "P1"


def test_breakdown_paid_after_sd():
    """UAT-15: the dealer pays the day after SD → Credit Not Received (Net)."""
    sd, pay = D(2026, 9, 1), D(2026, 9, 2)
    lines = pd.DataFrame([bd_line("Platform B", pay, "VD 20260902.xls", 1, D(2026, 8, 28), "Northwind Pacific Equity Fund", 5855.62)])
    tee = store(("2026-08-31 04:00", [dict(tn=7, fund="NWPC", td=D(2026, 8, 28), sd=sd, net=5855.62, dealer="PLB0000002")]))
    X = inputs(sd, tee, breakdowns=lines)
    X.run_date = pay
    r = breakdown.run(pr([dict(tn=7, fund="NWPC", td=D(2026, 8, 28), sd=sd, net=5855.62, dealer="PLB0000002")]), X)
    assert r.trades[0]["Status"] == S.CREDIT_NOT_RECEIVED and "5,855.62 (Net)" in r.trades[0]["Reason"]


def test_breakdown_early_payment_four_item():
    """UAT-12: paid the day before SD; Outstanding keeps exactly the lines with SD ≥ today → Reconciled."""
    pay, sd = D(2026, 11, 12), D(2026, 11, 13)
    lines = pd.DataFrame([bd_line("Platform A", pay, "Nov / 12 Nov", 1, D(2026, 11, 10), "Northwind Pacific Equity SGD", 1000.0, "Cash"),
                          bd_line("Platform A", pay, "Nov / 12 Nov", 2, D(2026, 11, 11), "Northwind Indonesia Equity SGD", 250.0, "Cash")])
    tee = store(("2026-11-12 04:00", [dict(tn=1, fund="NWPC", td=D(2026, 11, 10), sd=pay, net=1000.0, dealer="PLA0000004"),
                                      dict(tn=2, fund="NWIF", td=D(2026, 11, 11), sd=sd, net=250.0, dealer="PLA0000004")]))
    os_ = [{"Currency": "SGD", "Fund": "NWIF", "Transaction Nb": "C9", "TD": D(2026, 11, 11), "SD": sd, "Amount": 250.0}]
    X = inputs(sd, tee, credits=[_platform_a_credit("C9", pay, 1250.0)], breakdowns=lines, outstanding=os_, vd=pay)
    r = breakdown.run(pr([dict(tn=2, fund="NWIF", td=D(2026, 11, 11), sd=sd, net=250.0, dealer="PLA0000004")]), X)
    assert r.trades[0]["Status"] == S.RECONCILED and r.trades[0]["Remarks (Net amount)"] == "C9"


def test_breakdown_missing_for_a_payment_day():
    """UAT-16: the dealer paid on a day with no breakdown saved → Breakdown Not Found."""
    sd = D(2026, 11, 13)
    tee = store(("2026-11-12 04:00", [dict(tn=3, fund="NWPC", td=D(2026, 11, 9), sd=sd, net=99.0, dealer="PLA0000004")]))
    X = inputs(sd, tee, credits=[_platform_a_credit("C5", sd, 99.0)],
               breakdowns=pd.DataFrame([bd_line("Platform A", D(2026, 11, 12), "Nov / 12 Nov", 1, D(2026, 11, 9),
                                                "Northwind Pacific Equity SGD", 5.0, "Cash")]))
    r = breakdown.run(pr([dict(tn=3, fund="NWPC", td=D(2026, 11, 9), sd=sd, net=99.0, dealer="PLA0000004")]), X)
    assert r.trades[0]["Reason"].startswith(S.BREAKDOWN_NOT_FOUND + ":")


def test_breakdown_no_file_at_all():
    """UAT-16 variant: no breakdown file and no dealer credit → Unmatched, Breakdown Line Not Found (not Manual)."""
    sd = D(2026, 11, 13)
    tee = store(("2026-11-12 04:00", [dict(tn=3, fund="NWPC", td=D(2026, 11, 9), sd=sd, net=99.0, dealer="PLA0000004")]))
    r = breakdown.run(pr([dict(tn=3, fund="NWPC", td=D(2026, 11, 9), sd=sd, net=99.0, dealer="PLA0000004")]),
                      inputs(sd, tee))
    assert r.trades[0]["Status"] == S.UNMATCHED and r.trades[0]["Reason"].startswith(S.BREAKDOWN_LINE_NOT_FOUND + ":")


def test_breakdown_sheet_line_status_and_orange():
    """UAT-30 / UAT-33 / UAT-37: line status today / earlier / advance; a payment partly used today is orange."""
    pay, sd = D(2026, 11, 12), D(2026, 11, 13)
    doc = "Nov / 12 Nov"
    lines = pd.DataFrame([bd_line("Platform A", pay, doc, 1, D(2026, 11, 6), "Northwind Pacific Equity SGD", 100.0, "Cash"),
                          bd_line("Platform A", pay, doc, 2, D(2026, 11, 9), "Northwind Indonesia Equity SGD", 200.0, "Cash"),
                          bd_line("Platform A", pay, doc, 3, D(2026, 11, 10), "Northwind All China Sustainable Equity SGD", 300.0, "Cash")])
    tee = store(("2026-11-10 04:00", [dict(tn=1, fund="NWPC", td=D(2026, 11, 6), sd=pay, net=100.0, dealer="PLA0000004"),
                                      dict(tn=2, fund="NWIF", td=D(2026, 11, 9), sd=sd, net=200.0, dealer="PLA0000004"),
                                      dict(tn=3, fund="NWCO", td=D(2026, 11, 10), sd=D(2026, 11, 16), net=300.0,
                                           dealer="PLA0000004")]))
    os_ = [{"Currency": "SGD", "Fund": "Multiple", "Transaction Nb": "C1", "TD": None, "SD": None, "Amount": 500.0}]
    X = inputs(sd, tee, credits=[_platform_a_credit("C1", pay, 600.0)], breakdowns=lines, outstanding=os_, vd=pay)
    with tempfile.TemporaryDirectory() as tmp:          # database says Unmatched, P&R Remarks has the ref (UAT-37)
        db = Path(tmp) / "t.db"
        con = sqlite3.connect(db)
        con.executescript("CREATE TABLE run (run_id INTEGER PRIMARY KEY, sd TEXT, superseded_by INTEGER);"
                          "CREATE TABLE trade (run_id INTEGER, side TEXT, trans_number INTEGER, status TEXT, remarks TEXT);"
                          "INSERT INTO run VALUES (1, '2026-11-12', NULL);"
                          "INSERT INTO trade VALUES (1, 'Subscription', 1, 'Unmatched', NULL);")
        con.commit(), con.close()
        X.earlier = EarlierResults(db, pr_tables={pay: pd.DataFrame([{"Trans Number": 1,
                                                                       "Remarks (Net amount)": "6212316D0C29"}])})
        r = breakdown.run(pr([dict(tn=2, fund="NWIF", td=D(2026, 11, 9), sd=sd, net=200.0, dealer="PLA0000004")]), X)
        status = {v["Trans Number"]: v["Status"] for v in r.view}
        assert status == {1: S.ROW_RECONCILED_EARLIER, 2: S.ROW_RECONCILED_TODAY, 3: S.ROW_ADVANCE}, status
        X.earlier = EarlierResults(None, pr_tables={pay: pd.DataFrame([{"Trans Number": 1, "Remarks (Net amount)": None}])})
        r = breakdown.run(pr([dict(tn=2, fund="NWIF", td=D(2026, 11, 9), sd=sd, net=200.0, dealer="PLA0000004")]), X)
        assert {v["Trans Number"]: v["Status"] for v in r.view}[1] == S.ROW_EARLIER_NOT_RECONCILED   # UAT-35
    p = r.payments["C1"]
    colour, prefix, detail = _credit_colour(p)
    assert colour == "partial" and p["today"] == 200.0 and "advance payment 300.00" in detail, (colour, detail)


def test_breakdown_fund_alias():
    """UAT-34: old fund name in the breakdown + a Breakdown_Fund_Names row → recognised."""
    m = read_new_mapping(None)
    m.fund_names[fund_key("Northwind Pacific Equity Fund")] = "NWPC"
    assert m.fund_code("Northwind Pacific Equity Fund", {fund_key("Northwind Asia Pacific Income Equity Fund"): "NWPC"}) == "NWPC"
    assert read_new_mapping(None).fund_code("Northwind Pacific Equity Fund",
                                            {fund_key("Northwind Asia Pacific Income Equity Fund"): "NWPC"}) == ""


def test_no_transaction_extract():
    """No extract file at all → Unmatched, Not in Transaction Extract (not Manual)."""
    r = breakdown.run(pr([dict(tn=3, fund="NWPC", td=D(2026, 11, 9), sd=D(2026, 11, 13), net=9.0, dealer="PLA0000004")]),
                      inputs(D(2026, 11, 13), store()))
    assert r.trades[0]["Reason"].startswith(S.NOT_IN_TEE + ":")


# ------------------------------------------------------------------ Platform C
class _Ctx:
    def __init__(self, sd, outstanding=None):
        self.sd, self.funds, self.outstanding_vd = sd, FUNDS, sd
        self.outstanding = outstanding


def test_platform_c_difference_explained_by_extract():
    """UAT-03: one payment covers today's trades and a later-SD trade of the same TD → explained."""
    sd = D(2026, 7, 30)
    tee = store(("2026-07-27 04:00", [dict(tn=1, fund="NWPC", td=D(2026, 7, 24), sd=sd, net=77355.06, dealer="PLC0000001"),
                                      dict(tn=2, fund="NWTF", td=D(2026, 7, 24), sd=D(2026, 8, 3), net=2000.0, dealer="PLC0000001")]))
    nav = PlatformCChecks(inputs(sd, tee))
    g = pr([dict(tn=1, fund="NWPC", td=D(2026, 7, 24), sd=sd, net=77355.06, dealer="PLC0000001")])
    ok, note = nav.later_sd_check(_Ctx(sd), {"group_by": "TD + Cycle", "key": "PLC0000001"}, g,
                                  {"Bank Reference": "6212211D0880", "Amount": 79355.06}, 2000.0)
    assert ok and "TXN 2 NWTF" in note


def test_platform_c_difference_not_explained():
    """TD 17/18 Aug – the extra 3,200 is a trade of another TD → not explained (Unmatched)."""
    sd = D(2026, 8, 21)
    tee = store(("2026-08-19 04:00", [dict(tn=1, fund="NWPC", td=D(2026, 8, 17), sd=sd, net=1000.0, dealer="PLC0000001"),
                                      dict(tn=2, fund="NWIF", td=D(2026, 8, 18), sd=D(2026, 8, 24), net=3200.0, dealer="PLC0000001")]))
    nav = PlatformCChecks(inputs(sd, tee))
    g = pr([dict(tn=1, fund="NWPC", td=D(2026, 8, 17), sd=sd, net=1000.0, dealer="PLC0000001")])
    ok, _ = nav.later_sd_check(_Ctx(sd), {"group_by": "TD + Cycle", "key": "PLC0000001"}, g,
                               {"Bank Reference": "R", "Amount": 4200.0}, 3200.0)
    assert not ok


def test_platform_c_early_payment_four_item():
    """UAT-18: NWGT paid one day before SD; Outstanding holds the full amount → no problems."""
    sd = D(2026, 8, 12)
    tee = store(("2026-08-10 04:00", [dict(tn=1, fund="NWPC", td=D(2026, 8, 6), sd=sd, net=10000.0, dealer="PLC0000001")]))
    os_ = pd.DataFrame([{"Currency": "SGD", "Fund": "NWPC", "Transaction Nb": "N1", "TD": D(2026, 8, 6), "SD": sd,
                         "Amount": 10000.0, "Post Date": None, "Description": ""}])
    X = inputs(sd, tee)
    X.outstanding = os_
    nav = PlatformCChecks(X)
    g = pr([dict(tn=1, fund="NWPC", td=D(2026, 8, 6), sd=sd, net=10000.0, dealer="PLC0000001")])
    _, problems = nav.early_payment_check(_Ctx(sd, os_), {"group_by": "TD + Cycle", "key": "PLC0000001"}, g,
                                          {"Bank Reference": "N1", "Amount": 10000.0}, 10000.0)
    assert problems == []


def test_platform_c_other_dealers_untouched():
    nav = PlatformCChecks(inputs(D(2026, 8, 12), store()))
    assert nav.early_payment_check(None, {"group_by": "SD", "key": "X"}, None, None, 0) is None


# ------------------------------------------------------------------ readers / mapping
def test_listing_row_pattern():
    line = "  3 SRS 0120-000001-6-223 TAN BEE LING 1,000.00 2660974 106.2200"
    m = LISTING_ROW.match(line)
    assert m and m.group(6) == "2660974" and m.group(5) == "1,000.00"


def test_breakdown_fund_names():
    assert fund_key("Northwind Pacific Equity SGD") == fund_key("Northwind Pacific Equity Fund") == "PACIFICEQUITY"


HEADER = ("PAGE NO : 1\nREPORT DATE :16/11/2026\nFUND COMPANY :Northwind Asset Management\n"
          "TRANSACTION TYPE :Purchases TOTAL PAGE :\nSCHEME TYPE :SRS BANK CONTACT : BRCH Bank - SRS\n"
          "BANK :BRCHSRS FAX NUMBER :\nTEL NUMBER :\n{vpd}\nFund :Northwind Global Income Bond Fund/SGD H Gr M-1\n"
          "ISIN :SGXZ99999991\nTrade Date :16/11/2026\n")


def test_listing_vpd_typo():
    """UAT-32: 'VALUE PAYMENT DATE: : 19/11/ 2026' and spread-out letters are read; a blank date = raw page."""
    rows = "1 S9000001A 517000003171 ONG HUI 5,042.8600 0.991500 5,000.00 2667773\nTOTAL Northwind x 5,042.8600 5,000.00"
    for vpd in ("VALUE PAYMENT DATE: : 19/11/ 2026", "V a lu e p a ym e nt d a te : 1 9 / 11 / 20 2 6 TEL NUMBER :",
                "OAYMENT VALUE DATE :19/11/2026"):
        r, _, probs = parse_listing_pages([HEADER.format(vpd=vpd) + rows])
        assert r[0]["vpd"] == "19/11/2026" and r[0].get("vpd_label") and not probs, (vpd, r[0])
    r, _, _ = parse_listing_pages([HEADER.format(vpd="VALUE PAYMENT DATE : TEL NUMBER :") + rows])
    assert not r[0].get("vpd_label")                          # system raw file: skipped like before
    r, _, _ = parse_listing_pages([HEADER.format(vpd="VALUE PAYMENT DATE : 1x/11/2O26") + rows])
    assert r[0].get("vpd_label") and r[0]["vpd"] is None      # label but unreadable → kept, Pending Review


def test_listing_header_on_next_line():
    """UAT-31: BRCH page with the values on the line below the labels (':BRCHSRS' under 'BANK  FAX NUMBER')."""
    page = ("PAGE NO : 1\nTRANSACTION TYPE TOTAL PAGE :\n:Purchase\nSCHEME TYPE BANK CONTACT : BRCH Bank -SRS\n:SRS\n"
            "BANK FAX NUMBER : 6000 0000\n:BRCHSRS\nVALUE PAYMENT DATE\n:25/09/2026\nTEL NUMBER :\n"
            "Fund :Northwind Global Sustainable Equity Fund/SGD Class\nISIN :SG9999000400\nTrade Date :21/09/2026\n"
            "1 S9000002B 501-000002-171 KOH WEI ALAN 175.1400 1.697800 300.00 2660047\n"
            "TOTAL Northwind Global Sustainable Equity Fund/SGD Class 175.1400 300.00")
    prev = HEADER.format(vpd="VALUE PAYMENT DATE :25/09/2026").replace("BRCHSRS", "BRCHOA").replace("SRS BANK", "OA BANK")
    r, _, _ = parse_listing_pages([prev + "1 S1 501-00008-7 A B 41.7500 3.593100 150.00 2660031\nTOTAL x 41.75 150.00", page])
    last = [x for x in r if x["txn"] == 2660047][0]
    assert last["bank"] == "BRCHSRS" and last["scheme"] == "SRS" and last["vpd"] == "25/09/2026"


def test_listing_split_rows():
    """UAT-36: rows printed over two lines (account first, serial below) are read and add up to TOTAL."""
    page = (HEADER.format(vpd="Value payment date : 23/11/2026 TEL NUMBER :") +
            "12 S9000003C 501000004171 MEILIN TAN 375.6100 3.166700 1,200.00 2667966\n13 S9000004D\n"
            "517000005171 XIAO 78.2500 3.166700 250.00 2667962\nHUI\n"
            "501000006 WEIQI 94.7400 3.166700 300.00 2667933\n  13 S9000005E\n"
            "116.1700 8.537800 1,000.00 2664645\n4 S9000006F 0120-000007-0-223 BOON HOCK\n"
            "1,075.7100 2,750.00\nTOTAL Northwind Global Emerging Markets Fund/SGD Class")
    r, blocks, probs = parse_listing_pages([page])
    assert sorted(x["txn"] for x in r) == [2664645, 2667933, 2667962, 2667966] and not probs, (r, probs)
    assert [x["account"] for x in r if x["txn"] == 2664645] == ["0120-000007-0-223"]


def test_reason_code_split():
    assert S.split_reason(S.UNMATCHED, "Listing Not Found: TXN 1 missing") == ("Listing Not Found", "TXN 1 missing")
    assert S.split_reason(S.PENDING_REVIEW, "Please confirm: x") == ("", "Please confirm: x")
    assert S.split_reason(S.RECONCILED, S.EXCH_REASON + " – paired with 5")[0] == S.EXCH_REASON


def test_credit_not_received_amount():
    assert credit_amount_cnr("ALDOA", 1000, 990) == (1000.0, "Gross")
    assert credit_amount_cnr("BRCHSRS", 1000, 991.8) == (991.8, "Net")


def test_tee_common_standard():
    t = store(("2026-11-10 04:00", [dict(tn=1, fund="NWPC", td=D(2026, 11, 9), sd=D(2026, 11, 13), gross=1000,
                                         rac="ALDSRS", acct="0120-1-223")]))
    tt = t.trade(1)
    assert tee_differences(tt, {"agent": "ALDSRS", "account": "01201223", "td": D(2026, 11, 9), "gross": 1000}) == []
    assert len(tee_differences(tt, {"agent": "ALDOA", "gross": 999})) == 2


def test_cache_prunes_removed_files():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "in"
        root.mkdir()
        (root / "a.pdf").write_text("a")
        (root / "b.pdf").write_text("b")
        c = _Cache(tmp, "t.pkl")
        for f in root.iterdir():
            c.get(_Cache.key(f, root), lambda: 1)
        c.save()
        (root / "b.pdf").unlink()
        c = _Cache(tmp, "t.pkl")
        c.get(_Cache.key(root / "a.pdf", root), lambda: 1)
        c.save()
        assert len(_Cache(tmp, "t.pkl").data) == 1 and c.hits == 1


# ------------------------------------------------------------------ runner
def test_breakdown_payer_mismatch():
    """No Platform A credit of the breakdown total that day, but one from another payer → Name Mismatch, Remarks blank,
    ref in Suggested Bank Ref."""
    pay = D(2026, 11, 13)
    lines = pd.DataFrame([bd_line("Platform A", pay, "Nov / 13 Nov", 1, D(2026, 11, 9), "Northwind Pacific Equity SGD", 300.0, "Cash")])
    tee = store(("2026-11-10 04:00", [dict(tn=1, fund="NWPC", td=D(2026, 11, 9), sd=pay, net=300.0, dealer="PLA0000004")]))
    other = credit("C9", pay, 300.0, "SOMEBODY ELSE PTE LTD")
    X = inputs(pay, tee, credits=[other], breakdowns=lines)
    r = breakdown.run(pr([dict(tn=1, fund="NWPC", td=D(2026, 11, 9), sd=pay, net=300.0, dealer="PLA0000004")]), X)
    v = r.trades[0]
    assert v["Status"] == S.NAME_MISMATCH and not v["Remarks (Net amount)"] and v["Suggested Bank Ref"] == "C9"
    assert "C9" in r.held


def test_name_mismatch_remarks_blank():
    """Name Mismatch never fills Remarks; the chosen ref goes first in Suggested Bank Ref and is kept."""
    g = S.hold_name_mismatch({"Status": S.NAME_MISMATCH, "Reason": "Amount matched, but payer …",
                              "Remarks (Net amount)": "B", "Suggested Bank Ref": "A / B"})
    assert g["Remarks (Net amount)"] is None and g["Suggested Bank Ref"] == "B / A" and g[S.RESERVED_REF] == "B"
    assert "suggested bank ref B" in g["Reason"]
    same = S.hold_name_mismatch({"Status": S.RECONCILED, "Remarks (Net amount)": "B"})
    assert same["Remarks (Net amount)"] == "B"


def test_bank_statement_colour_by_status():
    """Bank Credits colour by status, white > orange > green > yellow."""
    assert S.credit_colour([S.RECONCILED]) == "matched"
    assert S.credit_colour([S.RECONCILED, S.PENDING_REVIEW]) == "review"
    assert S.credit_colour([S.PENDING_REVIEW], advance=True) == "partial"
    assert S.credit_colour([S.RECONCILED, S.UNMATCHED], advance=True) == "white"
    assert S.credit_colour([S.NAME_MISMATCH]) == "white" and S.credit_colour([S.MANUAL]) == "white"
    assert S.credit_colour([], advance=True, used_today=False) == "white"
    # a trade of today on the payment without its ref (e.g. Unmatched) → white, "Not confirmed"
    p = {"amount": 600.0, "today": 300.0, "today_status": [S.RECONCILED], "unconfirmed": [(5, S.UNMATCHED)],
         "later": [(6, D(2026, 11, 16), 100.0)], "earlier": [], "docs": ["x"]}
    colour, prefix, _ = _credit_colour(p)
    assert colour == "white" and prefix == "Not confirmed"
    assert S.COLORS[S.CREDIT_NOT_RECEIVED] == S.COLORS[S.UNMATCHED]      # light red on the trade sheets


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  PASS  {fn.__doc__.strip().splitlines()[0] if fn.__doc__ else name}")
        except Exception as err:                              # report and carry on
            failed += 1
            print(f"  FAIL  {name}: {type(err).__name__} {err}")
    print(f"\n{len(tests) - failed}/{len(tests)} checks passed")
    sys.exit(1 if failed else 0)
