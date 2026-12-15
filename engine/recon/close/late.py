"""
late.py — late payments received for an earlier SD.

A trade whose money had not arrived by its SD is written in the Outstanding Report under "Credits not received"
(Description "Non Receipt of Subscription Trade (TR …) monies"). When a credit arrives later, it is that trade's
money only if every check passes:
  1. still owed      the previous day's report lists the trade (TR = Trans Number); the extract still has it and it
                     has not been reversed (a reversed trade is a rejection, not a late payment)
  2. free credit     not used for any trade today, not an advance payment already in the previous report, not a collection transfer
  3. amount          exactly the amount owed (CPF/SRS: Gross, the agent bank pays the listing amount; others: Net),
                     or the total of several late trades of the same dealer (same TD, or all of them)
  4. payer           the dealer's usual keywords (Agent_Payer_Rules / Breakdown_Dealers / Sub_Payment_Rules)
  5. text            a TD in the text must be the trade's TD; ISINs in the text must include the trade's ISIN
  6. date            when the Comments give the expected date (TD + 3, breakdown pay date), the credit is on it
  7. one answer      only one credit fits the trade(s) and the credit fits only them
All pass → "matched" (yellow); only check 6 fails → "review" (green: confirm by filling the ref into that SD's P&R);
anything else → not matched (white; listed when the amount fits, to explain why).
"""
import re
from datetime import date, datetime

import pandas as pd

from ..subscription import RuleBook, _payer_ok, parse_text_td
from ..text_utils import clean_spaces
from ..ext.agent_bank import payer_ok as agent_payer_ok
from ..ext.breakdown import _credit_ok as breakdown_payer_ok
from .osfile import CNR

LATE_DESC = re.compile(r"non[\s-]*re(?:c|ce)ipt|late payment", re.I)
ISIN = re.compile(r"\b([A-Z]{2}[A-Z0-9]{9}\d)\b")
EXPECTED = re.compile(r"\bon (\d{1,2}) ([A-Za-z]{3})[a-z]*\.?(?:,? (\d{4}))?")
MATCHED, REVIEW, NO_MATCH = "matched", "review", "not matched"


def late_rows(os_rows: pd.DataFrame) -> pd.DataFrame:
    """Late payment rows of the previous day's report (not the rejections)."""
    if os_rows is None or os_rows.empty:
        return pd.DataFrame()
    x = os_rows[(os_rows["Section"] == CNR) & os_rows["Description"].astype(str).str.contains(LATE_DESC)
                & ~os_rows["Description"].astype(str).str.contains("rejection", case=False)]
    return x[x["TR"].astype(str) != ""].copy()


def expected_date(comments, after: date):
    m = EXPECTED.search(str(comments or ""))
    if not m:
        return None
    year = int(m.group(3)) if m.group(3) else after.year
    try:
        d = datetime.strptime(f"{m.group(1)} {m.group(2)} {year}", "%d %b %Y").date()
    except ValueError:
        return None
    if not m.group(3) and d < after:
        d = d.replace(year=d.year + 1)
    return d


def _amount_owed(t) -> float:
    gross, net = t.get("Gross Amount"), t.get("Net Amount")
    use = gross if clean_spaces(t.get("Registration Agent Code")) else net
    return round(float(use or 0), 2)


def _payer(t, credit, book: RuleBook, mapping) -> tuple:
    ac = clean_spaces(t.get("Registration Agent Code")).upper()
    if ac:
        rule = mapping.agent_rules.get(ac) if mapping is not None else None
        return agent_payer_ok(rule, credit), f"agent bank keywords for {ac}"
    dealer = mapping.dealer_of_account(t.get("Dealer Account Number")) if mapping is not None else ""
    if dealer:
        return breakdown_payer_ok(mapping.dealers[dealer], credit), f"{dealer} payer keyword"
    rule = book.find(pd.Series(t)) if book is not None else None
    if rule is None:
        return False, "dealer not in Dealer Mapping"
    return _payer_ok(rule, credit), f"payer keyword of {rule['key']}"


