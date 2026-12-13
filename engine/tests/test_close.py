"""
test_close.py — rule tests for the closing run, built on small made-up data so they run anywhere
(no company files needed). Cases follow the UAT list in  (section "Closing").

Run:  python3 tests/test_close.py        (or: python3 -m pytest tests/test_close.py)
"""
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from recon import statuses as S                                     # noqa: E402
from recon.close import final as FN                                 # noqa: E402
from recon.close import late as LT                                  # noqa: E402
from recon.close import outstanding as OS                           # noqa: E402
from recon.close import settlement as ST                            # noqa: E402
from recon.close.osfile import CNR, DNR, FIELDS, tr_of             # noqa: E402

D = date
SD = D(2026, 11, 20)
PUBLIC = set()


# ------------------------------------------------------------------ builders
DEALER = "Test Dealer (DLN0000001)"


def os_row(section, row, fund, ref, td, sd, amount, desc, comments="", typed=None, cur="SGD", tr=""):
    r = {name: None for name in FIELDS}
    r.update({"Currency": cur, "Section": section, "Row": row, "Post Date": sd, "Fund": fund, "Transaction Nb": ref,
              "TD": td, "SD": sd, "Amount": amount, "Type": "CR" if section == CNR else "DR", "Description": desc,
              "Comments": comments, "Amount Typed": typed if typed is not None else amount,
              "Post Date (date)": sd, "TD (date)": td, "SD (date)": sd, "TR": tr})
    return r


def trade(tn, fund, net, status, remarks="", cur="SGD", td=D(2026, 11, 14), gross=None, agent="", desc="Purchase",
          wire="Wire", dealer="DNM", pct="0.00 %"):
    return {"Trans Number": tn, "Fund": fund, "Net Amount": net, "Gross Amount": gross if gross is not None else net,
            "Currency": cur, "Trade Date": td, "Final Status": status, "Final Remarks": remarks,
            "Registration Agent Code": agent, "Trans Type Desc": desc, "Direct or Wire": wire,
            "Dealer Code": dealer, "Dealer %": pct, "Dealer Name": "Test Dealer", "Dealer Account Number": "DLN0000001",
            "excel_row": tn}


def credits(rows):
    cols = ["As of Date", "Bank Reference", "Amount", "Currency", "Payer", "Text", "Collection"]
    return pd.DataFrame(rows, columns=cols)


def bank_statement(debits=()):
    rows = [{"As of Date": SD, "Data Type": "Detail Debits", "Currency": "SGD", "BAI Code": 495, "Amount": a,
             "Text": t, "Bank Reference": ref} for ref, a, t in debits]
    return pd.DataFrame(rows, columns=["As of Date", "Data Type", "Currency", "BAI Code", "Amount", "Text",
                                       "Bank Reference"])


def ctx(prev, sub=(), red=(), cr=None, cp=None, tee=None, commission=None):
    sub_df = pd.DataFrame(list(sub), columns=list(trade(1, "X", 0, "").keys()))
    red_df = pd.DataFrame(list(red), columns=list(trade(1, "X", 0, "").keys()))
    cols = list(os_row(CNR, 1, "", "", None, None, 0, "").keys())
    return OS.Inputs(sd=SD, prev_path=Path("x.xlsx"), prev_rows=pd.DataFrame(list(prev), columns=cols), sub=sub_df, red=red_df,
                     credits=cr if cr is not None else credits([]), bank_statement=cp if cp is not None else bank_statement(),
                     public=PUBLIC, tee=tee, commission=commission or {})


def actions(res):
    return {(c[2].split(" –")[0].split(" (")[0], str(c[3])) for c in res.changes}


# ------------------------------------------------------------------ 1. final statuses and the gate
def test_pr_status_column():
    """P&R Status column: Reconciled / Credit Not Received kept, rejection → Rejected, others blank."""
    assert S.pr_status(S.RECONCILED, "6212324D0A01") == S.RECONCILED
    assert S.pr_status(S.CREDIT_NOT_RECEIVED, "") == S.CREDIT_NOT_RECEIVED
    assert S.pr_status(S.MANUAL, "Rejection") == S.REJECTED
    assert S.pr_status(S.REJECTED, "") == S.REJECTED
    for st in (S.PENDING_REVIEW, S.NAME_MISMATCH, S.UNMATCHED, S.MANUAL):
        assert S.pr_status(st, "") == ""


