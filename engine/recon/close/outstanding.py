"""
outstanding.py — roll the previous Daily Outstanding Report forward to today.

The draft is a copy of the previous day's workbook: every tab, column, colour and formula is kept; only the header
(opening / closing balance, statement date) and the two sections of the (SGD) and (USD) tabs change. Cells the
program cannot decide are left empty and painted yellow (a person fills them); rows kept for a person to check are
painted light red. Nothing is guessed.
"""
import re
from copy import copy
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import openpyxl
import pandas as pd
from openpyxl.styles import PatternFill

from .. import statuses as S
from ..subscription import _payer_ok, group_key, parse_text_td
from ..text_utils import clean_spaces
from ..workdays import add_business_days
from .osfile import CNR, COLS, DNR, currency_tabs, eval_amount, find_section, to_date

YELLOW = PatternFill("solid", fgColor="FFFF00")
PINK = PatternFill("solid", fgColor="FFC7CE")
BANK_REF = re.compile(r"^\d{7}[A-Z][0-9A-Z]{3,7}$")
OTHER_SD = re.compile(r"\s*\(Other SD:([^)]*)\)")
OLD_SD = re.compile(r"\s*\(([A-Za-z/ ]*?)\s*S/D\s*(\d{1,2})[- ]([A-Za-z]{3})[a-z]*[- ](\d{4})\)")
OTHER_ITEM = re.compile(r"(\d{1,2}-[A-Za-z]{3}-\d{4})\s+([\d,]+\.\d{2})")
ISIN = re.compile(r"\b([A-Z]{2}[A-Z0-9]{9}\d)\b")
MONTH_ROW = re.compile(r"^(NWDD Exit Fee|Broker commission accumlation|Broker commission accumulation) for (\w{3}) (\d{4})",
                       re.I)
F = {n: i for i, n in enumerate(["Post Date", "Fund", "Transaction Nb", "TD", "SD", "Amount", "Type", "Description",
                                 "Comments", "Age", "Error", "Name Error", "Action"])}


def r2(x) -> float:
    try:
        v = float(x or 0)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if v != v else round(v, 2)        # an empty Amount cell (NaN) counts as 0


def money(x) -> str:
    return f"{x:,.2f}"


@dataclass
class Inputs:
    sd: date
    prev_path: Path
    prev_rows: pd.DataFrame
    sub: pd.DataFrame                      # P&R Subscription with Final Status / Final Remarks (+ Reason of the run)
    red: pd.DataFrame                      # P&R Redemption with Final Status / Final Remarks
    credits: pd.DataFrame                  # Bank Statement Detail Credits up to SD (engine format, Collection flag)
    bank_statement: pd.DataFrame                  # the Bank Statement report (summary rows, debits)
    public: set                            # Singapore public holidays
    tee: object = None                     # ext.tee.TeeStore
    book: object = None                    # subscription.RuleBook
    funds: dict = field(default_factory=dict)
    mapping: object = None                 # ext.mapping.NewModuleMapping
    module_later: dict = field(default_factory=dict)   # {bank ref: [(trans, sd, amount), ...]} from the modules
    late: dict = field(default_factory=dict)           # late.find_late_payments(...)
    late_confirmed: set = field(default_factory=set)   # TRs a person confirmed (ref filled into that SD's P&R)
    dnr: dict = field(default_factory=dict)            # late.find_dnr_payments(...): held-back redemptions paid today
    names: dict = field(default_factory=dict)          # dealer account → wording used in earlier reports
    commission: dict = field(default_factory=dict)     # {(year, month): {"broker": x, "rfee": y}}
    payee: str = "NORTHWIND ASSET MANAGEMENT"


@dataclass
class Row:
    vals: list                    # 13 values (Post Date … Action); formulas kept as text
    src: tuple = None             # (currency, Excel row) of the previous report, None = new row
    fill: set = field(default_factory=set)       # columns painted yellow (to fill)
    flag: set = field(default_factory=set)       # columns painted light red (please check)
    kind: str = ""


@dataclass
class Result:
    rows: dict = field(default_factory=dict)      # {currency: {"cnr": [Row], "dnr": [Row]}}
    changes: list = field(default_factory=list)   # (currency, section, action, ref / TR, amount, detail)
    to_fill: list = field(default_factory=list)
    candidates: list = field(default_factory=list)
    balances: dict = field(default_factory=dict)  # {currency: (opening, closing)}
    totals: dict = field(default_factory=dict)    # {currency: (cnr, dnr, closing, difference)}
    manual: list = field(default_factory=list)    # items the program does not write (e.g. Redemption rejections)
    auto: list = field(default_factory=list)      # rows deleted automatically – shown at the top of the Summary


def _balance(bank_statement: pd.DataFrame, sd: date, currency: str, code: float):
    s = bank_statement[(bank_statement["As of Date"] == sd) & (bank_statement["Data Type"] == "Summary") & (bank_statement["Currency"] == currency)]
    x = s[pd.to_numeric(s["BAI Code"], errors="coerce") == code]["Amount"]
    return r2(x.iloc[0]) if len(x) else None


def _used(sub: pd.DataFrame) -> tuple:
    """{bank ref: amount used today}, {bank ref: [trans]} from the final P&R (CPF/SRS: Gross; others: Net)."""
    used, who = {}, {}
    for _, t in sub[sub["Final Status"] == S.RECONCILED].iterrows():
        ref = clean_spaces(t["Final Remarks"]).upper()
        if not BANK_REF.match(ref):
            continue
        amt = t["Gross Amount"] if clean_spaces(t.get("Registration Agent Code")) else t["Net Amount"]
        used[ref] = r2(used.get(ref, 0) + r2(amt))
        who.setdefault(ref, []).append(str(t["Trans Number"]))
    return used, who


def _tee_row(tee, trans) -> dict:
    t = tee.trade(trans) if tee is not None else None
    if not t:
        return {}
    t = dict(t)
    t["SD"] = t.get("SD (first snapshot)") or t.get("Settlement Date")
    return t


def _dealer_label(ctx: Inputs, t: dict) -> str:
    ac = clean_spaces(t.get("Registration Agent Code")).upper()
    if ac:
        bank = "ALD" if ac.startswith("ALD") else "BRCH" if ac.startswith("BRCH") else "CDR" if ac.startswith("CDR") else ac
        return f"{bank} Agent Bank"
    acct = clean_spaces(t.get("Dealer Account Number")).upper()
    if acct in ctx.names:
        return ctx.names[acct]
    return f"{clean_spaces(t.get('Dealer Name'))} ({acct})" if acct else clean_spaces(t.get("Dealer Name"))


