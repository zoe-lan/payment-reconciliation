"""
platform_c.py — Platform C (PLC0000001) checks added through the engine's extension hooks.

Grouping (TD + Cycle), usual arrival day and the 4-working-day window are unchanged. Two changes:
  * money arrives before SD → four-item check instead of the five-item Outstanding check
      ① the credit's Text TD and payer match (already checked by the engine)
      ② transaction extract: trade there, not reversed, fund / TD / Net equal, SD (first snapshot) = today
      ③ previous day's Outstanding still holds the ref
      ④ Outstanding balance = Platform C trades of the same TD and cycle with SD on or after today
  * a credit larger than today's trades of the TD (first day of a TD split across SDs) is accepted only when the
    difference equals Platform C trades of the same TD and cycle with a later SD in the transaction extract
    (one combination only) → Pending Review listing those trades; otherwise Unmatched (Amount Not Found)
On the later SD the engine's Outstanding-based match stays Pending Review; the extract checks are added to the Reason.
"""
from itertools import combinations

import pandas as pd

from .common import four_item_check, fmt, money, r2, tee_differences

PAYS_WHOLE_TD = "TD + Cycle"
MAX_COMBINATION = 12


class PlatformCChecks:
    def __init__(self, X):
        self.X = X
        self.partial = {}      # {bank ref: (amount used for today's trades, [(trans, SD, amount) for later SDs])}

    # -- helpers ---------------------------------------------------------
    def _applies(self, rule) -> bool:
        return bool(rule) and rule.get("group_by") == PAYS_WHOLE_TD and self.X.tee.available

    def _cycle(self, ctx, fund):
        return ctx.funds.get(str(fund).upper(), {}).get("sub_cycle", "")

    def _same_td_cycle(self, ctx, rule, g) -> pd.DataFrame:
        """Platform C purchases in the extract with the group's TD(s) and cycle(s)."""
        p = self.X.tee.purchases([rule["key"]])
        if p.empty:
            return p
        tds = set(g["Trade Date"])
        cycles = {self._cycle(ctx, f) for f in g["Fund"]}
        p = p[p["Trade Date"].isin(tds) & (p["Currency"] == g["Currency"].iloc[0])]
        return p[[self._cycle(ctx, f) in cycles for f in p["Fund"]]]

    def _tee_confirms(self, ctx, g) -> tuple:
        bad = []
        for _, t in g.iterrows():
            tt = self.X.tee.trade(t["Trans Number"])
            if tt is None:
                bad.append(f"TXN {t['Trans Number']} not in the transaction extract (or reversed)")
                continue
            diffs = tee_differences(tt, {"dealer": str(t["Dealer Account Number"]).strip().upper(), "fund": t["Fund"],
                                         "currency": t["Currency"], "td": t["Trade Date"], "net": t["Net Amount"]})
            if diffs:
                bad.append(f"TXN {t['Trans Number']}: extract differs ({'; '.join(diffs)})")
            if tt["SD (first snapshot)"] != ctx.sd:
                bad.append(f"TXN {t['Trans Number']}: extract SD {fmt(tt['SD (first snapshot)'])} (first snapshot) "
                           f"≠ SD {fmt(ctx.sd)}")
        return not bad, "; ".join(bad)

    # -- hooks called by the engine ---------------------------------------
    def early_payment_check(self, ctx, rule, g, credit, total):
        if not self._applies(rule):
            return None
        tee_ok, tee_text = self._tee_confirms(ctx, g)
        same = self._same_td_cycle(ctx, rule, g)
        remaining = r2(same[same["SD (first snapshot)"] >= ctx.sd]["Net Amount"].sum()) if len(same) else None
        summary, problems, _ = four_item_check(
            ctx.sd, ctx.outstanding_vd, self.X.outstanding, credit["Bank Reference"], g["Currency"].iloc[0],
            True, "", tee_ok, tee_text, remaining,
            "Platform C trades of the same TD and cycle with SD on or after today (transaction extract)")
        return summary, problems

    def later_sd_check(self, ctx, rule, g, credit, diff):
        """First day of a TD split across SDs: explain the extra amount from the transaction extract."""
        if not self._applies(rule):
            return True, ""
        same = self._same_td_cycle(ctx, rule, g)
        later = same[(same["SD (first snapshot)"] > ctx.sd) & ~same["Trans Number"].isin(list(g["Trans Number"]))] \
            if len(same) else same
        later = later.sort_values("Trans Number") if len(later) else later
        hits = []
        if len(later) and r2(later["Net Amount"].sum()) == r2(diff):
            hits = [list(later.index)]
        elif 0 < len(later) <= MAX_COMBINATION:
            for n in range(1, len(later)):
                for combo in combinations(later.index, n):
                    if r2(later.loc[list(combo), "Net Amount"].sum()) == r2(diff):
                        hits.append(list(combo))
                        if len(hits) > 1:
                            break
                if len(hits) > 1:
                    break
        if len(hits) != 1:
            found = ", ".join(f"{int(r['Trans Number'])} {r['Fund']} SD {fmt(r['SD (first snapshot)'])} "
                              f"{money(r['Net Amount'])}" for _, r in later.iterrows()) or "none"
            why = "more than one combination fits" if len(hits) > 1 else "they do not add up to it"
            return False, (f"bank ref {credit['Bank Reference']} ({money(credit['Amount'])}) is {money(diff)} more than "
                           f"today's trades of TD {', '.join(fmt(d) for d in sorted(set(g['Trade Date'])))}; Platform C "
                           f"trades of the same TD and cycle with a later SD in the transaction extract: {found} – {why}")
        rows = later.loc[hits[0]]
        listed = "; ".join(f"TXN {int(r['Trans Number'])} {r['Fund']} SD {fmt(r['SD (first snapshot)'])} "
                           f"{money(r['Net Amount'])}" for _, r in rows.iterrows())
        self.partial[credit["Bank Reference"]] = (
            r2(credit["Amount"] - diff), [(int(r["Trans Number"]), r["SD (first snapshot)"], r2(r["Net Amount"]))
                                          for _, r in rows.iterrows()])
        return True, f"transaction extract explains the {money(diff)}: {listed} (record as advance payment)"

    def late_sd_check(self, ctx, rule, g, credit, os_text, reason):
        """Later SD of a split TD: add extract checks ② and ④ to the engine's Outstanding-based match."""
        if not self._applies(rule):
            return os_text, reason
        tee_ok, tee_text = self._tee_confirms(ctx, g)
        same = self._same_td_cycle(ctx, rule, g)
        remaining = r2(same[same["SD (first snapshot)"] >= ctx.sd]["Net Amount"].sum()) if len(same) else None
        summary, problems, _ = four_item_check(
            ctx.sd, ctx.outstanding_vd, self.X.outstanding, credit["Bank Reference"], g["Currency"].iloc[0],
            True, "", tee_ok, tee_text, remaining, "Platform C trades of the same TD and cycle (transaction extract)")
        extra = "four-item check passed" if not problems else "four-item check: " + "; ".join(problems)
        return f"{os_text} | {summary}", f"{reason}; {extra}"