def test_final_status_normalised():
    """Final status read from the saved P&R: case and spaces ignored; anything else is not final."""
    assert S.final_status(" reconciled ") == S.RECONCILED
    assert S.final_status("CREDIT NOT RECEIVED") == S.CREDIT_NOT_RECEIVED
    assert S.final_status("rejected") == S.REJECTED
    assert S.final_status("Pending Review") == ""
    assert S.final_status(None) == ""


def test_gate_lists_trades_not_final():
    """Closing gate: a trade without one of the three final statuses is listed (Redemption: column 'Status.1')."""
    t = pd.DataFrame([{"excel_row": 5, "Trans Number": 1, "Status": "x", "Remarks (Net amount)": "6212324D0A01",
                       "Status.1": "Reconciled"},
                      {"excel_row": 6, "Trans Number": 2, "Status": "x", "Remarks (Net amount)": "",
                       "Status.1": "Pending Review"}])
    sheet = SimpleNamespace(trades=t, headers=[(1, "Status"), (2, "Remarks (Net amount)"), (3, "Status")])
    assert FN.status_column(sheet) == "Status.1"
    out, bad = FN.read_final(sheet, "Redemption")
    assert list(out["Final Status"]) == [S.RECONCILED, ""]
    assert [b["Trans Number"] for b in bad] == [2]


def test_infer_final_history():
    """Backtest: final status inferred from old Remarks (ref → Reconciled, Rejection → Rejected, empty → CNR)."""
    t = pd.DataFrame({"Remarks (Net amount)": ["6212324D0A01", "Rejection", "", "NON RECEIPT", "Exchange"]})
    out = FN.infer_final(t)
    assert list(out["Final Status"]) == [S.RECONCILED, S.REJECTED, S.CREDIT_NOT_RECEIVED, S.CREDIT_NOT_RECEIVED,
                                         S.RECONCILED]


# ------------------------------------------------------------------ 2. Platform A settlement
def test_settlement_categories():
    """Platform A: Redemption = P&R − E/T − Rejected − PAC − DNR (+1a); Purchase − CNR; All = E/T + PAC Wire."""
    sub = pd.DataFrame([trade(1, "NWPC", 100, S.RECONCILED, "R1"),
                        trade(2, "NWPC", 100, S.CREDIT_NOT_RECEIVED),
                        trade(3, "NWPC", 100, S.REJECTED, "Rejection"),
                        trade(4, "NWPC", 100, S.RECONCILED, desc="PAC", wire="Direct"),
                        trade(5, "NWPC", 100, S.RECONCILED, desc="Exchange In")])
    red = pd.DataFrame([trade(11, "NWPC", 50, S.RECONCILED, desc="Redemption"),
                        trade(12, "NWPC", 50, S.RECONCILED, desc="PAC"),
                        trade(13, "NWPC", 50, S.DEBIT_NOT_REALIZED, desc="Redemption")])
    out = ST.build(red, sub, [], [{"TR": "2660001", "SD": D(2026, 11, 18), "Amount": 10.0, "Currency": "SGD"}])
    steps = {(s["Step"], s["Currency"]): s for s in out["steps"]}
    assert steps[("1", "SGD")]["To settle"] == 1          # only 11: Debit Not Realized 13 is taken out
    assert steps[("1", "SGD")]["DNR"] == 1
    assert steps[("1a", "SGD")]["To settle"] == 1         # earlier SD DNR paid today: one by one
    assert steps[("3", "SGD")]["To settle"] == 1          # only trade 1
    assert steps[("5", "SGD")]["To settle"] == 2          # Exchange 5 + PAC 12 (Wire); PAC 4 is Direct
    assert any("4 is Direct" in n for n in out["notes"])


# ------------------------------------------------------------------ 3. late payments (run 1)
def test_expected_date_from_comments():
    """Expected date read from 'Monies to be received from … on dd Mmm yyyy' (year rolls over if missing)."""
    assert LT.expected_date("Monies to be received from ALD Agent Bank on 21 Nov 2026", SD) == D(2026, 11, 21)
    assert LT.expected_date("Monies to be received on 5 Jan", D(2026, 12, 20)) == D(2027, 1, 5)
    assert LT.expected_date("Late payment from X. Following up with broker.", SD) is None