def _fund_text(funds: list) -> str:
    funds = sorted({f for f in funds if f})
    return " / ".join(funds) if len(funds) <= 3 else "Multiple"


def _advance_row(ctx: Inputs, sd: date, ref: str, credit_amount: float, used: float, items: list) -> tuple:
    """New Debits not realized row for one credit and its trades [(trans, sd, amount)]: (Row, note)."""
    infos = [(_tee_row(ctx.tee, tn), tsd, a) for tn, tsd, a in items]
    tds = [i.get("Trade Date") for i, _, _ in infos if i.get("Trade Date")]
    by_sd = {}
    for i, tsd, a in infos:
        s = tsd or i.get("SD")
        by_sd[s] = r2(by_sd.get(s, 0) + a)
    sds = sorted(s for s in by_sd if s)
    near = sds[0] if sds else None
    label = _dealer_label(ctx, infos[0][0]) if infos and infos[0][0] else ""
    others = [s for s in sds if s != near]
    if others:
        label += " (Other SD: " + "; ".join(f"{s:%d-%b-%Y} {money(by_sd[s])}" for s in others) + ")"
    amount = f"={credit_amount}-{used}" if used else credit_amount
    desc = "Partial Advance Payment" if used else "Advance Payment"
    vals = [sd, _fund_text([clean_spaces(i.get("Fund")) for i, _, _ in infos]), ref, min(tds) if tds else None, near,
            amount, "DR", desc, label, None, "-", "-", "-"]
    fill = {F["TD"]} if not tds else set()
    if not near:
        fill.add(F["SD"])
    return Row(vals=vals, fill=fill, kind="advance"), f"{len(items)} trade(s): " + ", ".join(str(t) for t, _, _ in items[:15])


def _allocate(ctx: Inputs, credit, today_trans: set, taken: set) -> tuple:
    """
    Trades of the transaction extract that this advance payment is for: purchases with a later
    SD, the dealer's mapping keywords on the payer, exact amount, ISIN / TD of the text, grouping as the mapping says;
    one answer only. Returns (items, candidates_text).
    """
    if ctx.tee is None or not len(ctx.tee.latest):
        return [], "no transaction extract"
    sd = ctx.sd
    p = ctx.tee.purchases()
    p = p[~p["Trans Number"].astype(int).isin(list(taken))]
    first = ctx.tee.first["Settlement Date"] if len(ctx.tee.first) else pd.Series(dtype=object)
    text = clean_spaces(credit["Text"]).upper()
    isins = set(ISIN.findall(text)) | set(re.findall(r"SG\d{10}", text.replace(" ", "")))
    ttd = parse_text_td(credit["Text"])
    cands = []
    for _, t in p.iterrows():
        tn = int(t["Trans Number"])
        tsd = t.get("SD (first snapshot)") or t["Settlement Date"]
        if tsd is None or not (sd < tsd <= sd + timedelta(days=21)) or str(tn) in today_trans:
            continue
        if clean_spaces(t["Currency"]).upper() != credit["Currency"] or clean_spaces(t["Registration Agent Code"]):
            continue
        if ctx.mapping is not None and ctx.mapping.dealer_of_account(t["Dealer Account Number"]):
            continue                                   # Platform A / Platform B: their breakdown says what is paid
        rule = ctx.book.find(t) if ctx.book is not None else None
        if rule is None or not rule["payer"] or not _payer_ok(rule, credit):
            continue
        if isins and clean_spaces(t["ISIN"]).upper() not in isins:
            continue
        if ttd and ttd != t["Trade Date"]:
            continue
        cands.append((tn, t, tsd, rule))
    amt = r2(credit["Amount"])
    sols = [[c] for c in cands if abs(r2(c[1]["Net Amount"]) - amt) < 0.005]
    if not sols:
        for how in ("rule", "td", "all"):
            groups = {}
            for c in cands:
                tn, t, tsd, rule = c
                if how == "rule":
                    key = group_key(rule, {"Currency": t["Currency"], "Trans Number": tn, "Settlement Date": tsd,
                                           "Trade Date": t["Trade Date"], "Fund": t["Fund"]}, ctx.funds)
                elif how == "td":
                    key = (t["Dealer Account Number"], t["Trade Date"])
                else:
                    key = (t["Dealer Account Number"],)
                groups.setdefault(key, []).append(c)
            sols = [g for g in groups.values() if len(g) > 1 and abs(r2(sum(r2(c[1]["Net Amount"]) for c in g)) - amt) < 0.005]
            if sols:
                break
    text_c = " | ".join(", ".join(f"{c[0]} {c[1]['Fund']} TD {c[1]['Trade Date']:%d %b} SD {c[2]:%d %b} "
                                  f"{money(r2(c[1]['Net Amount']))}" for c in s) for s in sols[:4])
    if len(sols) != 1:
        return [], (f"{len(sols)} possible trade groups: {text_c}" if sols else
                    f"no trade with a later SD in the transaction extract fits ({len(cands)} trade(s) of a dealer "
                    f"whose keywords fit the payer)")
    return [(str(c[0]), c[2], r2(c[1]["Net Amount"])) for c in sols[0]], text_c


def _later_info(ctx: Inputs, ref: str):
    items = ctx.module_later.get(ref)
    return [(str(t), s, r2(a)) for t, s, a in items] if items else None


def _statement_cell(ws) -> str:
    for r in range(1, 15):
        if clean_spaces(ws.cell(r, 1).value).lower().startswith("statement date"):
            return f"$B${r}"
    return "$B$11"


