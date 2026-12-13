"""
agent_bank.py — CPF/SRS agent banks. Takes over the trades the engine marks "Manual - CPF/SRS".

Flow:
  TD          trade
  TD + 2      we fax the listing to the agent bank
  TD + 3      the bank pays (one payment per bank + scheme + TD, i.e. per fax); Value Payment Date on the listing = SD
Steps:
  1. listing rows (Purchase pages) grouped by agent code (ALDOA, ALDSRS, BRCHOA, …) + TD
  2. rejected trades = rejection advice PDF or a reversal row in the transaction extract (either is enough)
  3. expected payment = listing total − rejected trades (CPF and SRS both on Gross); find it in Bank Statement on
     TD + 3 working days only, exact amount, payer keywords (ORG / OGB / OBI)
  4. bank paid exactly one trade less → the others Pending Review with that ref; the left-out trade waits for a
     later payment (alone on any later day, or with the bank's next listing on that listing's TD + 3)
  5. per trade on its SD: listing agrees with P&R (agent code, Gross, TD, account, ISIN – hard: otherwise
     Unmatched "Listing Not Found"), Value Payment Date = SD (review), transaction extract by the common standard
     (hard; SD from the first snapshot = SD is review), then the payment: on SD → Reconciled; before SD →
     four-item check
  6. Credit Not Received only when the documents say the money comes after SD: the listing's
     TD + 3 is after SD and no credit of that amount from the bank arrived by SD; or the trade the bank left out of
     a short payment has not been paid by SD. Nothing received on a TD + 3 that is on or before SD → Unmatched
     "Amount Not Found". Same amount on TD + 3 from a payer that does not fit the mapping → Name Mismatch
     (Remarks left blank, the ref in Suggested Bank Ref and kept for this trade).
"""
import pandas as pd

from .. import statuses as S
from ..subscription import obi_part, ogb_of
from ..text_utils import similarity
from .common import (Check, ModuleResult, Outcome, add_working_days, contains, credit_amount_cnr, fmt, four_item_check,
                     keep_rows, minus_working_days, money, norm_id, r2, tee_differences)

RULE = "New module: CPF/SRS agent bank"
LISTING_WINDOW = 25            # working days of listing TDs considered (a left-out trade can be paid days later)


def payer_ok(rule, credit) -> bool:
    """Every keyword the mapping gives must be in its part of the Bank Statement text (ORG, OGB, OBI)."""
    if not rule:
        return False
    parts = [(rule.get("payer"), credit["Payer"]), (rule.get("ogb"), ogb_of(credit["Text"])),
             (rule.get("obi"), obi_part(credit["Text"]))]
    used = [(k, v) for k, v in parts if k]
    return bool(used) and all(contains(v, k) for k, v in used)


def payer_fails(rule, credit) -> list:
    """Which payer keywords (ORG / OGB / OBI) of the mapping a credit does not have."""
    parts = [("ORG", rule.get("payer"), credit["Payer"]), ("OGB", rule.get("ogb"), ogb_of(credit["Text"])),
             ("OBI", rule.get("obi"), obi_part(credit["Text"]))]
    return [f'{name} has no "{k}"' for name, k, v in parts if k and not contains(v, k)]


def _payer_similarity(rule, credit) -> float:
    want = " ".join(k for k in (rule.get("payer"), rule.get("ogb"), rule.get("obi")) if k)
    have = " ".join(str(v or "") for v in (credit["Payer"], ogb_of(credit["Text"]), obi_part(credit["Text"])))
    return similarity(have, want)


def _refs(df) -> str:
    return " / ".join(f"{c['Bank Reference']} {fmt(c['As of Date'])} ({money(c['Amount'])})" for _, c in df.iterrows())