class FakeTee:
    def __init__(self, trades, reversed_=()):
        self.t, self.rev = trades, set(reversed_)

    def trade(self, tr):
        return self.t.get(str(tr))

    def reversal(self, tr):
        return "reversed" if str(tr) in self.rev else ""

    def purchases(self):
        rows = [dict(v, **{"Trans Number": k}) for k, v in self.t.items()] + list(getattr(self, "later", []))
        cols = ["Trans Number", "Registration Agent Code", "Dealer Account Number", "Gross Amount", "Net Amount",
                "SD (first snapshot)"]
        return pd.DataFrame(rows).reindex(columns=cols) if rows else pd.DataFrame(columns=cols)


def _late_setup(credit_rows, expected="on 20 Nov 2026"):
    prev = pd.DataFrame([os_row(CNR, 12, "NWPC", "", D(2026, 11, 14), D(2026, 11, 19), -1000.0,
                                "Non Receipt of Subscription Trade (TR 2669001) monies",
                                f"Monies to be received from Test Dealer {expected}", tr="2669001")])
    tee = FakeTee({"2669001": {"Trans Number": 2669001, "Trade Date": D(2026, 11, 14), "Net Amount": 1000.0,
                               "Gross Amount": 1000.0, "Fund": "NWPC", "ISIN": "SG9999999999",
                               "Dealer Account Number": "DLN0000001", "Dealer Name": "Test Dealer",
                               "Registration Agent Code": ""}})
    return prev, tee, credits(credit_rows)


def test_late_payment_matched_and_date_only():
    """Late payment: date is information only → matched even when it differs; a later trade of the same amount → review."""
    orig = LT._payer
    LT._payer = lambda t, c, book, mapping: (True, "test payer")
    try:
        prev, tee, cr = _late_setup([[SD, "6212324D0A01", 1000.0, "SGD", "TEST DEALER", "", False]])
        out = LT.find_late_payments(SD, prev, cr, set(), tee, None, None)
        assert out["received"][0]["Result"] == LT.MATCHED
        prev, tee, cr = _late_setup([[SD, "6212324D0A01", 1000.0, "SGD", "TEST DEALER", "", False]],
                                    expected="on 25 Nov 2026")
        out = LT.find_late_payments(SD, prev, cr, set(), tee, None, None)
        assert out["received"][0]["Result"] == LT.MATCHED          # 5 days earlier than expected: still matched
        assert "earlier than expected" in out["received"][0]["Date note"]
        tee.later = [{"Trans Number": 2669555, "Registration Agent Code": "", "Dealer Account Number": "DLN0000001",
                      "Gross Amount": 1000.0, "Net Amount": 1000.0, "SD (first snapshot)": D(2026, 11, 26)}]
        out = LT.find_late_payments(SD, prev, cr, set(), tee, None, None)
        assert out["received"][0]["Result"] == LT.REVIEW           # may be the advance payment of 2669555
    finally:
        LT._payer = orig


def test_late_payment_not_unique():
    """Late payment: two credits of the same amount fit → not decided (check 7 fails)."""
    orig = LT._payer
    LT._payer = lambda t, c, book, mapping: (True, "test payer")
    try:
        prev, tee, cr = _late_setup([[SD, "6212324D0A01", 1000.0, "SGD", "TEST DEALER", "", False],
                                     [SD, "6212324D0A02", 1000.0, "SGD", "TEST DEALER", "", False]])
        out = LT.find_late_payments(SD, prev, cr, set(), tee, None, None)
        assert all(d["Result"] == LT.NO_MATCH for d in out["received"])
        assert out["waiting"] and out["waiting"][0]["TR"] == "2669001"
    finally:
        LT._payer = orig


def test_late_payment_used_or_wrong_amount():
    """Late payment: a credit used today, or a different amount, is never offered."""
    prev, tee, cr = _late_setup([[SD, "6212324D0A01", 1000.0, "SGD", "X", "", False],
                                 [SD, "6212324D0A03", 999.0, "SGD", "X", "", False]])
    out = LT.find_late_payments(SD, prev, cr, {"6212324D0A01"}, tee, None, None)
    assert out["received"] == []


# ------------------------------------------------------------------ 4. Outstanding roll
def test_advance_used_up_deleted():
    """Advance row used up today by the P&R (ref in Remarks, same amount) → deleted."""
    prev = [os_row(DNR, 40, "NWPC", "6212320D0A01", D(2026, 11, 14), SD, 500.0, "Advance Payment", DEALER)]
    res = OS.build(ctx(prev, sub=[trade(2669100, "NWPC", 500.0, S.RECONCILED, "6212320D0A01")]))
    assert ("deleted", "6212320D0A01") in actions(res)
    assert all(r.src != ("SGD", 40) for r in res.rows["SGD"]["dnr"])