def build(ctx: Inputs) -> Result:
    res = Result()
    sd = ctx.sd
    used, who = _used(ctx.sub)
    rows = ctx.prev_rows
    late_by_tr = {}
    for d in (ctx.late or {}).get("received", []):
        if d["Result"] in ("matched", "review"):
            for tr in d["trs"]:
                late_by_tr[tr] = d
    late_refs = {d["Bank Reference"] for d in late_by_tr.values()}

    for cur in ("SGD", "USD"):
        res.balances[cur] = (_balance(ctx.bank_statement, sd, cur, 10), _balance(ctx.bank_statement, sd, cur, 15))
        cnr, dnr = [], []
        mine = rows[rows["Currency"] == cur] if len(rows) else rows
        log = lambda sec, act, ref, amt, det: res.changes.append((cur, sec, act, ref, amt, det))

        # ---------- Credits not received: previous rows ----------
        refunded = _refunds(ctx, mine, cur)
        for _, r in mine[mine["Section"] == CNR].iterrows():
            src = (cur, int(r["Row"]))
            if _blank(r["Amount"]):
                cnr.append(Row(vals=None, src=src, flag={F["Amount"]}))
                log(CNR, "KEPT – Amount is empty", r["TR"] or "-", 0.0, f"{r['Description']} – fill in the amount")
                continue
            desc, comm = str(r["Description"] or ""), str(r["Comments"] or "")
            tr = r["TR"]
            if "rejection" in desc.lower():
                due = _due(comm, sd)
                if r["Row"] in refunded:
                    log(CNR, "deleted (refund verified)", f"TR {tr}", r["Amount"], refunded[r["Row"]])
                    continue
                if due and due <= sd:
                    log(CNR, "KEPT – due, refund not found yet", f"TR {tr}", r["Amount"],
                        f"due {due:%d %b}; no collection-account transfer of {r['Fund']} includes it today")
                    cnr.append(Row(vals=None, src=src, flag={F["Comments"]}))
                    continue
                cnr.append(Row(vals=None, src=src))
                continue
            if tr and tr in late_by_tr:
                d = late_by_tr[tr]
                if d["Result"] == "matched" or tr in ctx.late_confirmed:
                    how = (f"{d['Bank Reference']} on {d['Received']:%d %b}" +
                           (f" ({d['Date note']})" if d.get("Date note") else "") +
                           ("" if d["Result"] == "matched" else f"; confirmed in the P&R of SD {d['SD']:%d %b}"))
                    log(CNR, "deleted – late payment received", f"TR {tr}", r["Amount"], how)
                    res.auto.append((cur, "Credits not received – late payment received", f"TR {tr}", r["Amount"], how))
                    continue
                log(CNR, "KEPT – late payment found, please confirm", f"TR {tr}", r["Amount"],
                    f"{d['Bank Reference']}: fill it into the P&R of SD {d['SD']:%d %b} (Remarks + Status Reconciled) "
                    f"to confirm" + (f" – {d['Note']}" if d.get("Note") else ""))
                cnr.append(Row(vals=None, src=src, flag={F["Comments"]}))
                continue
            cnr.append(Row(vals=None, src=src))

        # ---------- Credits not received: new rows ----------
        subc = ctx.sub[ctx.sub["Currency"].astype(str).str.upper() == cur]
        for _, t in subc[subc["Final Status"].isin([S.REJECTED, S.CREDIT_NOT_RECEIVED])].iterrows():
            tn, fund, td = str(t["Trans Number"]), clean_spaces(t["Fund"]), t["Trade Date"]
            if t["Final Status"] == S.REJECTED:
                rdate, reason = _reversal(ctx, tn)
                back = add_business_days(rdate, 4, ctx.public) if rdate else None
                amt = -r2(t["Net Amount"])
                desc = f"Subscription Trade Rejection (TR {tn})"
                comm = (f"Trade rejection from agent bank TD {rdate:%d-%b-%Y} due to {reason}. Amount to be "
                        f"transferred back from the custodian to the bank account on {back:%d %b}") if rdate else ""
                row = Row(vals=[sd, fund, None, td, sd, amt, "CR", desc, comm, None, "-", "-", "-"], kind="rejection",
                          fill=set() if rdate else {F["Comments"]})
                log(CNR, "new – rejection", f"TR {tn}", amt, f"reversal {rdate}; back {back}" if rdate else
                    "reversal date not in the transaction extract – fill the Comments")
            else:
                ac = clean_spaces(t.get("Registration Agent Code")).upper()
                amt = -r2(t["Gross Amount"] if ac.endswith("OA") else t["Net Amount"])
                desc = f"Non Receipt of Subscription Trade (TR {tn}) monies"
                comm = _late_comment(ctx, t)
                row = Row(vals=[sd, fund, None, td, sd, amt, "CR", desc, comm, None, "-", "-", "-"], kind="late")
                log(CNR, "new – late payment", f"TR {tn}", amt, comm)
            cnr.append(row)
        if cur == "SGD":
            for _, t in ctx.red[ctx.red["Final Status"] == S.REJECTED].iterrows():
                res.manual.append(f"Redemption {t['Trans Number']} {t.get('Fund')} {money(r2(t['Net Amount']))} is "
                                  f"Rejected – add it to the Outstanding Report by hand")

        # ---------- Debits not realized: previous rows ----------
        payee = _payee_debits(ctx, sd)
        seen_months = set()
        dnr_paid = {d["TR"]: d for d in (ctx.dnr or {}).get("paid", []) if d.get("Currency", cur) == cur}
        dnr_review = {d["TR"]: d for d in (ctx.dnr or {}).get("review", []) if d.get("Currency", cur) == cur}
        prev_dnr = mine[mine["Section"] == DNR]
        refs_prev = prev_dnr["Transaction Nb"].map(lambda v: clean_spaces(v).upper())
        ref_total = prev_dnr.groupby(refs_prev)["Amount"].sum().map(r2).to_dict()   # one credit split over rows
        ref_rows = refs_prev.value_counts().to_dict()
        for _, r in prev_dnr.iterrows():
            src = (cur, int(r["Row"]))
            desc = clean_spaces(r["Description"])
            m = MONTH_ROW.match(desc)
            if m and cur == "SGD":
                kind = "rfee" if desc.upper().startswith("NWDD") else "broker"
                mon = datetime.strptime(f"{m.group(2)} {m.group(3)}", "%b %Y")
                key = (mon.year, mon.month)
                seen_months.add(key)
                amt_prev = r2(r["Amount"])
                new = ctx.commission.get(key, {}).get(kind)
                value = new if new is not None else amt_prev
                if key < (sd.year, sd.month) and payee:
                    hits = [d for d in payee if abs(d[1] - value) < 0.005]
                    if len(hits) == 1:
                        log(DNR, f"deleted – {'exit fee' if kind == 'rfee' else 'commission'} paid", hits[0][0],
                            value, f"one debit to {ctx.payee} of {money(value)} ({desc})")
                        res.auto.append((cur, f"{desc} – paid", hits[0][0], value,
                                         f"one debit to {ctx.payee} of {money(value)}"))
                        continue
                    log(DNR, "KEPT – payment to the manager is not exactly one debit of this amount", "", value,
                        f"{desc}: debits today " + ", ".join(f"{a} {money(b)}" for a, b in payee))
                    row = Row(vals=None, src=src, flag={F["Amount"]}, kind=kind)
                    if new is not None and abs(new - amt_prev) > 0.004:
                        row.vals, row.kind = ["__keep__"], f"{kind}:{new}"
                    dnr.append(row)
                    continue
                row = Row(vals=None, src=src, kind=kind)
                if _blank(r["Amount"]):
                    row.vals, row.kind = ["__keep__"], f"{kind}:{new if new is not None else 0.0}"
                    log(DNR, "filled – the Amount was empty", "", new or 0.0, f"{desc}: month to date")
                    dnr.append(row)
                    continue
                if new is not None and abs(new - amt_prev) > 0.004:
                    row.vals = ["__keep__"]
                    row.kind = f"{kind}:{new}"
                    log(DNR, f"updated – {'NWDD exit fee' if kind == 'rfee' else 'broker commission'}", "", new,
                        f"{desc}: was {money(amt_prev)}")
                dnr.append(row)
                continue
            dm = DNR_ROW.search(desc)
            if dm:                                         # held-back redemption payment
                tr = dm.group(1)
                d = dnr_paid.get(tr)
                if d is not None:
                    log(DNR, "deleted – redemption paid", f"TR {tr}", r["Amount"], d["How"])
                    res.auto.append((cur, "Debits not realized – redemption paid", f"TR {tr}", r["Amount"], d["How"]))
                    continue
                d = dnr_review.get(tr)
                dnr.append(Row(vals=None, src=src, flag={F["Description"]}))
                log(DNR, "KEPT – redemption payment still held back" if d is None else "KEPT – a debit may be this payment",
                    f"TR {tr}", r["Amount"], d["How"] if d is not None else
                    "no payment found today – delete it when paid (or fill the ref + Reconciled into that SD's P&R)")
                continue
            if _blank(r["Amount"]):
                dnr.append(Row(vals=None, src=src, flag={F["Amount"]}))
                log(DNR, "KEPT – Amount is empty", clean_spaces(r["Transaction Nb"]) or "-", 0.0, f"{desc} – fill in the amount")
                continue
            ref = clean_spaces(r["Transaction Nb"]).upper().replace(".0", "")
            rsd = r["SD (date)"]
            if re.fullmatch(r"\d{6,8}", ref) and rsd is not None:
                # the team sometimes writes the Trans Number instead of the bank ref (USD tab): that trade settles today
                hit = ctx.sub[(ctx.sub["Trans Number"].astype(str).str.replace(r"\.0$", "", regex=True) == ref)
                              & (ctx.sub["Final Status"] == S.RECONCILED)]
                if len(hit) and abs(r2(hit["Net Amount"].sum()) - r2(r["Amount"])) < 0.005:
                    log(DNR, "deleted (verified by Trans Number)", ref, r["Amount"],
                        f"trade {ref} settles today with {hit.iloc[0]['Final Remarks']}")
                    continue
            if not BANK_REF.match(ref) or rsd is None:
                dnr.append(Row(vals=None, src=src))
                if desc and not desc.upper().startswith(FIXED_ROWS):
                    log(DNR, "KEPT – no bank ref, the program cannot verify it", ref or "-", r["Amount"],
                        f"{desc[:60]} – check by hand whether it is cleared today")
                continue
            amt = r2(r["Amount"])
            u = used.get(ref, 0.0)
            ws_ = ", ".join(who.get(ref, []))
            split = ref_rows.get(ref, 1) > 1 and u and abs(u - ref_total.get(ref, amt)) < 0.005
            if u and (abs(u - amt) < 0.005 or split):   # used up today: delete only when SD, Fund and dealer agree
                probs, cols = _three_checks(r, ctx.sub[ctx.sub["Trans Number"].astype(str).isin(who.get(ref, []))],
                                            sd, split)        #
                if not probs:
                    log(DNR, "deleted (verified: amount, SD, Fund, dealer)", ref, amt,
                        f"P&R trades {ws_} use this ref, total {money(u)}")
                    continue
                dnr.append(Row(vals=None, src=src, flag=cols))
                log(DNR, "KEPT – used up today but " + " / ".join(p.split(" ")[0] for p in probs) + " differ",
                    ref, amt, f"P&R trades {ws_} use this ref, total {money(u)}; " + "; ".join(probs) +
                    " – check, then delete by hand")
                continue
            if 0 < u < amt and rsd <= sd:
                row = _roll_partial(ctx, r, src, ref, amt, u, ws_, res, cur)
                dnr.append(row)
                continue
            if rsd == sd:
                if 0 < u < amt:
                    row = _roll_partial(ctx, r, src, ref, amt, u, ws_, res, cur)
                    dnr.append(row)
                    continue
                dnr.append(Row(vals=None, src=src, flag={F["Amount"], F["SD"]}))
                log(DNR, "KEPT – SD today but " + ("amount differs" if u else "ref not used in the P&R"), ref, amt,
                    f"used today {money(u)} by {ws_}" if u else "check: was this advance payment used today?")
                continue
            if rsd < sd:
                dnr.append(Row(vals=None, src=src, flag={F["SD"]}))
                log(DNR, "KEPT – SD already passed", ref, amt, f"SD {rsd:%d %b}" + (f"; used today {money(u)}" if u else ""))
                continue
            if u:
                log(DNR, "KEPT – ref used today but SD later", ref, amt, f"used {money(u)} by {ws_}")
                dnr.append(Row(vals=None, src=src, flag={F["SD"]}))
                continue
            dnr.append(Row(vals=None, src=src))

        # new month rows for commission / exit fee
        if cur == "SGD":
            for key in sorted(ctx.commission):
                if key != (sd.year, sd.month) or key in seen_months or not ctx.commission[key].get("rows", 1):
                    continue                          # a new month's rows appear once, for the current month,
                                                      # on the first day a trade of that month settles
                vals = ctx.commission[key]
                mon = date(key[0], key[1], 1)
                for kind, text in (("rfee", f"NWDD Exit Fee for {mon:%b %Y}"),
                                   ("broker", f"Broker commission accumlation for {mon:%b %Y}")):
                    row = Row(vals=[sd, None, None, None, None, vals.get(kind, 0.0), "DR", text,
                                    "Record kept in separate file", f"Daily Accumulation for the month of {mon:%b %Y}",
                                    "-", "-", "-"], kind="new-month:" + kind)
                    pos = _month_insert_pos(dnr, kind)
                    dnr.insert(pos, row)
                    log(DNR, "new month row", "", vals.get(kind, 0.0), text)

        # new rows: redemptions whose payment is held back
        redc = ctx.red[ctx.red["Currency"].astype(str).str.upper() == cur] if len(ctx.red) else ctx.red
        for _, t in redc[redc["Final Status"] == S.DEBIT_NOT_REALIZED].iterrows() if len(redc) else []:
            tn = str(t["Trans Number"]).replace(".0", "")
            amt = abs(r2(t["Net Amount"]))
            dnr.append(Row(vals=[sd, clean_spaces(t["Fund"]), None, t["Trade Date"], sd, amt, "DR",
                                 f"Payment for Trade ref {tn} withheld", None, None, "-", "-", "-"],
                           fill={F["Comments"]}, kind="dnr"))
            log(DNR, "new – debit not realized", f"TR {tn}", amt, "redemption payment held back – write the reason "
                "in Comments (yellow)")

        # reverse check: early money used today that the previous report did not hold
        prev_refs = {clean_spaces(v).upper() for v in mine.loc[mine["Section"] == DNR, "Transaction Nb"]} if len(mine) else set()
        cr = ctx.credits[ctx.credits["Currency"] == cur]
        for ref, u in used.items():
            hit = cr[cr["Bank Reference"].str.upper() == ref]
            if len(hit) and hit.iloc[0]["As of Date"] < sd and ref not in prev_refs:
                log(DNR, "CHECK – early payment used today, not in the previous report", ref, u,
                    f"credit {hit.iloc[0]['As of Date']:%d %b}")

        # ---------- Debits not realized: new advance payments ----------
        today_trans = {str(int(float(x))) for x in ctx.sub["Trans Number"] if str(x).replace(".0", "").isdigit()}
        taken = set()
        for _, c in cr[(cr["As of Date"] == sd) & (~cr["Collection"].astype(bool))].iterrows():
            ref = clean_spaces(c["Bank Reference"]).upper()
            if ref in {clean_spaces(x).upper() for x in late_refs}:
                continue
            u = r2(used.get(ref, 0))
            amount = r2(c["Amount"])
            remain = r2(amount - u)
            if remain <= 0.005:
                continue
            items = _later_info(ctx, c["Bank Reference"])
            note = ""
            if items and abs(r2(sum(a for _, _, a in items)) - remain) < 0.01:
                how = "listing / breakdown"
            else:
                items, note = _allocate(ctx, c, today_trans, taken)
                how = "transaction extract"
            if items:
                taken |= {int(t) for t, _, _ in items if str(t).isdigit()}
                row, det = _advance_row(ctx, sd, c["Bank Reference"], amount, u, items)
                dnr.append(row)
                log(DNR, "new – " + ("partial " if u else "") + f"advance ({how})", c["Bank Reference"], remain, det)
                continue
            vals = [sd, None, c["Bank Reference"], None, None, f"={amount}-{u}" if u else amount, "DR",
                    "Partial Advance Payment" if u else "Advance Payment", None, None, "-", "-", "-"]
            dnr.append(Row(vals=vals, fill={F["Fund"], F["TD"], F["SD"], F["Comments"]}, kind="advance"))
            res.to_fill.append(f"{cur} {c['Bank Reference']} {money(remain)} (payer {c['Payer']}): {note}")
            res.candidates.append((cur, c["Bank Reference"], remain, c["Payer"], note))
            log(DNR, "new – TO FILL", c["Bank Reference"], remain, note)
        res.rows[cur] = {"cnr": cnr, "dnr": dnr}
    _totals(ctx, res)
    return res