def _text_ok(trades: list, credit) -> tuple:
    text = clean_spaces(credit["Text"]).upper()
    notes = []
    ttd = parse_text_td(credit["Text"])
    tds = {t["Trade Date"] for t in trades}
    if ttd and ttd not in tds:
        notes.append(f"text TD {ttd:%d %b} ≠ trade TD {', '.join(f'{d:%d %b}' for d in sorted(tds))}")
    isins = set(ISIN.findall(text)) | set(re.findall(r"SG\d{10}", text.replace(" ", "")))
    if isins:
        miss = [t["ISIN"] for t in trades if clean_spaces(t["ISIN"]).upper() not in isins]
        if miss:
            notes.append(f"text ISIN {', '.join(sorted(isins))} does not include {', '.join(miss)}")
    return not notes, "; ".join(notes)


def date_note_of(pair) -> str:
    for name, ok, why in pair["checks"]:
        if name == "6 later trade" and ok:
            return why.split("; ", 1)[-1]
    return ""


def _later_same_amount(group, amount: float, sd: date, tee) -> list:
    """Trans Numbers of purchases of the same dealer, SD after today, with the same amount (not the late trades)."""
    if tee is None:
        return []
    t0 = group[0]["tee"]
    agent = clean_spaces(t0.get("Registration Agent Code")).upper()
    acct = clean_spaces(t0.get("Dealer Account Number")).upper()
    p = tee.purchases()
    if p is None or not len(p):
        return []
    if agent:
        p = p[p["Registration Agent Code"].astype(str).str.strip().str.upper() == agent]
        amt = p["Gross Amount"]
    else:
        p = p[p["Dealer Account Number"].astype(str).str.strip().str.upper() == acct]
        amt = p["Net Amount"]
    mine = {str(i["tr"]) for i in group}
    def as_date(d):
        if isinstance(d, datetime):
            return d.date()
        return d if isinstance(d, date) else None
    later = p["SD (first snapshot)"].map(lambda d: as_date(d) is not None and as_date(d) > sd)
    hit = p[(pd.to_numeric(amt, errors="coerce").round(2) == round(amount, 2)) & later
            & (~p["Trans Number"].astype(str).isin(mine))]
    return [str(x) for x in hit["Trans Number"]]