def test_advance_split_rows_deleted():
    """One ref on two rows (two funds): today's use = both rows → both deleted."""
    prev = [os_row(DNR, 40, "NWPC", "6212320D0A01", D(2026, 11, 14), SD, 300.0, "Advance Payment", DEALER),
            os_row(DNR, 41, "NWSF", "6212320D0A01", D(2026, 11, 14), SD, 200.0, "Advance Payment", DEALER)]
    res = OS.build(ctx(prev, sub=[trade(1, "NWPC", 300.0, S.RECONCILED, "6212320D0A01"),
                                  trade(2, "NWSF", 200.0, S.RECONCILED, "6212320D0A01")]))
    assert not [r for r in res.rows["SGD"]["dnr"] if r.src in (("SGD", 40), ("SGD", 41))]


def test_advance_partial_rolls():
    """Advance row partly used → amount becomes a formula, next SD taken from '(Other SD: …)'."""
    prev = [os_row(DNR, 40, "Multiple", "6212320D0A01", D(2026, 11, 14), SD, 500.0, "Advance Payment",
                   "ALD Agent Bank (Other SD: 24-Nov-2026 200.00)")]
    res = OS.build(ctx(prev, sub=[trade(1, "NWPC", 300.0, S.RECONCILED, "6212320D0A01")]))
    row = [r for r in res.rows["SGD"]["dnr"] if r.src == ("SGD", 40)][0]
    assert row.kind == "partial"
    assert row.vals["Amount"] == "=500.0-300.0"
    assert row.vals["SD"] == D(2026, 11, 24)
    assert row.vals["Comments"] == "ALD Agent Bank"


def test_advance_later_kept_and_today_unused_flagged():
    """Advance row with a later SD is kept as it is; SD today but not used → kept and flagged."""
    prev = [os_row(DNR, 40, "NWPC", "6212320D0A01", D(2026, 11, 14), D(2026, 11, 24), 500.0, "Advance Payment"),
            os_row(DNR, 41, "NWPC", "6212320D0A02", D(2026, 11, 14), SD, 500.0, "Advance Payment")]
    res = OS.build(ctx(prev))
    rows = {r.src: r for r in res.rows["SGD"]["dnr"] if r.src}
    assert rows[("SGD", 40)].vals is None and not rows[("SGD", 40)].flag
    assert rows[("SGD", 41)].flag


def _month_rows():
    return [os_row(DNR, 30, "-", "-", None, None, 1873.28, "Broker commission accumlation for Oct 2026"),
            os_row(DNR, 31, "-", "-", None, None, 16897.38, "NWDD Exit Fee for Oct 2026")]


def test_previous_month_paid_by_one_debit():
    """Previous month's commission / exit fee row: exactly one debit to the manager of that amount → deleted."""
    cp = bank_statement([("D1", 1873.28, "NORTHWIND ASSET MANAGEMENT"), ("D2", 16897.38, "NORTHWIND  ASSET MANAGEMENT")])
    res = OS.build(ctx(_month_rows(), cp=cp))
    assert not [r for r in res.rows["SGD"]["dnr"] if r.src in (("SGD", 30), ("SGD", 31))]


def test_exit_fee_two_debits_kept():
    """Exit fee paid in two debits is not certain → row kept and flagged."""
    cp = bank_statement([("D2", 10000.00, "NORTHWIND ASSET MANAGEMENT"), ("D3", 6897.38, "NORTHWIND ASSET MANAGEMENT")])
    res = OS.build(ctx(_month_rows(), cp=cp))
    kept = [r for r in res.rows["SGD"]["dnr"] if r.src == ("SGD", 31)]
    assert kept and kept[0].flag


def test_commission_updated_from_mtd():
    """Current month's commission row takes the MTD total (Broker Fee file + today)."""
    prev = [os_row(DNR, 30, "-", "-", None, None, 1000.0, "Broker commission accumlation for Nov 2026")]
    res = OS.build(ctx(prev, commission={(2026, 11): {"broker": 1250.5, "rfee": 0.0, "rows": 3}}))
    row = [r for r in res.rows["SGD"]["dnr"] if r.src == ("SGD", 30)][0]
    assert row.kind == "broker:1250.5"