def _month_insert_pos(dnr: list, kind: str) -> int:
    pos = None
    for i, row in enumerate(dnr):
        if row.kind.split(":")[0] == kind or row.kind == "new-month:" + kind:
            pos = i + 1
    if pos is None:
        for i, row in enumerate(dnr):
            if row.kind.split(":")[0] in ("rfee", "broker") or row.kind.startswith("new-month"):
                pos = i + 1
    return pos if pos is not None else min(2, len(dnr))


def _payee_debits(ctx: Inputs, sd: date) -> list:
    c = ctx.bank_statement
    x = c[(c["As of Date"] == sd) & c["Data Type"].astype(str).str.contains("Debit", case=False)]
    x = x[x["Text"].astype(str).str.upper().str.replace(r"\s+", " ", regex=True).str.contains(ctx.payee.upper())]
    return [(clean_spaces(r["Bank Reference"]), r2(r["Amount"])) for _, r in x.iterrows()]


def _due(comm, sd):
    m = re.search(r"on (\d{1,2}) ([A-Za-z]{3})", str(comm or ""))
    if not m:
        return None
    try:
        d = datetime.strptime(f"{m.group(1)} {m.group(2)} {sd.year}", "%d %b %Y").date()
    except ValueError:
        return None
    return d.replace(year=d.year - 1) if d > sd + timedelta(days=200) else d


