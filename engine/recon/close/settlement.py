"""
settlement.py — what to settle on Platform A Desktop today.

Step 1/2  Redemption (SGD / USD): P&R − Exchange/Transfer − Rejected − PAC − Debit Not Realized
          1a/2a: Debit Not Realized of an earlier SD paid today (settled one by one, not in the count)
Step 3/4  Purchase   (SGD / USD): P&R − Exchange/Transfer − Rejected − PAC − Credit Not Received
          3a: trades of an earlier SD whose late payment arrived today (settled one by one, not in the count)
Step 5/6  All        (SGD / USD): Exchange/Transfer (Redemption + Subscription) + PAC (Wire; Direct settles itself)
Each trade is counted once, in the first category that fits (E/T, Rejected, PAC, CNR / DNR).
"""
import re

import pandas as pd

from .. import statuses as S
from ..text_utils import clean_spaces

EXCHANGE = re.compile(r"exchange|transfer", re.I)
NET_BROKERS = ("BRA", "BRC", "PLB", "BRD")       # Outstanding "Net Settlement Brokers"


def _category(t) -> str:
    desc = clean_spaces(t.get("Trans Type Desc"))
    if EXCHANGE.search(desc):
        return "E/T"
    if t["Final Status"] == S.REJECTED:
        return "Rejected"
    if desc.upper() == "PAC":
        return "PAC"
    if t["Final Status"] == S.CREDIT_NOT_RECEIVED:
        return "CNR"
    if t["Final Status"] == S.DEBIT_NOT_REALIZED:
        return "DNR"
    return "settle"


def build(red: pd.DataFrame, sub: pd.DataFrame, late_received: list, dnr_paid: list = ()) -> dict:
    out = {"steps": [], "lists": {}, "net": [], "notes": [], "late": [], "dnr_paid": []}
    red = red.copy()
    sub = sub.copy()
    red["Cat"] = [_category(t) for _, t in red.iterrows()]
    sub["Cat"] = [_category(t) for _, t in sub.iterrows()]
    step = 0
    for side, df, label in (("Redemption", red, "Redemption"), ("Purchase", sub, "Purchase")):
        for cur in ("SGD", "USD"):
            step += 1
            x = df[df["Currency"].astype(str).str.upper() == cur]
            n = {k: int((x["Cat"] == k).sum()) for k in ("E/T", "Rejected", "PAC", "CNR", "DNR", "settle")}
            out["steps"].append({"Step": str(step), "Currency": cur, "Platform A Trans Type": label,
                                 "Formula": "P&R − E/T − Rejected − PAC" + (" − CNR" if side == "Purchase" else " − DNR"),
                                 "P&R trades": len(x), "E/T": n["E/T"], "Rejected": n["Rejected"], "PAC": n["PAC"],
                                 "CNR": n["CNR"] if side == "Purchase" else None,
                                 "DNR": n["DNR"] if side == "Redemption" else None, "To settle": n["settle"]})
            out["lists"][f"{step} {cur} {label}"] = x[x["Cat"] == "settle"]
            if side == "Redemption":
                dp = [d for d in dnr_paid if d.get("Currency", "SGD") == cur]
                if dp:
                    out["steps"].append({"Step": f"{step}a", "Currency": cur,
                                         "Platform A Trans Type": "Earlier SD – Debit Not Realized paid today",
                                         "Formula": "settle one by one (Trans Number), not in the count",
                                         "To settle": len(dp)})
            if side == "Purchase":
                lr = [d for d in late_received if d.get("Currency", "SGD") == cur]
                if lr:
                    out["steps"].append({"Step": f"{step}a", "Currency": cur,
                                         "Platform A Trans Type": "Earlier SD – late payment received today",
                                         "Formula": "settle one by one (Trans Number), not in the count",
                                         "To settle": sum(len(d["trs"]) for d in lr)})
    for cur in ("SGD", "USD"):
        step += 1
        parts = []
        for df in (red, sub):
            x = df[df["Currency"].astype(str).str.upper() == cur]
            parts.append(x[(x["Cat"] == "E/T") | ((x["Cat"] == "PAC") &
                                                  (x["Direct or Wire"].astype(str).str.upper() != "DIRECT"))])
        allx = pd.concat(parts)
        out["steps"].append({"Step": str(step), "Currency": cur, "Platform A Trans Type": "All",
                             "Formula": "E/T (Red + Sub) + PAC (Red + Sub, Wire)",
                             "E/T": int((allx["Cat"] == "E/T").sum()), "PAC": int((allx["Cat"] == "PAC").sum()),
                             "To settle": len(allx)})
        out["lists"][f"{step} {cur} All"] = allx
    for df in (red, sub):
        d = df[df["Direct or Wire"].astype(str).str.upper() == "DIRECT"]
        for _, t in d.iterrows():
            out["notes"].append(f"{t['Trans Number']} is Direct – settles itself on Platform A; not counted")
    # G/N → Net
    s = sub[sub["Cat"] == "settle"]
    for _, t in s.iterrows():
        pct = clean_spaces(t.get("Dealer %"))
        if pct in ("", "0.00 %", "0 %") or clean_spaces(t.get("Registration Agent Code")):
            continue
        code = clean_spaces(t.get("Dealer Code")).upper()
        row = {"Trans Number": t["Trans Number"], "Fund": t.get("Fund"), "Dealer Code": code,
               "Dealer Name": t.get("Dealer Name"), "Gross": t.get("Gross Amount"), "Dealer %": pct,
               "Net": t.get("Net Amount")}
        if code in NET_BROKERS:
            out["net"].append(row)
    # paid Net although not a net-settlement broker → check (amount of the credit = Net total ≠ Gross total)
    rec = sub[(sub["Final Status"] == S.RECONCILED) & sub["Final Remarks"].astype(str).str.match(r"^\d{7}[A-Z]")]
    for ref, g in rec.groupby("Final Remarks"):
        codes = {clean_spaces(c).upper() for c in g["Dealer Code"]}
        if codes & set(NET_BROKERS) or any(clean_spaces(a) for a in g["Registration Agent Code"]):
            continue
        net, gross = round(g["Net Amount"].sum(), 2), round(g["Gross Amount"].sum(), 2)
        if abs(net - gross) > 0.005 and "Bank Statement Amount" in g.columns and g["Bank Statement Amount"].notna().any():
            paid = round(float(g["Bank Statement Amount"].dropna().iloc[0]), 2)
            if abs(paid - net) < 0.005:
                out["notes"].append(f"{', '.join(map(str, g['Trans Number']))} ({', '.join(sorted(codes))}) paid Net "
                                    f"{net:,.2f} but is not a net-settlement broker – check G/N")
    for d in late_received:
        for tr in d["trs"]:
            out["late"].append({"Trans Number": tr, "Original SD": d["SD"], "Fund": d["Fund"], "Dealer": d["Dealer"],
                                "Amount": d["Amount"], "Bank Ref": d["Bank Reference"], "Received": d["Received"]})
    for d in dnr_paid:
        out["dnr_paid"].append({"Trans Number": d["TR"], "Original SD": d["SD"], "Fund": d.get("Fund"),
                                "Amount": d["Amount"], "Bank Ref": d.get("Bank Reference"), "How": d.get("How")})
    out["excluded"] = pd.concat([red[red["Cat"] != "settle"].assign(Tab="Redemption"),
                                 sub[sub["Cat"] != "settle"].assign(Tab="Subscription")])
    return out