# ------------------------------------------------------------------ 5. rejections
def test_rejection_refund_verified_by_collection_transfer():
    """Rejection refund: that fund's collection transfer − its P&R redemptions = the refund → row deleted."""
    prev = [os_row(CNR, 12, "NWPC", "", D(2026, 11, 10), D(2026, 11, 14), -2975.40,
                   "Subscription Trade Rejection (TR 2668001)",
                   "Trade rejection … Amount to be transferred back from the custodian to the bank account on 20 Nov", tr="2668001")]
    red = [trade(11, "NWPC", 10000.0, S.RECONCILED, desc="Redemption")]
    cr = credits([[SD, "COL1", 12975.40, "SGD", "CUSTODIAN", "COLLECTION TRANSFER", True]])
    res = OS.build(ctx(prev, red=red, cr=cr))
    assert not [r for r in res.rows["SGD"]["cnr"] if r.src == ("SGD", 12)]
    cr = credits([[SD, "COL1", 10000.00, "SGD", "CUSTODIAN", "COLLECTION TRANSFER", True]])
    res = OS.build(ctx(prev, red=red, cr=cr))
    kept = [r for r in res.rows["SGD"]["cnr"] if r.src == ("SGD", 12)]
    assert kept and kept[0].flag                            # due today, refund not found → kept and flagged


def test_rejection_refund_leaves_out_exchanges():
    """Exchange Out moves units, not cash: the collection transfer covers cash redemptions + refunds only."""
    prev = [os_row(CNR, 12, "NWPC", "", D(2026, 11, 10), D(2026, 11, 14), -2975.40,
                   "Subscription Trade Rejection (TR 2668001)",
                   "Trade rejection … Amount to be transferred back from the custodian to the bank account on 20 Nov", tr="2668001")]
    red = [trade(11, "NWPC", 10000.0, S.RECONCILED, desc="Redemption"),
           trade(12, "NWPC", 5000.0, S.RECONCILED, desc="Exchange Out")]
    cr = credits([[SD, "COL1", 12975.40, "SGD", "CUSTODIAN", "COLLECTION TRANSFER", True]])
    res = OS.build(ctx(prev, red=red, cr=cr))
    assert not [r for r in res.rows["SGD"]["cnr"] if r.src == ("SGD", 12)]


def test_new_rejection_return_date():
    """New rejection row: return date = reversal date + 4 business days; TR = Trans Number."""
    rev = pd.DataFrame([{"Transaction Process Date": D(2026, 11, 19), "Reversal Code Description": "Insufficient Funds"}],
                       index=[2669200])
    tee = SimpleNamespace(reversals=rev)
    res = OS.build(ctx([], sub=[trade(2669200, "NWPC", 2975.40, S.REJECTED, "Rejection")], tee=tee))
    row = [r for r in res.rows["SGD"]["cnr"] if r.kind == "rejection"][0]
    assert row.vals[F_DESC] == "Subscription Trade Rejection (TR 2669200)"
    assert row.vals[F_AMT] == -2975.40
    assert "on 25 Nov" in row.vals[F_COMM] and "insufficient funds" in row.vals[F_COMM]


def test_new_late_payment_wording():
    """New CNR row: 'Non Receipt of Subscription Trade (TR x) monies'; CPF uses Gross and the agent bank date."""
    t = trade(2669300, "NWPC", 990.0, S.CREDIT_NOT_RECEIVED, gross=1000.0, agent="ALDOA")
    res = OS.build(ctx([], sub=[t]))
    row = [r for r in res.rows["SGD"]["cnr"] if r.kind == "late"][0]
    assert row.vals[F_DESC] == "Non Receipt of Subscription Trade (TR 2669300) monies"
    assert row.vals[F_AMT] == -1000.0
    assert row.vals[F_COMM] == "Monies to be received from ALD Agent Bank on 19 Nov 2026"



# ------------------------------------------------------------------ 6. v0.5
def test_used_up_but_fund_or_dealer_differs_kept():
    """Advance row used up but Fund or dealer differs → kept and flagged (three checks: SD, Fund, dealer)."""
    prev = [os_row(DNR, 40, "NWSF", "6212320D0A01", D(2026, 11, 14), SD, 500.0, "Advance Payment", DEALER),
            os_row(DNR, 41, "NWPC", "6212320D0A02", D(2026, 11, 14), SD, 400.0, "Advance Payment",
                   "OTHER DEALER (DLG0000001)")]
    res = OS.build(ctx(prev, sub=[trade(1, "NWPC", 500.0, S.RECONCILED, "6212320D0A01"),
                                  trade(2, "NWPC", 400.0, S.RECONCILED, "6212320D0A02")]))
    rows = {r.src: r for r in res.rows["SGD"]["dnr"] if r.src}
    assert OS.F["Fund"] in rows[("SGD", 40)].flag
    assert OS.F["Comments"] in rows[("SGD", 41)].flag