EXCHANGE = re.compile(r"exchange|transfer", re.I)   # the same test as settlement.py


def _cash_redemptions(ctx: Inputs, fund: str, cur: str) -> float:
    """
    The fund's redemptions paid in cash today (Net), as the custodian's collection transfer covers them.
    Exchanges and transfers move units from one fund to another without paying cash, so they are left out
.
    """
    red = ctx.red[(ctx.red["Fund"].astype(str).str.upper() == fund.upper())
                  & (ctx.red["Currency"].astype(str).str.upper() == cur)]
    if "Trans Type Desc" in red:
        red = red[~red["Trans Type Desc"].fillna("").astype(str).str.contains(EXCHANGE)]
    return r2(pd.to_numeric(red["Net Amount"], errors="coerce").abs().sum())


def _refunds(ctx: Inputs, rows: pd.DataFrame, cur: str) -> dict:
    """
    Rejection refunds received today: the custodian adds them to that fund's collection-account transfer.
    For each fund with rejection rows still open: collection transfer − the fund's P&R redemptions (Net) = the total of
    some of its open rejections (earliest due dates first). Any day counts (refunds sometimes come a day early or late).
    Returns {Excel row of the report: note}.
    """
    out = {}
    if rows is None or rows.empty:
        return out
    rej = rows[(rows["Section"] == CNR) & rows["Description"].astype(str).str.contains("Rejection", case=False)]
    if rej.empty:
        return out
    transfers = [r2(a) for a in ctx.credits[(ctx.credits["As of Date"] == ctx.sd) & ctx.credits["Collection"].astype(bool)
                                      & (ctx.credits["Currency"] == cur)]["Amount"]]
    used_transfers = set()
    for fund, g in rej.groupby(rej["Fund"].astype(str).str.split().str[0].str.upper()):
        red_total = _cash_redemptions(ctx, fund, cur)
        items = sorted(((_due(c, ctx.sd) or ctx.sd, int(rw), abs(r2(a))) for c, rw, a in
                        zip(g["Comments"], g["Row"], g["Amount"])))
        for n in range(len(items), 0, -1):                 # the n earliest-due rejections of this fund
            part = items[:n]
            want = r2(red_total + sum(a for _, _, a in part))
            hit = [k for k, a in enumerate(transfers) if k not in used_transfers and abs(a - want) < 0.005]
            if hit:
                used_transfers.add(hit[0])
                for d, rw, a in part:
                    out[rw] = (f"Collection transfer {money(want)} = {fund} redemptions {money(red_total)} + refunds "
                               f"{money(sum(x for _, _, x in part))}" + (f" (due {d:%d %b})" if d != ctx.sd else ""))
                break
    return out


