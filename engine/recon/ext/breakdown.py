"""
breakdown.py — Platform A and Platform B. Takes over the trades the engine marks "Manual - Breakdown Dealer".

Each dealer pays once per payment day; its breakdown lists every trade in that payment (one line = one trade).
  1. per breakdown: lines add up exactly to the dealer's Bank Statement credit of that day (payer keyword in ORG; the
     mapping may add an OGB keyword); otherwise every trade of that breakdown is Unmatched (Breakdown Total
     Mismatch) and no ref is filled (the line sum is used, not the "Total" row, which is sometimes wrong)
  2. every line is matched to one trade in the transaction extract by the common standard:
     dealer account (Platform A: Cash = PLA0000004, Non-Cash = PLA0000003), fund, currency, TD, Net, not reversed,
     exactly one trade. TD different but every day in between a holiday of the fund and only one candidate →
     accepted, Pending Review
  3. a P&R trade (SD = today) is found through its line; the line and the extract must also agree with P&R
  4. payment day = SD → Reconciled; before SD → four-item check; after SD → Credit Not Received (Net)
  5. no credit of the breakdown total from the dealer's payer that day, but one from a payer that does not fit the
     mapping → Name Mismatch
Breakdowns of the last 10 working days (and up to the run date) are read.
"""
import pandas as pd

from .. import statuses as S
from ..subscription import ogb_of
from ..text_utils import similarity
from .common import (Check, ModuleResult, Outcome, all_fund_holidays_between, contains, credit_amount_cnr, fmt,
                     four_item_check, keep_rows, minus_working_days, money, r2, tee_differences,
                     LOOKBACK_WORKING_DAYS)
from .mapping import fund_key

RULE = "New module: {dealer} breakdown"
LINE_COLUMNS = ["Dealer", "Pay Date", "Document", "Line", "TD", "Fund Name", "Payment Method", "Currency", "Net",
                "Total Row"]


def _credit_ok(dealer_cfg, credit) -> bool:
    return contains(credit["Payer"], dealer_cfg["payer"]) and (
        not dealer_cfg["ogb"] or contains(ogb_of(credit["Text"]), dealer_cfg["ogb"]))