def run(trades: pd.DataFrame, X) -> ModuleResult:
    out = ModuleResult("CPF/SRS")
    rules = X.mapping.agent_rules
    mine = trades[trades["Registration Agent Code"].map(lambda v: str(v or "").strip().upper()).isin(list(rules))]
    if mine.empty:
        return out
    sd, public = X.sd, X.public
    listings = X.listings if X.listings is not None else pd.DataFrame()
    no_listing_files = listings.empty
    no_tee = not X.tee.available
    if no_listing_files:
        out.problems.append("no CPF/SRS listing PDF found – save the listings in the CPF Listing folder")
    if no_tee:
        out.problems.append("no Transaction Extract Extended file found – save the daily extracts")

    all_rows = listings[listings["Agent Code"].isin(list(rules))] if len(listings) else listings
    by_txn = {int(r["TXN"]): r for _, r in all_rows.iterrows()} if len(all_rows) else {}
    since = minus_working_days(sd, LISTING_WINDOW, public)
    L = all_rows[all_rows["TD"] >= since] if len(all_rows) else all_rows

    pdf_rej = {int(r["TXN"]): r["Reason"] for _, r in X.rejections.iterrows()} if len(X.rejections) else {}

    def rejected(txn):
        pdf, tee = pdf_rej.get(int(txn)), X.tee.reversal(txn)
        if pdf is None and not tee:
            return False, ""
        parts = []
        if pdf is not None:
            parts.append(f"rejection advice: {pdf or 'rejected'}")
        if tee:
            parts.append(f"transaction extract reversal: {tee}")
        if (pdf is None) != (not tee):
            parts.append("only one source shows the rejection – please check")
        return True, "; ".join(parts)

    def listing_in_tee(r):
        """(SD from the first snapshot, problem) for a listing row, by the common standard."""
        tt = X.tee.trade(r["TXN"])
        if tt is None:
            return None, f"TXN {int(r['TXN'])} not in the transaction extract (or reversed)"
        diffs = tee_differences(tt, {"agent": r["Agent Code"], "account": r["Account"], "isin": r["ISIN"] or None,
                                     "td": r["TD"], "gross": r["Amount"]})
        if diffs:
            return None, f"TXN {int(r['TXN'])} in the transaction extract differs: " + "; ".join(diffs)
        return tt["SD (first snapshot)"], ""

    # ---- credits of each agent bank (SGD, up to SD) ----
    cr = X.credits[(X.credits["Currency"] == "SGD") & (X.credits["As of Date"] >= minus_working_days(sd, 40, public))]
    pools = {code: keep_rows(cr, lambda c, rule=rule: payer_ok(rule, c)) for code, rule in rules.items()}
    used = set(X.used_refs)

    # ---- payments: one per agent code + TD ----
    pay = {}
    keys = sorted({(r["Agent Code"], r["TD"]) for _, r in L.iterrows()}, key=lambda k: (k[1], k[0])) if len(L) else []
    for key in keys:
        code, td = key
        rows = L[(L["Agent Code"] == code) & (L["TD"] == td)]
        members = [r for _, r in rows.iterrows() if not rejected(r["TXN"])[0]]
        st = {"code": code, "td": td, "arrival": add_working_days(td, 3, public), "rows": rows, "members": members,
              "expected": r2(sum(m["Amount"] for m in members)), "credit": None, "kind": "not received",
              "short": None, "resub_credit": None, "with_resub": None, "multi": "", "day_refs": "", "other_refs": "",
              "other_plain": "", "held": None, "held_refs": "", "other_payer_refs": ""}
        pay[key] = st
        if st["expected"] == 0:
            st["kind"] = "all rejected"
            continue
        pool = pools.get(code, cr.iloc[0:0])
        if st["arrival"] > sd:
            # due after SD (listing TD + 3) → Credit Not Received, unless the same amount from this bank already
            # arrived by SD: TD + 3 is a hard rule, so that credit is only shown (Amount Not Found)
            st["kind"] = "due after SD"
            early = pool[~pool["Bank Reference"].isin(used) & (pool["As of Date"] > td) & (pool["As of Date"] <= sd)
                         & (pool["Amount"] == st["expected"])]
            if len(early):
                st.update(kind="early", other_refs=_refs(early), other_plain=" / ".join(early["Bank Reference"]))
            continue
        avail = pool[~pool["Bank Reference"].isin(used)]
        day = avail[avail["As of Date"] == st["arrival"]]
        cands = day[day["Amount"] == st["expected"]]
        if len(cands) == 1:
            st.update(credit=cands.iloc[0], kind="paid")
        elif len(cands) > 1:
            st.update(kind="multiple", multi=" / ".join(cands["Bank Reference"]))
        else:
            opts = []
            for _, c in day[day["Amount"] < st["expected"]].iterrows():
                diff = r2(st["expected"] - c["Amount"])
                xs = [m for m in members if r2(m["Amount"]) == diff]
                if len(xs) == 1 and len(members) > 1:
                    opts.append((c, xs[0]))
            if len(opts) == 1:
                st.update(credit=opts[0][0], kind="short one", short=opts[0][1])
            else:
                other = avail[(avail["As of Date"] > td) & (avail["As of Date"] <= sd)
                              & (avail["As of Date"] != st["arrival"]) & (avail["Amount"] == st["expected"])]
                st["other_refs"] = _refs(other)
                st["other_plain"] = " / ".join(other["Bank Reference"])
                st["day_refs"] = _refs(day)
                # same amount on TD + 3 from a payer that does not fit the mapping → Name Mismatch; the closest one is
                # kept for this listing so no other trade uses it
                rest = cr[(cr["As of Date"] == st["arrival"]) & (cr["Amount"] == st["expected"])
                          & ~cr["Bank Reference"].isin(pool["Bank Reference"]) & ~cr["Bank Reference"].isin(used)]
                if len(rest):
                    sims = [_payer_similarity(rules[code], c) for _, c in rest.iterrows()]
                    rest = rest.assign(_sim=sims).sort_values("_sim", ascending=False, kind="stable")
                    st.update(kind="payer mismatch", held=rest.iloc[0], other_payer_refs=_refs(rest),
                              held_refs=" / ".join(rest["Bank Reference"]))
                    used.add(rest.iloc[0]["Bank Reference"])
                elif len(day):
                    st["kind"] = "different amount"
                elif len(other):
                    st["kind"] = "other day"
                # otherwise "not received": nothing on TD + 3 (on or before SD) → Unmatched Amount Not Found
        if st["credit"] is not None:
            used.add(st["credit"]["Bank Reference"])

    # the trade left out of a short payment: a later payment = that trade alone (any later day up to SD),
    # or that trade + the bank's next listing (on that listing's TD + 3)
    for st in pay.values():
        if st["kind"] != "short one":
            continue
        x, first = st["short"], st["credit"]
        pool = pools.get(st["code"], cr.iloc[0:0])
        window = pool[(pool["As of Date"] > first["As of Date"]) & (pool["As of Date"] <= sd)
                      & ~pool["Bank Reference"].isin(used)]
        opts = [(c, None) for _, c in window[window["Amount"] == r2(x["Amount"])].iterrows()]
        for g2 in pay.values():
            if g2["code"] == st["code"] and g2 is not st and g2["credit"] is None and \
                    g2["kind"] in ("not received", "different amount", "other day", "payer mismatch"):
                hit = window[(window["Amount"] == r2(x["Amount"] + g2["expected"])) & (window["As of Date"] == g2["arrival"])]
                opts += [(c, g2) for _, c in hit.iterrows()]
        if len(opts) == 1:
            c, g2 = opts[0]
            st["resub_credit"] = c
            used.add(c["Bank Reference"])
            if g2 is not None:
                if g2["held"] is not None:                       # the combined payment explains it: release
                    used.discard(g2["held"]["Bank Reference"])
                g2.update(credit=c, kind="with resubmitted", with_resub=(x, st), held=None, held_refs="")

    # ---- each trade on its SD ----
    gid = {}
    for idx, t in mine.iterrows():
        txn, rac = int(t["Trans Number"]), str(t["Registration Agent Code"]).strip().upper()
        gross, net, td, tsd = r2(t["Gross Amount"]), t["Net Amount"], t["Trade Date"], t["Settlement Date"]
        res = {"Mapping Rule": RULE, "Remarks (Net amount)": None, "Suggested Bank Ref": None, "Bank Statement Amount": None,
               "Bank Statement As of Date": None, "Outstanding Check": None, "Payer (ORG)": None}
        o = Outcome()
        is_rej, rej_text = rejected(txn) if not no_tee or pdf_rej else (False, "")
        row = by_txn.get(txn)
        key = (row["Agent Code"], row["TD"]) if row is not None else None
        st = pay.get(key)
        if key is not None:
            gid.setdefault(key, f"A{len(gid) + 1:03d}")
        res["Group ID"] = gid.get(key, "—")
        res["Group Net Total"] = st["expected"] if st else None

        if is_rej:
            res.update(Status=S.REJECTED, Reason=f"Rejected trade – {rej_text}",
                       **{"Remarks (Net amount)": S.REJECTION_REMARK})
            out.trades[idx], out.checks[idx] = res, [Check("rejection", "pass", note=rej_text)]
            continue
        if row is None:
            why = ("no listing PDF was found in the CPF Listing folder" if no_listing_files else
                   f"TXN {txn} is in none of the listing PDFs read ({rac}, TD {fmt(td)})")
            res.update(Status=S.UNMATCHED, Reason=S.label(S.LISTING_NOT_FOUND, why + " – save the listing and re-run"))
            out.trades[idx], out.checks[idx] = res, [Check("listing", "fail", str(txn), "not found")]
            continue

        # listing must agree with P&R (hard): otherwise Unmatched "Listing Not Found"
        hard = []
        for item, ok, text, exp, act in [
            ("listing agent code", row["Agent Code"] == rac, f"agent code {row['Agent Code']} ≠ P&R {rac}", rac, row["Agent Code"]),
            ("listing amount = Gross", r2(row["Amount"]) == gross,
             f"amount {money(row['Amount'])} ≠ P&R Gross {money(gross)}", money(gross), money(row["Amount"])),
            ("listing TD = TD", row["TD"] == td, f"TD {fmt(row['TD'])} ≠ P&R TD {fmt(td)}", fmt(td), fmt(row["TD"])),
            ("listing account", norm_id(row["Account"]) == norm_id(t.get("CPF Invt/SRS A/c No")),
             f"account {row['Account']} ≠ P&R {t.get('CPF Invt/SRS A/c No')}", t.get("CPF Invt/SRS A/c No"), row["Account"]),
            ("listing ISIN", norm_id(row["ISIN"]) == norm_id(t.get("ISIN")),
             f"ISIN {row['ISIN']} ≠ P&R {t.get('ISIN')}", t.get("ISIN"), row["ISIN"])]:
            o.checks.append(Check(item, "pass" if ok else "fail", str(exp), str(act), "" if ok else text))
            if not ok:
                hard.append(text)
        label = None
        if hard:
            label = S.label(S.LISTING_NOT_FOUND, f"TXN {txn} is in the {row['Agent Code']} listing of TD "
                            f"{fmt(row['TD'])} ({str(row['File']).split('/')[-1]}), but " + "; ".join(hard))
        if row.get("VPD Problem"):
            o.add("Value Payment Date = SD", False, f"listing {row['VPD Problem']}", kind="review", expected=fmt(tsd))
        else:
            o.add("Value Payment Date = SD", row["VPD"] == tsd,
                  f"listing Value Payment Date {fmt(row['VPD'])} ≠ P&R SD {fmt(tsd)}", kind="review",
                  expected=fmt(tsd), actual=fmt(row["VPD"]))
        # transaction extract, common standard
        tee_ok = False
        tt = X.tee.trade(txn)
        if tt is None:
            label = label or S.label(S.NOT_IN_TEE, "no Transaction Extract Extended file found" if no_tee else
                                     f"TXN {txn} is not in the transaction extract (or only as a reversal)")
            o.checks.append(Check("transaction extract", "fail", str(txn), "not found"))
        else:
            diffs = tee_differences(tt, {"agent": rac, "account": t.get("CPF Invt/SRS A/c No"), "isin": t.get("ISIN"),
                                         "currency": t.get("Currency"), "td": td, "gross": gross})
            o.checks.append(Check("transaction extract", "fail" if diffs else "pass", note="; ".join(diffs)))
            if diffs:
                label = label or S.label(S.NOT_IN_TEE, f"TXN {txn} is in the transaction extract but differs from "
                                         f"P&R: " + "; ".join(diffs))
            sd_ok = tt["SD (first snapshot)"] == tsd
            o.add("extract SD (first snapshot) = SD", sd_ok,
                  f"transaction extract SD {fmt(tt['SD (first snapshot)'])} (first snapshot) ≠ P&R SD {fmt(tsd)}",
                  kind="review", expected=fmt(tsd), actual=fmt(tt["SD (first snapshot)"]))
            tee_ok = sd_ok and not diffs

        amount_cnr, basis = credit_amount_cnr(rac, gross, net)
        cnr_note = f"record in Credits not received: {money(amount_cnr)} ({basis})"
        cnr = nm = None
        credit = None
        kind = st["kind"] if st else "not received"
        if st and kind == "short one" and int(st["short"]["TXN"]) == txn:
            credit = st["resub_credit"]
            if credit is None:
                cnr = (f"the bank paid the {st['code']} listing of TD {fmt(st['td'])} without this trade "
                       f"({st['credit']['Bank Reference']} on {fmt(st['credit']['As of Date'])}, {money(st['credit']['Amount'])}); "
                       f"assumed details incorrect and listing resubmitted – no later payment received by SD; {cnr_note}")
            else:
                o.reviews.append(f"the bank left this trade out of the {fmt(st['credit']['As of Date'])} payment "
                                 f"{st['credit']['Bank Reference']}; paid on {fmt(credit['As of Date'])} "
                                 f"(assumed resubmitted listing)")
        elif kind in ("paid", "short one", "with resubmitted"):
            credit = st["credit"]
            if kind == "short one":
                x = st["short"]
                o.reviews.append(f"the bank paid {money(credit['Amount'])}, {money(x['Amount'])} less than the listing "
                                 f"({money(st['expected'])}); the difference is exactly TXN {int(x['TXN'])} – assumed "
                                 f"left out for a resubmitted listing")
            if kind == "with resubmitted":
                x, _ = st["with_resub"]
                o.reviews.append(f"payment {credit['Bank Reference']} ({money(credit['Amount'])}) = this listing "
                                 f"{money(st['expected'])} + resubmitted TXN {int(x['TXN'])} ({money(x['Amount'])})")
        elif kind == "multiple":
            label = label or S.label(S.MULTIPLE_MATCHES, f"{st['multi']} – several {st['code']} credits of "
                                     f"{money(st['expected'])} on {fmt(st['arrival'])}; cannot tell which one is for "
                                     f"TD {fmt(st['td'])}")
            res["Suggested Bank Ref"] = st["multi"]
        elif kind == "different amount":
            label = label or S.label(S.AGENT_BANK_PAYMENT_SHORT,
                f"{st['code']} listing TD {fmt(st['td'])} expects {money(st['expected'])} (listing less rejections) "
                f"on {fmt(st['arrival'])} (TD + 3); {st['code']} credits that day: {st['day_refs']} – the difference "
                f"is not exactly one trade")
            res["Suggested Bank Ref"] = st["day_refs"]
        elif kind == "other day":
            label = label or S.label(S.AMOUNT_NOT_FOUND,
                f"no {st['code']} payment of {money(st['expected'])} on {fmt(st['arrival'])} (TD + 3 working days, "
                f"hard rule); same amount on another day, not used: {st['other_refs']}")
            res["Suggested Bank Ref"] = st["other_refs"]
        elif kind == "due after SD":
            cnr = (f"{st['code']} listing TD {fmt(st['td'])}: payment due on {fmt(st['arrival'])} (TD + 3), after SD "
                   f"{fmt(tsd)}; no {st['code']} credit of {money(st['expected'])} by SD; {cnr_note}")
        elif kind == "early":
            label = label or S.label(S.AMOUNT_NOT_FOUND,
                f"{st['code']} listing TD {fmt(st['td'])}: payment due on {fmt(st['arrival'])} (TD + 3 working days, "
                f"hard rule), after SD {fmt(tsd)}; same amount from {st['code']} already received by SD, not used: "
                f"{st['other_refs']}")
            res["Suggested Bank Ref"] = st["other_plain"]
        elif kind == "payer mismatch":
            h = st["held"]
            nm = (f"{st['code']} listing TD {fmt(st['td'])} expects {money(st['expected'])} on {fmt(st['arrival'])} "
                  f"(TD + 3); credit(s) of that amount that day do not fit the payer keywords: "
                  f"{h['Bank Reference']} – " + "; ".join(payer_fails(rules[st['code']], h)) +
                  (f" (all: {st['other_payer_refs']})" if " / " in st["held_refs"] else ""))
            res.update(**{"Remarks (Net amount)": h["Bank Reference"], "Suggested Bank Ref": st["held_refs"],
                          "Bank Statement Amount": h["Amount"], "Bank Statement As of Date": h["As of Date"], "Payer (ORG)": h["Payer"]})
        elif st is not None:                       # nothing on TD + 3 (on or before SD): not Credit Not Received
            label = label or S.label(S.AMOUNT_NOT_FOUND,
                f"no {st['code']} payment of {money(st['expected'])} on {fmt(st['arrival'])} (TD + 3 working days, "
                f"hard rule) – no {st['code']} credit that day and none of that amount by SD {fmt(tsd)}")

        if credit is not None:
            res.update(**{"Remarks (Net amount)": credit["Bank Reference"], "Bank Statement Amount": credit["Amount"],
                          "Bank Statement As of Date": credit["As of Date"], "Payer (ORG)": credit["Payer"]})
            if credit["As of Date"] < tsd:
                members = []
                for g in pay.values():
                    if g["credit"] is not None and g["credit"]["Bank Reference"] == credit["Bank Reference"]:
                        members += [m for m in g["members"] if not (g["kind"] == "short one" and m is g["short"])]
                    if g["resub_credit"] is not None and g["resub_credit"]["Bank Reference"] == credit["Bank Reference"]:
                        members.append(g["short"])
                found, missing = [], []
                for m in members:
                    msd, why = listing_in_tee(m)
                    (missing if msd is None else found).append((m, msd, why))
                if missing:
                    remaining, rem_text = None, ("④ not checked: " + "; ".join(w for _, _, w in missing))
                else:
                    remaining = r2(sum(m["Amount"] for m, msd, _ in found if msd >= tsd))
                    rem_text = f"{len(members)} trade(s) on the listing(s) paid by this ref"
                summary, problems, checks = four_item_check(
                    tsd, X.outstanding_vd, X.outstanding, credit["Bank Reference"], "SGD",
                    True, "", tee_ok, "transaction extract does not confirm the trade (see above)",
                    remaining, rem_text)
                o.checks += checks
                o.reviews += [p for p in problems if "transaction extract does not confirm" not in p]
                res["Outstanding Check"] = summary

        if label:
            status, reason = S.UNMATCHED, label
            if credit is not None:
                res["Suggested Bank Ref"], res["Remarks (Net amount)"] = credit["Bank Reference"], None
            elif nm:
                res["Remarks (Net amount)"] = None
        elif nm:
            status, reason = S.NAME_MISMATCH, nm
            if o.reviews:
                reason += " | also: " + "; ".join(o.reviews)
        elif cnr:
            status, reason = S.CREDIT_NOT_RECEIVED, cnr
            if o.reviews:
                reason += " | also: " + "; ".join(o.reviews)
        elif o.reviews:
            status, reason = S.PENDING_REVIEW, "Please confirm: " + "; ".join(o.reviews) + \
                f" | {rac} listing TD {fmt(row['TD'])}"
        else:
            status = S.RECONCILED
            reason = (f"{rac} listing TD {fmt(row['TD'])}; checked listing (agent code, Gross, TD, account, ISIN, "
                      f"Value Payment Date) and transaction extract" +
                      ("; money arrived before SD – four-item check passed"
                       if credit is not None and credit["As of Date"] < tsd else "; money received on SD"))
        res.update(Status=status, Reason=reason)
        S.hold_name_mismatch(res)                  # Name Mismatch: Remarks blank, ref in Suggested Bank Ref
        res.pop(S.RESERVED_REF, None)
        out.trades[idx], out.checks[idx] = res, o.checks

    _groups_view_payments(out, mine, pay, gid, X, rejected, listing_in_tee)
    return out