def _collection_verify(ctx: Inputs, fund: str, amount: float, rows: pd.DataFrame, due: date, cur: str = "SGD") -> tuple:
    """Rejection refund: that fund's collection transfer − its P&R redemptions = refunds due."""
    if due != ctx.sd:
        return False, f"due date {due:%d %b} has passed (not today) – check by hand"
    transfers = ctx.credits[(ctx.credits["As of Date"] == ctx.sd) & ctx.credits["Collection"].astype(bool)
                     & (ctx.credits["Currency"] == cur)]
    red_total = _cash_redemptions(ctx, fund, cur)
    due_rows = rows[(rows["Section"] == CNR) & rows["Description"].astype(str).str.contains("Rejection", case=False)
                    & rows["Fund"].astype(str).str.upper().str.startswith(fund.upper())]
    due_total = 0.0
    for _, r in due_rows.iterrows():
        m = re.search(r"on (\d{1,2}) ([A-Za-z]{3})", str(r["Comments"] or ""))
        if m:
            try:
                d = datetime.strptime(f"{m.group(1)} {m.group(2)} {ctx.sd.year}", "%d %b %Y").date()
            except ValueError:
                continue
            if d == ctx.sd:
                due_total = r2(due_total + abs(r2(r["Amount"])))
    want = r2(red_total + due_total)
    hit = [a for a in transfers["Amount"] if abs(r2(a) - want) < 0.005]
    if hit:
        return True, f"Collection transfer {money(want)} = {fund} redemptions {money(red_total)} + refunds {money(due_total)}"
    return False, f"no collection transfer of {money(want)} ({fund} redemptions {money(red_total)} + refunds {money(due_total)})"


def _reversal(ctx: Inputs, tn: str) -> tuple:
    tee = ctx.tee
    try:
        n = int(tn)
    except ValueError:
        return None, ""
    if tee is None or not len(tee.reversals) or n not in tee.reversals.index:
        return None, ""
    r = tee.reversals.loc[n]
    d = r.get("Transaction Process Date")
    d = d if isinstance(d, date) else to_date(d)
    return d, clean_spaces(r.get("Reversal Code Description")).lower() or "insufficient funds"


def _late_comment(ctx: Inputs, t) -> str:
    ac = clean_spaces(t.get("Registration Agent Code")).upper()
    reason = str(t.get("Reason") or "")
    if ac:
        bank = "ALD" if ac.startswith("ALD") else "BRCH" if ac.startswith("BRCH") else "CDR" if ac.startswith("CDR") else ac
        pay = add_business_days(t["Trade Date"], 3, ctx.public)
        return f"Monies to be received from {bank} Agent Bank on {pay:%d %b %Y}"
    m = re.search(r"pays this trade on (\d{1,2} [A-Za-z]{3})", reason)
    acct = clean_spaces(t.get("Dealer Account Number")).upper()
    name = ctx.names.get(acct) or f"{clean_spaces(t.get('Dealer Name'))} ({acct})"
    if m:
        d = datetime.strptime(f"{m.group(1)} {ctx.sd.year}", "%d %b %Y").date()
        if d < ctx.sd - timedelta(days=200):
            d = d.replace(year=d.year + 1)
        return f"Monies to be received from {name} on {d:%d %b %Y}"
    return f"Late payment from {name}. Following up with broker."


FIXED_ROWS = ("FLOAT", "PROVIDER FLOAT", "PAYMENT WITHHELD", "REFUND SETTLEMENT", "CAPITAL GAINS")
DNR_ROW = re.compile(r"Payment for Trade ref\s*(\d{6,8})\s*withheld", re.I)
CODE = re.compile(r"\b([A-Z]{3}\d{7})\b")
NAME_SKIP = {"PTE", "LTD", "BANK", "NOMINEES", "PRIVATE", "LIMITED", "THE", "CORPORATION", "COMPANY"}


def _blank(v) -> bool:
    return v is None or (isinstance(v, float) and v != v) or (isinstance(v, str) and not v.strip())