def run(trades: pd.DataFrame, X) -> ModuleResult:
    out = ModuleResult("Breakdown")
    m = X.mapping
    acct_dealer = {a: d for d, cfg in m.dealers.items() for a in cfg["accounts"]}
    mine = trades[trades["Dealer Account Number"].map(lambda v: str(v or "").strip().upper()).isin(list(acct_dealer))]
    if mine.empty:
        return out
    lines_all = X.breakdowns if X.breakdowns is not None else pd.DataFrame()
    sd, public = X.sd, X.public
    since = minus_working_days(sd, LOOKBACK_WORKING_DAYS, public)
    lines = lines_all[(lines_all["Pay Date"] >= since) & (lines_all["Pay Date"] <= X.run_date)].copy() \
        if len(lines_all) else pd.DataFrame(columns=LINE_COLUMNS)
    no_tee = not X.tee.available
    if no_tee:
        out.problems.append("no Transaction Extract Extended file found – save the daily extracts")
    tee_names = dict(zip(map(fund_key, X.tee.latest["Fund Name"]), X.tee.latest["Fund"])) if len(X.tee.latest) else {}

    # ---- 1. each breakdown vs its Bank Statement credit ----
    docs = {}
    held_refs = set()
    for (dealer, pay, doc, ccy), g in lines.groupby(["Dealer", "Pay Date", "Document", "Currency"], sort=True):
        cfg = m.dealers.get(dealer)
        total = r2(g["Net"].sum())
        d = {"dealer": dealer, "pay": pay, "doc": doc, "ccy": ccy, "total": total, "credit": None, "state": "",
             "note": "", "suggest": None, "held": None, "note_nm": "", "total_row": g["Total Row"].dropna().iloc[0] if g["Total Row"].notna().any() else None}
        if d["total_row"] is not None and r2(d["total_row"]) != total:
            d["note"] = f"'Total' row says {money(d['total_row'])} but the lines add up to {money(total)} (line sum used)"
        if pay > sd:
            d["state"] = "after SD"                    # Bank Statement of the run only goes up to SD
        else:
            all_day = X.credits[(X.credits["Currency"] == ccy) & (X.credits["As of Date"] == pay)]
            day = keep_rows(all_day, lambda c: _credit_ok(cfg, c)) if cfg else all_day.iloc[0:0]
            exact = day[day["Amount"] == total]
            # same amount that day from a payer that does not fit the mapping → Name Mismatch
            other = all_day[(all_day["Amount"] == total) & ~all_day["Bank Reference"].isin(day["Bank Reference"])
                            & ~all_day["Bank Reference"].isin(held_refs) & ~all_day["Bank Reference"].isin(X.used_refs)]
            if not len(exact) and len(other) and cfg:
                sims = [similarity(c["Payer"], cfg["payer"]) for _, c in other.iterrows()]
                other = other.assign(_sim=sims).sort_values("_sim", ascending=False, kind="stable")
                h = other.iloc[0]
                held_refs.add(h["Bank Reference"])
                d.update(state="payer mismatch", held=h, suggest=" / ".join(other["Bank Reference"]),
                         note_nm=f"{dealer} credit of {money(total)} on {fmt(pay)} expected for {doc}; "
                                 f"{h['Bank Reference']} has that amount but its ORG does not have "
                                 f"\"{cfg['payer']}\" (payer {h['Payer']})")
            elif len(exact) == 1:
                d.update(credit=exact.iloc[0], state="paid")
            elif len(exact) > 1:
                d.update(state="multiple", suggest=" / ".join(exact["Bank Reference"]))
            elif len(day):
                d.update(state="total mismatch", suggest=" / ".join(f"{c['Bank Reference']} ({money(c['Amount'])})"
                                                                     for _, c in day.iterrows()))
            else:
                d["state"] = "no credit"
        docs[(dealer, pay, doc, ccy)] = d

    # credits from these dealers on days without a breakdown (→ Breakdown Not Found for unplaced trades)
    no_doc = {}
    for dealer, cfg in m.dealers.items():
        cr = X.credits[(X.credits["As of Date"] >= since) & (X.credits["As of Date"] <= sd)]
        cr = keep_rows(cr, lambda c, cfg=cfg: _credit_ok(cfg, c))
        have = {k[1] for k in docs if k[0] == dealer}
        no_doc[dealer] = [c for _, c in cr.iterrows() if c["As of Date"] not in have]

    # ---- 2. each line → one trade of the transaction extract (common standard) ----
    tee = X.tee.purchases()
    lines["Fund Code"] = [m.fund_code(n, tee_names) for n in lines["Fund Name"]]
    lines["Trans Number"], lines["TD Note"], lines["Identical"] = None, "", False
    unknown = sorted({n for n, c in zip(lines["Fund Name"], lines["Fund Code"]) if not c})
    for n in unknown:
        out.problems.append(f"breakdown fund name '{n}' not recognised – add it to Dealer Mapping › "
                            f"Breakdown_Fund_Names")
    taken = set()
    for exact_pass in (True, False):
        for i, ln in lines.iterrows():
            if lines.at[i, "Trans Number"] is not None or not ln["Fund Code"]:
                continue
            cfg = m.dealers[ln["Dealer"]]
            accts = [a for a, meth in cfg["accounts"].items()
                     if not meth or not ln["Payment Method"] or meth.upper() == ln["Payment Method"].upper()]
            c = tee[(tee["Dealer Account Number"].isin(accts)) & (tee["Fund"] == ln["Fund Code"])
                    & (tee["Net Amount"] == ln["Net"]) & (tee["Currency"] == ln["Currency"])
                    & ~tee["Trans Number"].isin(taken)] if len(tee) else tee
            if exact_pass:
                c = c[c["Trade Date"] == ln["TD"]] if len(c) else c
                same = lines[(lines["Dealer"] == ln["Dealer"]) & (lines["Fund Code"] == ln["Fund Code"])
                             & (lines["TD"] == ln["TD"]) & (lines["Net"] == ln["Net"]) & lines["Trans Number"].isna()]
                if len(c) >= 1 and (len(c) == 1 or len(same) >= 1):
                    pick = c.sort_values("Trans Number").iloc[0]
                    lines.at[i, "Trans Number"] = int(pick["Trans Number"])
                    lines.at[i, "Identical"] = len(c) > 1
                    taken.add(int(pick["Trans Number"]))
            else:
                fund_days = X.holidays.for_funds([ln["Fund Code"]])
                c = c[[all_fund_holidays_between(ln["TD"], d, fund_days) for d in c["Trade Date"]]] if len(c) else c
                if len(c) == 1:
                    lines.at[i, "Trans Number"] = int(c.iloc[0]["Trans Number"])
                    lines.at[i, "TD Note"] = (f"breakdown TD {fmt(ln['TD'])} ≠ extract TD {fmt(c.iloc[0]['Trade Date'])} "
                                              f"(days in between are {ln['Fund Code']} holidays)")
                    taken.add(int(c.iloc[0]["Trans Number"]))
    line_of = {int(r["Trans Number"]): (i, r) for i, r in lines.iterrows() if r["Trans Number"] is not None}

    def line_sd(r):
        if r["Trans Number"] is None:
            return None
        t = X.tee.trade(r["Trans Number"])
        return t["SD (first snapshot)"] if t else None

    def line_acct(r):
        if r["Trans Number"] is not None:
            t = X.tee.trade(r["Trans Number"])
            if t:
                return t["Dealer Account Number"]
        accts = [a for a, meth in m.dealers.get(r["Dealer"], {}).get("accounts", {}).items()
                 if meth and r["Payment Method"] and meth.upper() == r["Payment Method"].upper()]
        return accts[0] if len(accts) == 1 else ""

    lines["Extract SD"] = [line_sd(r) for _, r in lines.iterrows()]

    # ---- 3/4. each P&R trade on its SD ----
    gid = {}
    for idx, t in mine.iterrows():
        txn = int(t["Trans Number"])
        dealer = acct_dealer[str(t["Dealer Account Number"]).strip().upper()]
        res = {"Mapping Rule": RULE.format(dealer=dealer), "Remarks (Net amount)": None, "Suggested Bank Ref": None,
               "Bank Statement Amount": None, "Bank Statement As of Date": None, "Outstanding Check": None, "Payer (ORG)": None,
               "Group ID": "—", "Group Net Total": None}
        o = Outcome()
        label = None
        hit = line_of.get(txn)
        if hit is None:
            missing = no_doc.get(dealer, [])
            near = lines[(lines["Dealer"] == dealer) & (lines["TD"] == t["Trade Date"])
                         & (lines["Net"] == round(float(t["Net Amount"]), 2)) & lines["Trans Number"].isna()]
            near_fund = near[near["Fund Code"] == t["Fund"]]
            near_unknown = near[near["Fund Code"] == ""]
            if no_tee:
                label = S.label(S.NOT_IN_TEE, "no Transaction Extract Extended file found – save the daily extracts")
            elif len(near_fund) and X.tee.trade(txn) is None:
                latest = f"{X.tee.files[-1][0]:%d %b %H:%M}" if X.tee.files else "none"
                label = S.label(S.NOT_IN_TEE, f"{near_fund.iloc[0]['Document']} line {near_fund.iloc[0]['Line']} matches "
                                f"this trade, but TXN {txn} is not in the transaction extract (latest snapshot {latest}) – "
                                f"keep the daily extracts")
            elif len(near_unknown):
                label = S.label(S.BREAKDOWN_LINE_NOT_FOUND, f"{near_unknown.iloc[0]['Document']} line "
                                f"{near_unknown.iloc[0]['Line']} has this TD and Net, but its fund name "
                                f"'{near_unknown.iloc[0]['Fund Name']}' is not in the mapping – add it to Dealer Mapping "
                                f"› Breakdown_Fund_Names and re-run")
            elif missing:
                label = S.label(S.BREAKDOWN_NOT_FOUND, f"trade not in any {dealer} breakdown read; {dealer} credits "
                                f"without a breakdown: " + ", ".join(f"{c['Bank Reference']} {fmt(c['As of Date'])} "
                                                                    f"({money(c['Amount'])})" for c in missing))
                res["Suggested Bank Ref"] = " / ".join(c["Bank Reference"] for c in missing)
            elif not len(lines[lines["Dealer"] == dealer]):
                label = S.label(S.BREAKDOWN_LINE_NOT_FOUND, f"no {dealer} breakdown file found for the last "
                                f"{LOOKBACK_WORKING_DAYS} working days – save the breakdowns and re-run")
            else:
                label = S.label(S.BREAKDOWN_LINE_NOT_FOUND, f"TXN {txn} ({t['Fund']} TD {fmt(t['Trade Date'])} "
                                f"{money(t['Net Amount'])}) is in no {dealer} breakdown of the last "
                                f"{LOOKBACK_WORKING_DAYS} working days")
            out.trades[idx] = {**res, "Status": S.UNMATCHED, "Reason": label}
            out.checks[idx] = [Check("breakdown line", "fail", str(txn), "not found")]
            continue

        i, ln = hit
        key = (ln["Dealer"], ln["Pay Date"], ln["Document"], ln["Currency"])
        d = docs[key]
        gid.setdefault(key, f"B{len(gid) + 1:03d}")
        res["Group ID"], res["Group Net Total"] = gid[key], d["total"]
        # the line must also agree with P&R (fund, TD, Net)
        o.add("line fund = P&R fund", ln["Fund Code"] == t["Fund"], f"breakdown fund {ln['Fund Code'] or ln['Fund Name']} "
              f"≠ P&R {t['Fund']}", expected=t["Fund"], actual=ln["Fund Code"])
        o.add("line Net = P&R Net", r2(ln["Net"]) == r2(t["Net Amount"]),
              f"breakdown Net {money(ln['Net'])} ≠ P&R Net {money(t['Net Amount'])}",
              expected=money(t["Net Amount"]), actual=money(ln["Net"]))
        if ln["TD"] != t["Trade Date"]:
            ok = all_fund_holidays_between(ln["TD"], t["Trade Date"], X.holidays.for_funds([t["Fund"]]))
            o.add("line TD = P&R TD", False, f"breakdown TD {fmt(ln['TD'])} ≠ P&R TD {fmt(t['Trade Date'])}"
                  + (" (days in between are fund holidays)" if ok else ""), kind="review" if ok else "fail",
                  expected=fmt(t["Trade Date"]), actual=fmt(ln["TD"]))
        elif ln["TD Note"]:
            o.add("line TD = extract TD", False, ln["TD Note"], kind="review")
        if ln["Identical"]:
            o.reviews.append("identical lines / trades (same fund, TD, Net) – assigned in order")
        tt = X.tee.trade(txn)
        tee_ok = False
        if tt is not None:
            diffs = tee_differences(tt, {"dealer": str(t["Dealer Account Number"]).strip().upper(), "fund": t["Fund"],
                                         "currency": t["Currency"], "td": t["Trade Date"], "net": t["Net Amount"]})
            if diffs and not (len(diffs) == 1 and diffs[0].startswith("TD") and ln["TD Note"]):
                label = S.label(S.NOT_IN_TEE, f"TXN {txn} is in the transaction extract but differs from P&R: "
                                + "; ".join(diffs))
            sd_ok = tt["SD (first snapshot)"] == t["Settlement Date"]
            o.add("extract SD (first snapshot) = SD", sd_ok, f"transaction extract SD {fmt(tt['SD (first snapshot)'])} "
                  f"≠ P&R SD {fmt(t['Settlement Date'])}", kind="review", expected=fmt(t["Settlement Date"]),
                  actual=fmt(tt["SD (first snapshot)"]))
            tee_ok = sd_ok and label is None
        if d["note"]:
            o.notes.append(d["note"])

        cnr = nm = None
        credit = d["credit"]
        if d["state"] == "payer mismatch":
            nm = d["note_nm"]
            h = d["held"]
            res.update(**{"Remarks (Net amount)": h["Bank Reference"], "Suggested Bank Ref": d["suggest"],
                          "Bank Statement Amount": h["Amount"], "Bank Statement As of Date": h["As of Date"], "Payer (ORG)": h["Payer"]})
        elif d["state"] == "total mismatch":
            label = label or S.label(S.BREAKDOWN_TOTAL_MISMATCH, f"{d['doc']}: lines add up to {money(d['total'])} "
                                     f"{d['ccy']}, {dealer} credit(s) on {fmt(d['pay'])}: {d['suggest']}")
            res["Suggested Bank Ref"] = d["suggest"]
        elif d["state"] == "multiple":
            label = label or S.label(S.MULTIPLE_MATCHES, f"several {dealer} credits of {money(d['total'])} on "
                                     f"{fmt(d['pay'])}: {d['suggest']}")
            res["Suggested Bank Ref"] = d["suggest"]
        elif d["state"] == "no credit":
            label = label or S.label(S.AMOUNT_NOT_FOUND, f"no {dealer} credit on {fmt(d['pay'])} for {d['doc']} "
                                     f"({money(d['total'])} {d['ccy']})")
        elif d["state"] == "after SD":
            amount, basis = credit_amount_cnr("", t["Gross Amount"], t["Net Amount"])
            cnr = (f"{dealer} pays this trade on {fmt(d['pay'])} ({d['doc']}), after SD {fmt(t['Settlement Date'])}; "
                   f"record in Credits not received: {money(amount)} ({basis})")
        if credit is not None:
            res.update(**{"Remarks (Net amount)": credit["Bank Reference"], "Bank Statement Amount": credit["Amount"],
                          "Bank Statement As of Date": credit["As of Date"], "Payer (ORG)": credit["Payer"]})
            if credit["As of Date"] < t["Settlement Date"] and label is None:
                doc_lines = lines[(lines["Dealer"] == ln["Dealer"]) & (lines["Document"] == ln["Document"])
                                  & (lines["Currency"] == ln["Currency"])]
                unk = doc_lines[doc_lines["Extract SD"].isna()]
                remaining = None if len(unk) else r2(doc_lines[doc_lines["Extract SD"] >= t["Settlement Date"]]["Net"].sum())
                summary, problems, checks = four_item_check(
                    t["Settlement Date"], X.outstanding_vd, X.outstanding, credit["Bank Reference"], d["ccy"],
                    True, "", tee_ok, "transaction extract does not confirm the trade",
                    remaining, f"{len(unk)} line(s) of {d['doc']} are not found in the transaction extract"
                    if len(unk) else f"lines of {d['doc']}")
                o.checks += checks
                o.reviews += [p for p in problems if "transaction extract does not confirm" not in p]
                res["Outstanding Check"] = summary

        if label is None and o.fails:
            label = S.label(S.BREAKDOWN_LINE_NOT_FOUND, f"{d['doc']} line {ln['Line']} differs from P&R: "
                            + "; ".join(o.fails))
        if label:
            status, reason = S.UNMATCHED, label
            if nm:
                res["Remarks (Net amount)"] = None
            elif res["Remarks (Net amount)"]:
                res["Suggested Bank Ref"], res["Remarks (Net amount)"] = res["Remarks (Net amount)"], None
        elif nm:
            status, reason = S.NAME_MISMATCH, nm + (" | also: " + "; ".join(o.reviews) if o.reviews else "")
        elif cnr:
            status, reason = S.CREDIT_NOT_RECEIVED, cnr
            if o.reviews:
                reason += " | also: " + "; ".join(o.reviews)
        elif o.reviews:
            status, reason = S.PENDING_REVIEW, "Please confirm: " + "; ".join(o.reviews) + f" | {d['doc']} line {ln['Line']}"
        else:
            status = S.RECONCILED
            reason = (f"{d['doc']} line {ln['Line']}; breakdown = payment {money(d['total'])}; line = transaction extract "
                      f"and P&R" + ("; paid before SD – four-item check passed" if credit is not None
                                    and credit["As of Date"] < t["Settlement Date"] else "; paid on SD"))
        if o.notes:
            reason += " (" + "; ".join(o.notes) + ")"
        res.update(Status=status, Reason=reason)
        S.hold_name_mismatch(res)                  # Name Mismatch: Remarks blank, ref in Suggested Bank Ref
        res.pop(S.RESERVED_REF, None)
        out.trades[idx], out.checks[idx] = res, o.checks

    _groups_view_payments(out, mine, docs, gid, lines, X, line_acct)
    return out