def find_late_payments(sd: date, os_rows: pd.DataFrame, credits: pd.DataFrame, used_refs: set, tee,
                       book: RuleBook, mapping) -> dict:
    """
    Returns {"received": [dict, ...], "waiting": [dict, ...], "by_ref": {bank ref: dict}}.
    credits = today's Detail Credits (engine format: Bank Reference, Amount, Currency, Payer, Text, Collection, As of Date).
    used_refs = bank refs used today by any trade (they are not offered).
    """
    late = late_rows(os_rows)
    out = {"received": [], "waiting": [], "by_ref": {}}
    if late.empty:
        return out
    prev_dnr = set()
    if os_rows is not None and not os_rows.empty:
        prev_dnr = {clean_spaces(v).upper() for v in os_rows.loc[os_rows["Section"] != CNR, "Transaction Nb"]}
    items = []
    for _, r in late.iterrows():
        t = tee.trade(r["TR"]) if tee is not None else None
        rev = tee.reversal(r["TR"]) if tee is not None and str(r["TR"]).isdigit() else ""
        items.append({"tr": str(r["TR"]), "row": r, "tee": t, "reversed": rev,
                      "owed": abs(float(r["Amount"] or 0)), "currency": r["Currency"],
                      "expected": expected_date(r["Comments"], r["SD (date)"] or sd)})
    usable = [i for i in items if i["tee"] is not None and not i["reversed"]]
    groups = [[i] for i in usable]
    by_key = {}
    for i in usable:
        t = i["tee"]
        key = clean_spaces(t.get("Registration Agent Code")) or clean_spaces(t.get("Dealer Account Number"))
        by_key.setdefault(key, []).append(i)
    for key, its in by_key.items():
        if len(its) > 1:
            by_td = {}
            for i in its:
                by_td.setdefault(i["tee"]["Trade Date"], []).append(i)
            groups += [g for g in by_td.values() if len(g) > 1]
            groups.append(its)
    seen, uniq = set(), []
    for g in groups:
        k = frozenset(i["tr"] for i in g)
        if k not in seen:
            seen.add(k)
            uniq.append(g)

    cands = credits[(~credits["Collection"].astype(bool)) & (credits["As of Date"] == sd)
                    & (~credits["Bank Reference"].isin(used_refs))] if credits is not None and len(credits) else credits
    pairs = []
    for g in uniq:
        amount = round(sum(_amount_owed(i["tee"]) for i in g), 2)
        cur = g[0]["currency"]
        for _, c in cands.iterrows():
            if c["Currency"] != cur or abs(round(float(c["Amount"]), 2) - amount) > 0.005:
                continue
            checks = [("1 still owed", True, "in the previous report; in the extract, not reversed"),
                      ("2 free credit", clean_spaces(c["Bank Reference"]).upper() not in prev_dnr,
                       "already an advance payment in the previous report" if clean_spaces(
                           c["Bank Reference"]).upper() in prev_dnr else "not used today"),
                      ("3 amount", True, f"{amount:,.2f}")]
            ok, why = _payer(g[0]["tee"], c, book, mapping)
            checks.append(("4 payer", ok, why))
            ok, why = _text_ok([i["tee"] for i in g], c)
            checks.append(("5 text", ok, why or "no TD / ISIN conflict"))
            # 6: the expected date in Comments is information only; instead the money must not
            #    fit a later trade of the same dealer with the same amount (it could be that trade's advance payment)
            exp = sorted({i["expected"] for i in g if i["expected"]})
            got = c["As of Date"]
            if not exp:
                date_note = "no expected date in Comments"
            elif got in exp:
                date_note = f"on the expected date {got:%d %b}"
            else:
                days = (got - exp[0]).days
                date_note = (f"{abs(days)} day(s) {'later' if days > 0 else 'earlier'} than expected "
                             f"({exp[0]:%d %b})")
            later = _later_same_amount(g, amount, sd, tee)
            checks.append(("6 later trade", not later, "a later trade of the same dealer has this amount: "
                           + ", ".join(later) + " – may be its advance payment" if later else
                           f"no later trade of this amount; {date_note}"))
            pairs.append({"group": g, "credit": c, "amount": amount, "checks": checks})
    # 7: one answer – a credit fitting several groups, or a group fitting several credits, is not decided
    for n, p in enumerate(pairs):
        p["id"] = n
    good = {p["id"] for p in pairs if all(ok for name, ok, _ in p["checks"] if not name.startswith("6"))}
    n_credit, n_group, n_tr = {}, {}, {}
    for p in pairs:
        if p["id"] not in good:
            continue
        ref, k = p["credit"]["Bank Reference"], frozenset(i["tr"] for i in p["group"])
        n_credit[ref] = n_credit.get(ref, 0) + 1
        n_group[k] = n_group.get(k, 0) + 1
        for i in p["group"]:
            n_tr[i["tr"]] = n_tr.get(i["tr"], 0) + 1
    for p in pairs:
        k = frozenset(i["tr"] for i in p["group"])
        unique = (p["id"] in good and n_credit[p["credit"]["Bank Reference"]] == 1 and n_group[k] == 1
                  and all(n_tr[i["tr"]] == 1 for i in p["group"]))
        p["checks"].append(("7 one answer", unique,
                            "only this credit and these trades" if unique else "other credits / trades also fit"))
        failed = [name for name, ok, _ in p["checks"] if not ok]
        p["result"] = MATCHED if not failed else REVIEW if failed == ["6 later trade"] else NO_MATCH
    received_trs = set()
    for p in pairs:
        if p["result"] == NO_MATCH and any(q["result"] != NO_MATCH and q["credit"]["Bank Reference"] ==
                                           p["credit"]["Bank Reference"] for q in pairs):
            continue
        g, c = p["group"], p["credit"]
        rows = [i["row"] for i in g]
        d = {"TR": ", ".join(i["tr"] for i in g), "SD": min(r["SD (date)"] for r in rows if r["SD (date)"]) if any(
                 r["SD (date)"] for r in rows) else None,
             "Fund": " / ".join(sorted({clean_spaces(i["tee"].get("Fund")) for i in g})),
             "Dealer": clean_spaces(g[0]["tee"].get("Dealer Name")) or clean_spaces(
                 g[0]["tee"].get("Registration Agent Code")),
             "Amount": p["amount"], "Bank Reference": c["Bank Reference"], "Received": c["As of Date"],
             "Result": p["result"], "Date note": date_note_of(p),
             "Checks": "; ".join(f"{n}: {'ok' if ok else 'NO'} ({w})" for n, ok, w in p["checks"]),
             "trs": [i["tr"] for i in g]}
        d["Action"] = {MATCHED: "None – treated as received",
                       REVIEW: f"Confirm (a later trade has the same amount): fill {c['Bank Reference']} into the P&R of SD "
                               f"{d['SD']:%d %b} (Remarks) and set Status Reconciled" if d["SD"] else "Confirm",
                       NO_MATCH: "Not matched – check"}[p["result"]]
        out["received"].append(d)
        if p["result"] != NO_MATCH:
            out["by_ref"][c["Bank Reference"]] = d
            received_trs |= set(d["trs"])
    for i in items:
        if i["tr"] in received_trs:
            continue
        r = i["row"]
        note = ("reversed in the extract – a rejection, not a late payment" if i["reversed"] else
                "not in the transaction extract" if i["tee"] is None else "")
        out["waiting"].append({"TR": i["tr"], "SD": r["SD (date)"], "Fund": r["Fund"], "Amount": r["Amount"],
                               "Days": (sd - r["SD (date)"]).days if r["SD (date)"] else None,
                               "Comments": r["Comments"], "Note": note})
    return out