def test_used_up_dealer_by_name_and_multiple():
    """Dealer found by name when the code differs (e.g. Platform A 3 / 4); Fund 'Multiple' is not checked → deleted."""
    prev = [os_row(DNR, 40, "Multiple", "6212320D0A01", D(2026, 11, 14), SD, 500.0, "Advance Payment",
                   "TEST DEALER PTE LTD (DLN0000009)")]
    res = OS.build(ctx(prev, sub=[trade(1, "NWPC", 300.0, S.RECONCILED, "6212320D0A01"),
                                  trade(2, "NWSF", 200.0, S.RECONCILED, "6212320D0A01")]))
    assert not [r for r in res.rows["SGD"]["dnr"] if r.src == ("SGD", 40)]


def test_used_up_sd_later_kept():
    """Advance row used up today but its SD is later → kept, SD flagged."""
    prev = [os_row(DNR, 40, "NWPC", "6212320D0A01", D(2026, 11, 14), D(2026, 11, 24), 500.0, "Advance Payment", DEALER)]
    res = OS.build(ctx(prev, sub=[trade(1, "NWPC", 500.0, S.RECONCILED, "6212320D0A01")]))
    row = [r for r in res.rows["SGD"]["dnr"] if r.src == ("SGD", 40)][0]
    assert OS.F["SD"] in row.flag


def test_redemption_statuses_by_side():
    """Redemption: Reconciled / Rejected / Debit Not Realized; CNR on Redemption or DNR on Subscription is not final."""
    def sheet(values):
        t = pd.DataFrame([{"excel_row": i + 5, "Trans Number": i, "Remarks (Net amount)": "", "Status": v}
                          for i, v in enumerate(values)])
        return SimpleNamespace(trades=t, headers=[(1, "Remarks (Net amount)"), (2, "Status")])
    _, bad = FN.read_final(sheet(["Debit Not Realized", "Credit Not Received", "Rejected"]), "Redemption")
    assert [b["Trans Number"] for b in bad] == [1]
    _, bad = FN.read_final(sheet(["Debit Not Realized", "Credit Not Received"]), "Subscription")
    assert [b["Trans Number"] for b in bad] == [0]
    out = FN.infer_final(pd.DataFrame({"Remarks (Net amount)": ["", "6212324D0A01"]}), "Redemption")
    assert list(out["Final Status"]) == [S.DEBIT_NOT_REALIZED, S.RECONCILED]


def test_new_dnr_row():
    """Debit Not Realized → new Debits not realized row 'Payment for Trade ref X withheld', +Net, Comments yellow."""
    red = [trade(2660500, "NWCO", -33417.33, S.DEBIT_NOT_REALIZED, desc="Redemption")]
    res = OS.build(ctx([], red=red))
    row = [r for r in res.rows["SGD"]["dnr"] if r.kind == "dnr"][0]
    assert row.vals[F_DESC] == "Payment for Trade ref 2660500 withheld"
    assert row.vals[F_AMT] == 33417.33
    assert OS.F["Comments"] in row.fill
    assert tr_of(row.vals[F_DESC]) == "2660500"


def test_dnr_row_paid_deleted_and_on_summary():
    """Held-back redemption paid today → row deleted and listed among the automatic deletions; not paid → flagged."""
    prev = [os_row(DNR, 50, "NWCO", "", D(2026, 11, 12), D(2026, 11, 18), 33417.33,
                   "Payment for Trade ref 2660500 withheld"),
            os_row(DNR, 51, "NWCO", "", D(2026, 11, 12), D(2026, 11, 18), 100.0,
                   "Payment for Trade ref 2660501 withheld")]
    c = ctx(prev)
    c.dnr = {"paid": [{"TR": "2660500", "Currency": "SGD", "How": "one debit 6212324D0X01"}], "review": []}
    res = OS.build(c)
    assert not [r for r in res.rows["SGD"]["dnr"] if r.src == ("SGD", 50)]
    assert [a for a in res.auto if a[2] == "TR 2660500"]
    kept = [r for r in res.rows["SGD"]["dnr"] if r.src == ("SGD", 51)][0]
    assert OS.F["Description"] in kept.flag