def _three_checks(r, trades: pd.DataFrame, sd: date, split: bool) -> tuple:
    """
    An advance row used up today is deleted only when (backtest: 822 of 843 rows pass, the other 21
    are real slips in the report): row SD = today; Fund (not checked when 'Multiple' / empty) covers the trades' funds
    (a ref split over rows: the row's funds are among the trades'); Comments name the dealer – CPF: the agent bank;
    others: the dealer account code or the main word of the dealer name. Returns (problems, columns to flag).
    """
    probs, cols = [], set()
    if r["SD (date)"] != sd:
        probs.append(f"SD row {r['SD (date)']:%d %b} vs today" if r["SD (date)"] else "SD empty")
        cols.add(F["SD"])
    fund = clean_spaces(r["Fund"]).upper()
    tf = {clean_spaces(x).upper() for x in trades["Fund"]}
    if fund and "MULTIPLE" not in fund:
        toks = set(re.findall(r"[A-Z0-9]{3,5}", fund))
        ok = toks <= tf if split else tf <= toks
        if not ok:
            probs.append(f"Fund row '{r['Fund']}' vs trades {' / '.join(sorted(tf))}")
            cols.add(F["Fund"])
    comm = clean_spaces(r["Comments"]).upper()
    agents = {clean_spaces(x).upper() for x in trades.get("Registration Agent Code", []) if clean_spaces(x)}
    if agents:
        banks = {a[:3] if a.startswith(("ALD", "CDR")) else "BRCH" for a in agents}
        ok = "AGENT" in comm and all(b in comm for b in banks)
        want = " / ".join(sorted(b + " Agent Bank" for b in banks))
    else:
        codes = {clean_spaces(x).upper() for x in trades.get("Dealer Account Number", []) if clean_spaces(x)}
        words = set()
        for n in trades.get("Dealer Name", []):
            w = [x for x in re.findall(r"[A-Z]{4,}", clean_spaces(n).upper()) if x not in NAME_SKIP]
            if w:
                words.add(w[0])
        ok = bool(set(CODE.findall(comm)) & codes) or any(w in comm for w in words)
        want = " / ".join(sorted(codes))
    if not ok:
        probs.append(f"Dealer Comments '{clean_spaces(r['Comments'])[:50]}' vs trades {want}")
        cols.add(F["Comments"])
    return probs, cols


def _fund_td_mismatch(ctx: Inputs, r, trans: list) -> str:
    t = ctx.sub[ctx.sub["Trans Number"].astype(str).isin(trans)]
    if t.empty:
        return ""
    fund_text = clean_spaces(r["Fund"]).upper()
    notes = []
    if "MULTIPLE" not in fund_text:
        miss = sorted({f for f in t["Fund"].astype(str).str.upper() if f not in fund_text})
        if miss:
            notes.append(f"row fund '{r['Fund']}' vs trades {', '.join(miss)}")
    td = r["TD (date)"]
    if td and td not in set(t["Trade Date"]):
        notes.append(f"row TD {td:%d %b} vs trades {', '.join(sorted({f'{d:%d %b}' for d in t['Trade Date']}))}")
    return "; ".join(notes)


def _roll_partial(ctx: Inputs, r, src, ref, amt, u, who_text, res, cur) -> Row:
    """An advance payment partly used today: amount reduced, next SD, TD and Comments updated."""
    typed = r["Amount Typed"]
    base = typed[1:] if isinstance(typed, str) and typed.startswith("=") else f"{amt}"
    formula = f"={base}-{u}"
    items = _later_info(ctx, ref)
    comm = clean_spaces(r["Comments"])
    label = OTHER_SD.sub("", comm).strip()
    remain = r2(amt - u)
    vals = ["__keep__"]
    row = Row(vals=vals, src=src, kind="partial")
    upd = {"Amount": formula}
    if items and abs(r2(sum(a for _, _, a in items)) - remain) < 0.01:
        infos = [(_tee_row(ctx.tee, tn), s, a) for tn, s, a in items]
        by_sd = {}
        for i, s, a in infos:
            s = s or i.get("SD")
            by_sd[s] = r2(by_sd.get(s, 0) + a)
        sds = sorted(s for s in by_sd if s)
        tds = [i.get("Trade Date") for i, _, _ in infos if i.get("Trade Date")]
        upd["SD"] = sds[0] if sds else None
        upd["TD"] = min(tds) if tds else r["TD (date)"]
        upd["Fund"] = _fund_text([clean_spaces(i.get("Fund")) for i, _, _ in infos])
        others = sds[1:]
        upd["Comments"] = label + (" (Other SD: " + "; ".join(f"{s:%d-%b-%Y} {money(by_sd[s])}" for s in others) + ")"
                                   if others else "")
        how = "remaining trades from the listing / breakdown"
    else:
        m = OTHER_SD.search(comm)
        got = OTHER_ITEM.findall(m.group(1)) if m else []
        if got:
            nxt = datetime.strptime(got[0][0], "%d-%b-%Y").date()
            upd["SD"] = nxt
            rest = got[1:]
            upd["Comments"] = label + (" (Other SD: " + "; ".join(f"{d} {a}" for d, a in rest) + ")" if rest else "")
            row.fill |= {F["TD"]}
            how = "next SD from the Comments; TD to check"
        elif OLD_SD.search(comm):
            mm = OLD_SD.search(comm)
            try:
                upd["SD"] = datetime.strptime(f"{mm.group(2)} {mm.group(3)} {mm.group(4)}", "%d %b %Y").date()
            except ValueError:
                upd["SD"] = None
            if mm.group(1) and mm.group(1).upper() != "MULTIPLE":
                upd["Fund"] = mm.group(1).strip()
            upd["Comments"] = OLD_SD.sub("", comm).strip()
            row.fill |= {F["TD"]} | ({F["SD"]} if upd["SD"] is None else set())
            how = "next SD from the Comments (older wording 'S/D'); TD to check"
        else:
            row.fill |= {F["SD"], F["TD"]}
            how = "remaining trades unknown – fill SD / TD"
            res.to_fill.append(f"{cur} {ref}: partly used today ({money(u)} by {who_text}); {money(remain)} left – fill SD / TD")
    row.kind = "partial"
    row.vals = upd
    res.changes.append((cur, DNR, "partial – amount reduced", ref, remain, f"used today {money(u)} by {who_text}; {how}"))
    return row


def _row_amount(prev_rows: pd.DataFrame, cur: str, row: Row):
    if row.src is not None and (row.vals is None or row.vals == ["__keep__"] or isinstance(row.vals, dict)):
        if isinstance(row.vals, dict) and "Amount" in row.vals:
            return eval_amount(row.vals["Amount"]) or 0.0
        if row.kind.startswith(("broker:", "rfee:")):
            return float(row.kind.split(":")[1])
        hit = prev_rows[(prev_rows["Currency"] == row.src[0]) & (prev_rows["Row"] == row.src[1])]
        return r2(hit.iloc[0]["Amount"]) if len(hit) else 0.0
    v = row.vals[F["Amount"]]
    return eval_amount(v) or 0.0


def _totals(ctx: Inputs, res: Result):
    for cur, secs in res.rows.items():
        cn = r2(sum(_row_amount(ctx.prev_rows, cur, r) for r in secs["cnr"]))
        dn = r2(sum(_row_amount(ctx.prev_rows, cur, r) for r in secs["dnr"]))
        closing = res.balances[cur][1]
        res.totals[cur] = (cn, dn, closing, r2(cn + dn - closing) if closing is not None else None)