# ======================= Debit Not Realized paid later =======================
DNR_ROW = re.compile(r"Payment for Trade ref\s*(\d{6,8})\s*withheld", re.I)
DNR_ROW_ANY = re.compile(r"Payment for Trade ref\s*\d{6,8}\s*withheld", re.I)   # the same rows, no group to extract


def dnr_rows(os_rows: pd.DataFrame) -> pd.DataFrame:
    """Redemption payments held back in the previous report (Debits not realized, 'Payment for Trade ref X withheld')."""
    if os_rows is None or os_rows.empty:
        return pd.DataFrame()
    x = os_rows[(os_rows["Section"] != CNR) & os_rows["Description"].astype(str).str.contains(DNR_ROW_ANY)]
    return x.assign(TR=x["Description"].astype(str).str.extract(DNR_ROW, expand=False))


def find_dnr_payments(sd: date, os_rows: pd.DataFrame, debits: pd.DataFrame, used_refs: set, tee, red_rules: dict,
                      earlier_red=None) -> dict:
    """
    A held-back redemption payment is paid when:
      a) a person filled the payment's bank ref and Reconciled into the P&R of the original SD, or
      b) exactly one of today's Bank Statement debits, not used by today's trades, has the amount and the payee fits the
         Redemption name rules of that trade (Red_Name_Rules; individual investor: same words as the Account Name).
    Returns {"paid": [...], "review": [...], "waiting": [...]}; every item has TR, SD, Fund, Amount, Currency.
    """
    from ..redemption import match_key, passes_name_check
    from ..text_utils import same_person
    out = {"paid": [], "review": [], "waiting": []}
    rows = dnr_rows(os_rows)
    if rows.empty:
        return out
    deb = debits if debits is not None else pd.DataFrame(columns=["Bank Reference", "Amount", "Currency", "BNF"])
    deb = deb[~deb["Bank Reference"].astype(str).str.upper().isin({str(u).upper() for u in used_refs})]
    seen = {}
    for _, r in rows.iterrows():
        tr, amount = str(r["TR"]), round(abs(float(r["Amount"] or 0)), 2)
        item = {"TR": tr, "SD": r["SD (date)"], "Fund": r["Fund"], "Amount": amount, "Currency": r["Currency"],
                "trs": [tr], "Bank Reference": "", "How": ""}
        # a) the original SD's P&R
        fin = earlier_red(r["SD (date)"]) if earlier_red is not None and r["SD (date)"] else None
        if fin is not None and len(fin):
            hit = fin[fin["Trans Number"].astype(str).str.replace(r"\.0$", "", regex=True) == tr]
            if len(hit) and hit.iloc[0]["Final Status"] == S_RECONCILED and \
                    re.fullmatch(r"\d{7}[A-Z][0-9A-Z]{3,7}", clean_spaces(hit.iloc[0]["Final Remarks"]).upper()):
                item.update({"Bank Reference": clean_spaces(hit.iloc[0]["Final Remarks"]),
                             "How": f"P&R of SD {r['SD (date)']:%d %b}: ref filled, Reconciled"})
                out["paid"].append(item)
                continue
        # b) today's debits
        cands = deb[(deb["Currency"] == r["Currency"]) & (deb["Amount"].round(2) == amount)]
        t = tee.trade(tr) if tee is not None else None
        if t is not None:
            item["_key"] = match_key({"Registration Agent Code": clean_spaces(t.get("Registration Agent Code")),
                                      "Dealer Account Number": clean_spaces(t.get("Dealer Account Number")),
                                      "Account Name": clean_spaces(t.get("Account Name"))})[1]
            item["_name"] = clean_spaces(t.get("Account Name"))
        if cands.empty:
            out["waiting"].append(item)
            continue
        if t is None:
            item["How"] = f"{len(cands)} debit(s) of this amount, but TR {tr} is not in the transaction extract – check"
            out["review"].append(item)
            continue
        key = match_key({"Registration Agent Code": clean_spaces(t.get("Registration Agent Code")),
                         "Dealer Account Number": clean_spaces(t.get("Dealer Account Number")),
                         "Account Name": clean_spaces(t.get("Account Name"))})[1]
        rules = red_rules.get(key, []) if red_rules else []
        if rules:
            good = cands[cands.apply(lambda d: passes_name_check(d, rules), axis=1)]
            how = f"payee fits the name rules of {key}"
        else:
            name = clean_spaces(t.get("Account Name"))
            good = cands[cands["BNF"].map(lambda b: bool(name) and same_person(b, name))] if "BNF" in cands else cands.iloc[0:0]
            how = "payee = Account Name (individual investor)"
        good = good[~good["Bank Reference"].isin(seen)]
        if len(good) == 1:
            ref = good.iloc[0]["Bank Reference"]
            seen[ref] = tr
            item.update({"Bank Reference": ref, "How": f"one debit {ref} of {amount:,.2f}; {how}"})
            out["paid"].append(item)
        else:
            item["How"] = (f"{len(good)} debits of {amount:,.2f} fit the payee – pick one" if len(good) > 1 else
                           f"{len(cands)} debit(s) of {amount:,.2f}, payee does not fit {key} – check")
            out["review"].append(item)
    # several held-back payments of one dealer paid together in one debit (e.g. 28 Jul: 10,471.30 + 8,895.17)
    groups = {}
    for i in out["waiting"]:
        if i.get("_key"):
            groups.setdefault((i["_key"], i["Currency"]), []).append(i)
    for (key, cur), its in groups.items():
        if len(its) < 2:
            continue
        total = round(sum(i["Amount"] for i in its), 2)
        cands = deb[(deb["Currency"] == cur) & (deb["Amount"].round(2) == total) & (~deb["Bank Reference"].isin(seen))]
        rules = red_rules.get(key, []) if red_rules else []
        good = cands[cands.apply(lambda d: passes_name_check(d, rules), axis=1)] if rules and len(cands) else \
            cands[cands["BNF"].map(lambda b: bool(its[0]["_name"]) and same_person(b, its[0]["_name"]))] \
            if len(cands) and "BNF" in cands else cands.iloc[0:0]
        if len(good) == 1:
            ref = good.iloc[0]["Bank Reference"]
            seen[ref] = key
            for i in its:
                out["waiting"].remove(i)
                i.update({"Bank Reference": ref, "How": f"one debit {ref} of {total:,.2f} pays TR "
                                                        f"{', '.join(x['TR'] for x in its)} together; payee fits {key}"})
                out["paid"].append(i)
    return out


S_RECONCILED = "Reconciled"