def _groups_view_payments(out: ModuleResult, mine, pay, gid, X, rejected, listing_in_tee):
    rank = {s: i for i, s in enumerate(S.PRIORITY)}
    for key, g in gid.items():
        st = pay.get(key)
        idxs = [i for i, r in out.trades.items() if r.get("Group ID") == g]
        if not idxs:
            continue
        rs = [out.trades[i] for i in idxs]
        worst = sorted(rs, key=lambda r: rank.get(r["Status"], 9))[0]
        t = mine.loc[idxs]
        c = st["credit"] if st else None
        out.groups.append({
            "Group ID": g, "Rule": f"{RULE} – {key[0]} TD {fmt(key[1])}", "Group By": "Agent bank listing (bank + scheme + TD)",
            "Currency": "SGD", "No. of Trades": len(idxs), "Funds": ", ".join(sorted(set(t["Fund"]))),
            "Trade Dates": ", ".join(f"{d:%d %b}" for d in sorted(set(t["Trade Date"]))),
            "Group Net Total": st["expected"] if st else None, "Expected Arrival": f"TD+3 = {fmt(st['arrival'])}" if st else "",
            "Status": worst["Status"], "Reason": worst["Reason"], "Remarks (Net amount)": worst.get("Remarks (Net amount)"),
            "Suggested Bank Ref": worst.get("Suggested Bank Ref"),
            S.RESERVED_REF: st["held"]["Bank Reference"] if st and st.get("held") is not None else None,
            "Bank Statement Amount": c["Amount"] if c is not None else None,
            "Bank Statement As of Date": c["As of Date"] if c is not None else None, "_index": idxs})

    today = {int(t["Trans Number"]): out.trades[i] for i, t in mine.iterrows() if i in out.trades}
    # ---- CPF Listing sheet: only the faxes (agent code + TD) with a trade of today's SD ----
    for key, st in sorted(pay.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if key not in gid:
            continue
        c = st["credit"]
        member_txns = {int(m["TXN"]) for m in st["members"]}
        rej_total = 0.0
        for _, r in st["rows"].iterrows():
            txn = int(r["TXN"])
            tt = X.tee.trade(txn)
            msd, why = listing_in_tee(r)
            code, reason, bank_ref = "", "", c["Bank Reference"] if c is not None else (st["multi"] or None)
            if txn not in member_txns:
                status, reason = S.ROW_REJECTION, rejected(txn)[1]
                rej_total += r["Amount"]
                bank_ref = None
            elif st["short"] is not None and txn == int(st["short"]["TXN"]):
                status = S.ROW_LEFT_OUT
                rc = st["resub_credit"]
                bank_ref = rc["Bank Reference"] if rc is not None else None
                reason = (f"paid later with {rc['Bank Reference']} on {fmt(rc['As of Date'])}" if rc is not None
                          else "not paid by SD (assumed resubmitted listing)")
                if txn in today:
                    reason += f" | today: {today[txn]['Status']}"
            elif txn in today:
                r_today = today[txn]
                status = S.ROW_RECONCILED_TODAY if r_today["Status"] == S.RECONCILED else r_today["Status"]
                code, reason = S.split_reason(r_today["Status"], r_today["Reason"])
                bank_ref = r_today.get("Remarks (Net amount)") or bank_ref
            elif msd is None:
                status, code, reason = S.UNMATCHED, S.NOT_IN_TEE, why
            elif msd > X.sd:
                status, reason = S.ROW_ADVANCE, f"SD {fmt(msd)}"
            elif msd == X.sd:
                status, code, reason = S.UNMATCHED, "", "SD is today but the trade is not in today's P&R Subscription"
            else:
                status, reason = X.earlier.status(txn, msd) if X.earlier is not None else \
                    (S.ROW_EARLIER_NOT_RECONCILED, "no earlier results available")
            if r.get("VPD Problem"):
                reason = (reason + "; " if reason else "") + str(r["VPD Problem"])
            out.view.append({
                "Status": status, "SD (TEE)": msd if msd is not None else (tt["SD (first snapshot)"] if tt else None),
                "Value Payment Date": r["VPD"], "Agent Code": key[0], "Listing File": str(r["File"]).split("/")[-1],
                "TD": key[1], "Fund": r["Fund"], "ISIN": r["ISIN"], "Account #": tt["Account #"] if tt else None,
                "TXN": txn, "Gross": r["Amount"], "Bank Ref": bank_ref, "Reason Code": code, "Reason": reason})
        listing_total = r2(st["rows"]["Amount"].sum())
        got = (f"received {c['Bank Reference']} on {fmt(c['As of Date'])} ({money(c['Amount'])})" if c is not None
               else f"payment: {st['kind']}")
        out.view.append({
            "Status": "Summary", "SD (TEE)": None, "Value Payment Date": None, "Agent Code": key[0],
            "Listing File": "", "TD": key[1], "Fund": "", "ISIN": "", "Account #": None, "TXN": None,
            "Gross": st["expected"], "Bank Ref": c["Bank Reference"] if c is not None else None, "Reason Code": "",
            "Reason": f"listing total {money(listing_total)} − rejected {money(rej_total)} = expected "
                      f"{money(st['expected'])} (TD + 3 = {fmt(st['arrival'])}); {got}"})

    # ---- payments (for the Bank Credits sheet): what each credit pays, today and later ----
    for st in pay.values():
        for credit, members, doc in ((st["credit"], st["members"], f"{st['code']} listing TD {fmt(st['td'])}"),
                                     (st["resub_credit"], [st["short"]] if st["short"] is not None else [],
                                      f"{st['code']} TXN left out of listing TD {fmt(st['td'])}")):
            if credit is None:
                continue
            ref = credit["Bank Reference"]
            p = out.payments.setdefault(ref, {"amount": r2(credit["Amount"]), "as_of": credit["As of Date"],
                                              "docs": [], "today": 0.0, "later": [], "earlier": [], "today_tns": [],
                                              "today_status": [], "unconfirmed": []})
            p["docs"].append(doc)
            for m in members:
                if st["kind"] == "short one" and credit is st["credit"] and m is st["short"]:
                    continue
                txn = int(m["TXN"])
                r_today = today.get(txn)
                if r_today is not None and r_today.get("Remarks (Net amount)") == ref:
                    p["today"] = r2(p["today"] + m["Amount"])
                    p["today_tns"].append(str(txn))
                    p["today_status"].append(r_today["Status"])
                    continue
                msd, _ = listing_in_tee(m)
                if r_today is not None or msd == X.sd:          # a trade of today that did not get this ref
                    p["unconfirmed"].append((txn, r_today["Status"] if r_today is not None else
                                             "SD today but not in today's P&R"))
                elif msd is None or msd > X.sd:
                    p["later"].append((txn, msd, r2(m["Amount"])))
                else:
                    p["earlier"].append((txn, msd, r2(m["Amount"])))
            out.credits[ref] = ("CPF/SRS " + st["code"], p["today_tns"], "; ".join(p["docs"]))
    # credits kept for a Name Mismatch (payer does not fit the mapping): white on the Bank Credits sheet
    for st in pay.values():
        if st["held"] is not None:
            ref = st["held"]["Bank Reference"]
            tns = [str(int(m["TXN"])) for m in st["members"] if int(m["TXN"]) in today]
            out.held[ref] = ("CPF/SRS " + st["code"], tns, f"{st['code']} listing TD {fmt(st['td'])}: payer does not "
                             f"fit the mapping – Name Mismatch, please confirm")