# ======================= writing the draft =======================
def _snap(ws, r):
    return dict(h=ws.row_dimensions[r].height,
                cells=[(copy(ws.cell(r, c).font), copy(ws.cell(r, c).fill), copy(ws.cell(r, c).border),
                        copy(ws.cell(r, c).alignment), ws.cell(r, c).number_format, copy(ws.cell(r, c).protection))
                       for c in range(1, COLS + 1)])


def _put(ws, r, st):
    ws.row_dimensions[r].height = st["h"]
    for c, (fo, fi, bo, al, nf, pr) in enumerate(st["cells"], 1):
        cell = ws.cell(r, c)
        cell.font, cell.fill, cell.border, cell.alignment, cell.number_format, cell.protection = \
            copy(fo), copy(fi), copy(bo), copy(al), nf, copy(pr)


def _xl(v):
    if isinstance(v, date) and not isinstance(v, datetime):
        return datetime(v.year, v.month, v.day)
    return v


def write(ctx: Inputs, res: Result, out_path: Path) -> Path:
    wb = openpyxl.load_workbook(ctx.prev_path)
    tabs = currency_tabs(wb)
    sgd = tabs.get("SGD")
    # style templates (SGD tab) for new rows of any tab
    tmpl = {}
    if sgd is not None:
        c = find_section(sgd, CNR)
        d = find_section(sgd, DNR)
        if c and c.rows:
            tmpl["cnr"] = _snap(sgd, c.rows[0])
        if d and d.rows:
            adv = [r for r in d.rows if clean_spaces(sgd.cell(r, d.columns.get("Description", 8)).value).startswith("Advance")]
            tmpl["dnr"] = _snap(sgd, adv[0] if adv else d.rows[-1])
            fixed = [r for r in d.rows if MONTH_ROW.match(clean_spaces(sgd.cell(r, d.columns.get("Description", 8)).value))]
            tmpl["month"] = _snap(sgd, fixed[0]) if fixed else tmpl["dnr"]
    for cur, ws in tabs.items():
        if cur not in res.rows:
            continue
        cnr_sec, dnr_sec = find_section(ws, CNR), find_section(ws, DNR)
        if cnr_sec is None or dnr_sec is None:
            continue
        stmt = _statement_cell(ws)
        styles = {r: _snap(ws, r) for r in range(1, ws.max_row + 1)}
        keep = {r: [ws.cell(r, c).value for c in range(1, COLS + 1)] for r in range(1, ws.max_row + 1)}
        cols = dnr_sec.columns
        cmap = {name: cols.get(name, i + 1) for name, i in F.items()}
        last_old = ws.max_row
        ws.delete_rows(cnr_sec.header_row + 1, ws.max_row - cnr_sec.header_row)
        r = cnr_sec.header_row + 1

        def put_row(row: Row, template_key):
            nonlocal r
            if row.src is not None:
                _put(ws, r, styles[row.src[1]])
                vals = list(keep[row.src[1]])
                if isinstance(row.vals, dict):
                    for name, v in row.vals.items():
                        vals[cmap[name] - 1] = v
                if row.kind.startswith(("broker:", "rfee:")):
                    vals[cmap["Amount"] - 1] = float(row.kind.split(":")[1])
            else:
                st = tmpl.get(template_key) or tmpl.get("dnr")
                if st:
                    _put(ws, r, st)
                vals = [None] * COLS
                for name, i in F.items():
                    vals[cmap[name] - 1] = row.vals[i]
            for c in range(1, COLS + 1):
                ws.cell(r, c).value = _xl(vals[c - 1])
            age = vals[cmap["Age"] - 1]
            if isinstance(age, str) and age.startswith("="):
                ws.cell(r, cmap["Age"]).value = (f"=A{r}-{stmt}" if re.match(r"^=A\d+", age) else f"=E{r}-{stmt}")
            elif row.src is None and not row.kind.startswith("new-month"):
                ws.cell(r, cmap["Age"]).value = f"=E{r}-{stmt}"
            for i in row.fill:
                ws.cell(r, cmap[list(F)[i]]).fill = YELLOW
            for i in row.flag:
                ws.cell(r, cmap[list(F)[i]]).fill = PINK
            r += 1

        first = r
        for row in res.rows[cur]["cnr"]:
            put_row(row, "cnr")
        _put(ws, r, styles[cnr_sec.sub_row])
        for c, v in enumerate(keep[cnr_sec.sub_row], 1):
            ws.cell(r, c).value = v
        ws.cell(r, cnr_sec.columns.get("Amount", 6)).value = f"=SUM(F{first}:F{r - 1})" if r > first else 0
        r += 1
        for k in range(cnr_sec.sub_row + 1, dnr_sec.header_row + 1):
            _put(ws, r, styles[k])
            for c, v in enumerate(keep[k], 1):
                ws.cell(r, c).value = v
            r += 1
        first = r
        for row in res.rows[cur]["dnr"]:
            put_row(row, "month" if row.kind.startswith("new-month") else "dnr")
        _put(ws, r, styles[dnr_sec.sub_row])
        for c, v in enumerate(keep[dnr_sec.sub_row], 1):
            ws.cell(r, c).value = v
        ws.cell(r, dnr_sec.columns.get("Amount", 6)).value = f"=SUM(F{first}:F{r - 1})" if r > first else 0
        for k in range(dnr_sec.sub_row + 1, last_old + 1):         # anything below the last sub total (rare)
            r += 1
            _put(ws, r, styles[k])
            for c, v in enumerate(keep[k], 1):
                ws.cell(r, c).value = v
        for rr in range(r + 1, last_old + 1):
            ws.row_dimensions[rr].height = None
        op, cl = res.balances[cur]
        for rr in range(1, cnr_sec.title_row):
            a = clean_spaces(ws.cell(rr, 1).value)
            if a.lower().startswith("opening balance") and op is not None:
                ws.cell(rr, 1).value = f"Opening Balance ({cur}): {op:,.2f}"
            elif a.lower().startswith("closing balance") and cl is not None:
                ws.cell(rr, 1).value = f"Closing Balance ({cur}): {cl:,.2f}"
            elif a.lower().startswith("statement date"):
                ws.cell(rr, 2).value = _xl(ctx.sd)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return out_path