def test_find_dnr_payments():
    """DNR paid: one debit of the amount whose payee fits the name rules; two → pick one; none → waiting; P&R back-fill."""
    prev = pd.DataFrame([os_row(DNR, 50, "NWCO", "", D(2026, 11, 12), D(2026, 11, 18), 1000.0,
                                "Payment for Trade ref 2660500 withheld"),
                         os_row(DNR, 51, "NWCO", "", D(2026, 11, 12), D(2026, 11, 18), 2000.0,
                                "Payment for Trade ref 2660501 withheld"),
                         os_row(DNR, 52, "NWCO", "", D(2026, 11, 12), D(2026, 11, 18), 3000.0,
                                "Payment for Trade ref 2660502 withheld")])
    tee = FakeTee({str(n): {"Dealer Account Number": "DLS0006046", "Registration Agent Code": "", "Account Name": "X"}
                   for n in (2660500, 2660501, 2660502)})
    deb = pd.DataFrame([{"Bank Reference": "D1", "Amount": 1000.0, "Currency": "SGD", "BNF": "HARBOUR TRUST BANK"},
                        {"Bank Reference": "D2", "Amount": 2000.0, "Currency": "SGD", "BNF": "HARBOUR TRUST BANK"},
                        {"Bank Reference": "D3", "Amount": 2000.0, "Currency": "SGD", "BNF": "HARBOUR TRUST BANK"}])
    rules = {"DLS0006046": [("BNF", "HARBOUR TRUST")]}
    out = LT.find_dnr_payments(SD, prev, deb, set(), tee, rules)
    assert [d["TR"] for d in out["paid"]] == ["2660500"] and out["paid"][0]["Bank Reference"] == "D1"
    assert [d["TR"] for d in out["review"]] == ["2660501"]
    assert [d["TR"] for d in out["waiting"]] == ["2660502"]
    fin = pd.DataFrame([{"Trans Number": 2660502, "Final Status": "Reconciled", "Final Remarks": "6212320D0P99"}])
    out = LT.find_dnr_payments(SD, prev, deb, set(), tee, rules, earlier_red=lambda d: fin)
    assert "2660502" in [d["TR"] for d in out["paid"]]


def test_empty_amount():
    """Empty Amount: the commission / exit fee row gets the month-to-date figure (0.00 if none); other rows flagged."""
    prev = [os_row(DNR, 31, "-", "-", None, None, None, "NWDD Exit Fee for Nov 2026"),
            os_row(DNR, 40, "NWPC", "6212320D0A01", D(2026, 11, 14), D(2026, 11, 24), None, "Advance Payment", DEALER)]
    res = OS.build(ctx(prev))
    rows = {r.src: r for r in res.rows["SGD"]["dnr"] if r.src}
    assert rows[("SGD", 31)].kind == "rfee:0.0"
    assert OS.F["Amount"] in rows[("SGD", 40)].flag


def test_dnr_paid_together():
    """Two held-back payments of one dealer paid in one debit (28 Jul: 10,471.30 + 8,895.17 = 19,366.47) → both paid."""
    prev = pd.DataFrame([os_row(DNR, 50, "NWEM", "", D(2026, 11, 12), D(2026, 11, 18), 10471.30,
                                "Payment for Trade ref 2651376 withheld"),
                         os_row(DNR, 51, "NWTF", "", D(2026, 11, 12), D(2026, 11, 18), 8895.17,
                                "Payment for Trade ref 2651377 withheld")])
    tee = FakeTee({str(n): {"Dealer Account Number": "", "Registration Agent Code": "AB50000907", "Account Name": "X"}
                   for n in (2651376, 2651377)})
    deb = pd.DataFrame([{"Bank Reference": "D9", "Amount": 19366.47, "Currency": "SGD",
                         "BNF": "CPF INVESTMENT CLEARING ACCOUNT SG"}])
    out = LT.find_dnr_payments(SD, prev, deb, set(), tee, {"AB50000907": [("BNF", "CPF INVESTMENT")]})
    assert sorted(d["TR"] for d in out["paid"]) == ["2651376", "2651377"] and not out["waiting"]

F_DESC, F_AMT, F_COMM = OS.F["Description"], OS.F["Amount"], OS.F["Comments"]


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