def _groups_view_payments(out, mine, docs, gid, lines, X, line_acct):
    rank = {s: i for i, s in enumerate(S.PRIORITY)}
    for key, g in gid.items():
        idxs = [i for i, r in out.trades.items() if r.get("Group ID") == g]
        if not idxs:
            continue
        d = docs[key]
        worst = sorted((out.trades[i] for i in idxs), key=lambda r: rank.get(r["Status"], 9))[0]
        t = mine.loc[idxs]
        c = d["credit"]
        out.groups.append({
            "Group ID": g, "Rule": RULE.format(dealer=d["dealer"]) + f" – {d['doc']}", "Group By": "Dealer breakdown (one payment day)",
            "Currency": d["ccy"], "No. of Trades": len(idxs), "Funds": ", ".join(sorted(set(t["Fund"]))),
            "Trade Dates": ", ".join(f"{x:%d %b}" for x in sorted(set(t["Trade Date"]))), "Group Net Total": d["total"],
            "Expected Arrival": f"payment day {fmt(d['pay'])}", "Status": worst["Status"], "Reason": worst["Reason"],
            "Remarks (Net amount)": worst.get("Remarks (Net amount)"), "Suggested Bank Ref": worst.get("Suggested Bank Ref"),
            S.RESERVED_REF: d["held"]["Bank Reference"] if d.get("held") is not None else None,
            "Bank Statement Amount": c["Amount"] if c is not None else None,
            "Bank Statement As of Date": c["As of Date"] if c is not None else None, "_index": idxs})

    today = {int(t["Trans Number"]): out.trades[i] for i, t in mine.iterrows() if i in out.trades}
    # ---- breakdown sheets: only the breakdowns that hold a trade of today's SD ----
    keep_docs = {(r["Dealer"], r["Document"], r["Currency"]) for _, r in lines.iterrows()
                 if r["Trans Number"] is not None and int(r["Trans Number"]) in today}
    for _, ln in lines.sort_values(["Dealer", "Pay Date", "Document", "Line"]).iterrows():
        d = docs[(ln["Dealer"], ln["Pay Date"], ln["Document"], ln["Currency"])]
        c = d["credit"]
        bank_ref = c["Bank Reference"] if c is not None else None
        code, reason = "", ln["TD Note"]
        txn = int(ln["Trans Number"]) if ln["Trans Number"] is not None else None
        msd = ln["Extract SD"]
        if (ln["Dealer"], ln["Document"], ln["Currency"]) in keep_docs:
            if txn is None:
                status, code = S.UNMATCHED, (S.BREAKDOWN_LINE_NOT_FOUND if not ln["Fund Code"] else S.NOT_IN_TEE)
                reason = (f"fund name '{ln['Fund Name']}' not in the mapping (Breakdown_Fund_Names)" if not ln["Fund Code"]
                          else "no trade in the transaction extract with this dealer account, fund, TD and Net")
            elif txn in today:
                r_today = today[txn]
                status = S.ROW_RECONCILED_TODAY if r_today["Status"] == S.RECONCILED else r_today["Status"]
                code, reason = S.split_reason(r_today["Status"], r_today["Reason"])
                bank_ref = r_today.get("Remarks (Net amount)") or r_today.get("Suggested Bank Ref") or bank_ref
            elif msd is None:
                status, code, reason = S.UNMATCHED, S.NOT_IN_TEE, "trade not found in the transaction extract"
            elif msd > X.sd:
                status, reason = S.ROW_ADVANCE, f"SD {fmt(msd)}" + (f"; {reason}" if reason else "")
            elif msd == X.sd:
                status, reason = S.UNMATCHED, "SD is today but the trade is not in today's P&R Subscription"
            else:
                status, reason = X.earlier.status(txn, msd) if X.earlier is not None else \
                    (S.ROW_EARLIER_NOT_RECONCILED, "no earlier results available")
            out.view.append({
                "Dealer": ln["Dealer"], "Status": status, "SD (TEE)": msd, "Breakdown File": ln["Document"],
                "Payment Date": ln["Pay Date"], "Dealer Account Number": line_acct(ln), "Fund": ln["Fund Name"],
                "TD": ln["TD"], "Net": ln["Net"], "Trans Number": txn, "Bank Ref": bank_ref, "Reason Code": code,
                "Reason": reason})
    # ---- payments (for the Bank Credits sheet) ----
    for key, d in docs.items():
        c = d["credit"]
        if c is None:
            continue
        ref = c["Bank Reference"]
        p = out.payments.setdefault(ref, {"amount": r2(c["Amount"]), "as_of": c["As of Date"], "docs": [d["doc"]],
                                          "today": 0.0, "later": [], "earlier": [], "today_tns": [],
                                          "today_status": [], "unconfirmed": []})
        dl = lines[(lines["Dealer"] == d["dealer"]) & (lines["Document"] == d["doc"]) & (lines["Currency"] == d["ccy"])]
        for _, ln in dl.iterrows():
            txn = int(ln["Trans Number"]) if ln["Trans Number"] is not None else None
            r_today = today.get(txn) if txn is not None else None
            esd = None if pd.isna(ln["Extract SD"]) else ln["Extract SD"]
            if r_today is not None and r_today.get("Remarks (Net amount)") == ref:
                p["today"] = r2(p["today"] + ln["Net"])
                p["today_tns"].append(str(txn))
                p["today_status"].append(r_today["Status"])
            elif r_today is not None or esd == X.sd:
                p["unconfirmed"].append((txn, r_today["Status"] if r_today is not None else
                                         "SD today but not in today's P&R"))
            elif esd is None or esd > X.sd:
                p["later"].append((txn, esd, r2(ln["Net"])))
            else:
                p["earlier"].append((txn, esd, r2(ln["Net"])))
        out.credits[ref] = (f"{d['dealer']} breakdown", p["today_tns"], d["doc"])
    for key, d in docs.items():
        if d.get("held") is not None:
            ref = d["held"]["Bank Reference"]
            dl = lines[(lines["Dealer"] == d["dealer"]) & (lines["Document"] == d["doc"]) & (lines["Currency"] == d["ccy"])]
            tns = [str(int(x)) for x in dl["Trans Number"] if x is not None and int(x) in today]
            out.held[ref] = (f"{d['dealer']} breakdown", tns, f"{d['doc']}: payer does not fit the mapping – "
                             f"Name Mismatch, please confirm")
