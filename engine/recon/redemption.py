"""
redemption.py: the core matching logic for redemptions.

Overall flow:
    Step 0  Exchange / Transfer: look on the Subscription tab for a pair with "the same amount + the same dealer"
    Step 1  Grouping: match key + currency + settlement cycle (T+N)
    Step 2  Find by amount: a Bank Statement Detail Debit of the same day, same currency and exactly the same amount
    Step 3  Confirm by name: whether BNF (and BBK) hold the mapping keywords
    Step 4  Decide the status; last, check whether one bank entry was used by two groups

Statuses: Reconciled / Name Mismatch / Unmatched;
an individual investor's name that differs by a word or two → Matched - Pending Review (Remarks filled in).
What exactly is Unmatched is a fixed label at the start of Reason (see statuses.py).
Name Mismatch leaves Remarks empty; the closest name goes first in Suggested Bank Ref and is kept for that group.
"""
from datetime import date

import pandas as pd

from . import statuses as S
from .text_utils import (clean_spaces, contains_keyword, name_words, same_person, similar_person, similarity,
                         strip_brackets)

INDIVIDUAL_RULE_TEXT = "(individual: BNF = Account Name, any order)"

# Result columns the program puts in front of each trade (the left columns of the output)
RESULT_COLUMNS = ["Status", "Reason", "Group ID", "Remarks (Net amount)", "Suggested Bank Ref",
                  "Group Net Total", "Bank Statement Amount", "Bank Statement Beneficiary (BNF)", "Mapping Keyword"]

EXCHANGE_PATTERN = "exchange|transfer"   # "exchange" or "transfer" in Trans Type Desc = an exchange / transfer


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------
def closest(cands: pd.DataFrame, target: str):
    """Of several same-amount debits, the one whose payee (BNF) is closest to target (first in Suggested Bank Ref)."""
    if len(cands) == 1:
        return cands.iloc[0]
    scores = cands["BNF"].map(lambda b: similarity(b, target))
    return cands.loc[scores.idxmax()]


def several(cands: pd.DataFrame) -> str:
    """Add a sentence to Reason when several debits have the same amount."""
    return f" ({len(cands)} debits of this amount; the first suggested ref is the closest name)" if len(cands) > 1 else ""


def match_key(row) -> tuple:
    """
    Who the trade "belongs to" (match key), in order:
        1. Registration Agent Code (CPF/SRS is paid per agent bank)
        2. Dealer Account Number
        3. Account Name (for accounts without a dealer account)
    """
    if row["Registration Agent Code"]:
        return "Reg Agent Code", row["Registration Agent Code"]
    if row["Dealer Account Number"]:
        return "Dealer Account", row["Dealer Account Number"]
    return "Account Name", row["Account Name"]


def keyword_text(rules_for_key) -> str:
    """[("BNF", "PLATFORM FIN"), ("BBK", "EXAMPLE BANK")] → "BNF: PLATFORM FIN; BBK: EXAMPLE BANK", for display."""
    return "; ".join(f"{field}: {kw}" for field, kw in rules_for_key) if rules_for_key else "(none)"


def passes_name_check(debit, rules_for_key) -> bool:
    """Whether this bank entry fits every keyword of the dealer (with both BNF and BBK, both must fit)."""
    return all(contains_keyword(debit.get(field, ""), kw) for field, kw in rules_for_key)


def is_individual_cash(trade) -> bool:
    """
    Cash individual investor: P&R Account Type Desc = INDIVIDUAL and Tax Type = Cash.
    (CPF/SRS individuals have Tax Type CPFOA / SRS; they are paid in one lump per agent bank.)
    """
    return (clean_spaces(trade.get("Account Type Desc")).upper() == "INDIVIDUAL"
            and clean_spaces(trade.get("Tax Type")).upper() == "CASH")


def failed_keywords(debit, rules_for_key) -> list:
    """List the keywords that did not fit, for Reason."""
    return [f'{field} "{debit.get(field, "")}" does not contain "{kw}"'
            for field, kw in rules_for_key if not contains_keyword(debit.get(field, ""), kw)]


# ------------------------------------------------------------------
# Step 0: Exchange / Transfer
# ------------------------------------------------------------------
def pair_exchanges(trades: pd.DataFrame, is_exchange: pd.Series, sub_trades: pd.DataFrame) -> None:
    """
    For each exchange / transfer redemption, find one on the Subscription tab:
        - Trans Type Desc also exchange / transfer
        - the same Net Amount (absolute)
        - the same Dealer Account Number (Account Name when there is no dealer account)
    Each subscription is used once. The results go straight into trades.
    Pair found → Status = Reconciled, Reason starts with "Exchange - Not payout not required",
               Remarks = the trade's Trans Type Desc (e.g. "Exchange Out").
    """
    if sub_trades is None or sub_trades.empty:
        candidates = pd.DataFrame(columns=["Trans Number", "Net Amount", "Dealer Account Number", "Account Name"])
    else:
        candidates = sub_trades[sub_trades["Trans Type Desc"].str.contains(EXCHANGE_PATTERN, case=False, na=False)].copy()
    used = set()

    for idx in trades.index[is_exchange]:
        t = trades.loc[idx]
        amount = round(abs(t["Net Amount"]), 2)
        who_col = "Dealer Account Number" if t["Dealer Account Number"] else "Account Name"
        who = t[who_col]
        hit = candidates[(candidates[who_col] == who)
                         & (candidates["Net Amount"].abs().round(2) == amount)
                         & (~candidates.index.isin(used))]
        if not hit.empty:
            pair = hit.iloc[0]
            used.add(hit.index[0])
            trades.loc[idx, "Status"] = S.RECONCILED
            trades.loc[idx, "Reason"] = (f"{S.EXCH_REASON} – paired with Subscription Trans "
                                         f"{pair['Trans Number']} ({who}, Net {amount:,.2f})")
            trades.loc[idx, "Remarks (Net amount)"] = str(t["Trans Type Desc"]).strip()
        else:
            trades.loc[idx, "Status"] = S.UNMATCHED
            trades.loc[idx, "Reason"] = S.label(S.EXCH_PAIR_NOT_FOUND,
                                                 f"No exchange/transfer subscription with Net {amount:,.2f} for {who}")
        trades.loc[idx, "Group ID"] = "—"


# ------------------------------------------------------------------
# Steps 2–4: one group of trades vs Bank Statement
# ------------------------------------------------------------------
def match_group(key, currency, total, sample_trade, debits, rules, sd) -> dict:
    """
    Find the Bank Statement entry for one group of trades (it should be one payment at the bank); returns a result dict.
    total: the group's Net Amount total (positive)
    """
    rules_for_key = rules.get(key, [])
    result = {"Mapping Keyword": keyword_text(rules_for_key), "Remarks (Net amount)": None,
              "Suggested Bank Ref": None, "Bank Statement Amount": None, "Bank Statement Beneficiary (BNF)": None}

    # Step 2: exactly the same amount (both rounded to two decimals)
    cands = debits[(debits["Currency"] == currency) & (debits["Amount"] == total)]
    if cands.empty:
        result.update(Status=S.UNMATCHED,
                      Reason=S.label(S.AMOUNT_NOT_FOUND, f"No Bank Statement debit of {total:,.2f} {currency} on {sd:%d %b %Y}"))
        return result

    # Cash individual investor without its own mapping rule → the "same words, any order" name rule
    if not rules_for_key and is_individual_cash(sample_trade):
        account_name = sample_trade["Account Name"]
        result["Mapping Keyword"] = INDIVIDUAL_RULE_TEXT
        good = cands[cands["BNF"].map(lambda b: same_person(b, account_name))]
        if len(good) == 1:
            d = good.iloc[0]
            reason = "Amount and name matched (individual investor: same words as Account Name)"
            if len(cands) > 1:
                reason += f" (same amount appeared {len(cands)} times, chosen by name)"
            result.update(Status=S.RECONCILED, Reason=reason,
                          **{"Remarks (Net amount)": d["Bank Reference"], "Bank Statement Amount": d["Amount"],
                             "Bank Statement Beneficiary (BNF)": d["BNF"]})
        elif len(good) > 1:
            refs = " / ".join(good["Bank Reference"])
            result.update(Status=S.UNMATCHED,
                          Reason=S.label(S.MULTIPLE_MATCHES,
                                         f"{len(good)} Bank Statement debits of {total:,.2f} paid to {account_name}: {refs}"),
                          **{"Suggested Bank Ref": refs, "Bank Statement Amount": total,
                             "Bank Statement Beneficiary (BNF)": " / ".join(good["BNF"])})
        elif len(near := cands[cands["BNF"].map(lambda b: similar_person(b, account_name))]) == 1:
            # Names differ by a word or two (all words of one side in the other, at least 2 in common) → ref, needs a
            # person to confirm
            d = near.iloc[0]
            extra = name_words(strip_brackets(account_name)) ^ name_words(strip_brackets(d["BNF"]))
            reason = (f'Please confirm: BNF "{d["BNF"]}" and Account Name "{account_name}" differ only by '
                      f'{", ".join(sorted(extra))} (individual investor) | Amount matched')
            if len(cands) > 1:
                reason += f" (same amount appeared {len(cands)} times, chosen by name)"
            result.update(Status=S.PENDING_REVIEW, Reason=reason,
                          **{"Remarks (Net amount)": d["Bank Reference"], "Bank Statement Amount": d["Amount"],
                             "Bank Statement Beneficiary (BNF)": d["BNF"]})
        else:
            d = closest(cands, account_name)
            result.update(Status=S.NAME_MISMATCH,
                          Reason=(f'Amount matched, but BNF "{d["BNF"]}" does not have the same words as '
                                  f'Account Name "{account_name}" (individual investor)' + several(cands)),
                          **{"Remarks (Net amount)": d["Bank Reference"],
                             "Suggested Bank Ref": " / ".join(dict.fromkeys([d["Bank Reference"], *cands["Bank Reference"]])),
                             "Bank Statement Amount": d["Amount"],
                             "Bank Statement Beneficiary (BNF)": " / ".join(cands["BNF"])})
        return result

    # Dealer not in the mapping: the name cannot be confirmed; the closest entry is only given as a pointer
    if not rules_for_key:
        names = [sample_trade["Account Name"], sample_trade["Dealer Name"]]
        scored = sorted(((max(similarity(d["BNF"], n) for n in names), d) for _, d in cands.iterrows()),
                        key=lambda x: x[0], reverse=True)
        best_score, best = scored[0]
        result.update(Status=S.UNMATCHED,
                      Reason=S.label(S.MAPPING_MISSING,
                                     f"Amount matched ({len(cands)} debit(s)); '{key}' not in Dealer Mapping. "
                                     f"Best name similarity {best_score:.0%} – please add to mapping"),
                      **{"Suggested Bank Ref": best["Bank Reference"], "Bank Statement Amount": best["Amount"],
                         "Bank Statement Beneficiary (BNF)": best["BNF"]})
        return result

    # Step 3: confirm the name
    good = cands[cands.apply(lambda d: passes_name_check(d, rules_for_key), axis=1)]

    if len(good) == 1:
        d = good.iloc[0]
        reason = "Amount and name matched"
        if len(cands) > 1:
            reason += f" (same amount appeared {len(cands)} times, chosen by name)"
        result.update(Status=S.RECONCILED, Reason=reason,
                      **{"Remarks (Net amount)": d["Bank Reference"], "Bank Statement Amount": d["Amount"],
                         "Bank Statement Beneficiary (BNF)": d["BNF"]})
    elif len(good) > 1:
        refs = " / ".join(good["Bank Reference"])
        result.update(Status=S.UNMATCHED,
                      Reason=S.label(S.MULTIPLE_MATCHES, f"{len(good)} Bank Statement debits of {total:,.2f} with matching name: {refs}"),
                      **{"Suggested Bank Ref": refs, "Bank Statement Amount": total,
                         "Bank Statement Beneficiary (BNF)": " / ".join(good["BNF"])})
    else:
        d = closest(cands, keyword_text(rules_for_key))
        result.update(Status=S.NAME_MISMATCH,
                      Reason="Amount matched, but " + "; ".join(failed_keywords(d, rules_for_key)) + several(cands),
                      **{"Remarks (Net amount)": d["Bank Reference"],
                         "Suggested Bank Ref": " / ".join(dict.fromkeys([d["Bank Reference"], *cands["Bank Reference"]])),
                         "Bank Statement Amount": d["Amount"],
                         "Bank Statement Beneficiary (BNF)": " / ".join(cands["BNF"])})
    return result


# ------------------------------------------------------------------
# Main function
# ------------------------------------------------------------------
def reconcile_redemption(red_trades: pd.DataFrame, sub_trades: pd.DataFrame, bank_statement: pd.DataFrame,
                         rules: dict, cycles: dict, sd: date):
    """
    In: P&R redemption trades, subscription trades, Bank Statement, mapping rules, fund settlement cycles, settlement date
    Out: (trades, groups)
        trades: one row per trade, with the result columns
        groups: one row per group (= per bank payment)
    """
    trades = red_trades.copy()
    for col in RESULT_COLUMNS:
        trades[col] = None
    debits = bank_statement[(bank_statement["Data Type"] == "Detail Debits") & (bank_statement["As of Date"] == sd)]

    # Step 0
    is_exchange = trades["Trans Type Desc"].str.contains(EXCHANGE_PATTERN, case=False, na=False)
    pair_exchanges(trades, is_exchange, sub_trades)

    # Step 1: match key + settlement cycle
    keys = trades.apply(match_key, axis=1)
    trades["Match Key Type"] = [k[0] for k in keys]
    trades["Match Key"] = [k[1] for k in keys]
    trades["Settlement Cycle"] = trades["Fund"].map(cycles)

    no_cycle = ~is_exchange & trades["Settlement Cycle"].isna()
    trades.loc[no_cycle, "Status"] = S.UNMATCHED
    trades.loc[no_cycle, "Reason"] = trades.loc[no_cycle, "Fund"].map(
        lambda f: S.label(S.FUND_NOT_IN_MATRIX, f"Fund '{f}' not found in Fund Matrix – settlement cycle unknown"))
    trades.loc[no_cycle, "Group ID"] = "—"

    todo = ~is_exchange & ~no_cycle
    trades["Group Key"] = None
    trades.loc[todo, "Group Key"] = (trades.loc[todo, "Match Key"] + " | " + trades.loc[todo, "Currency"]
                                     + " | " + trades.loc[todo, "Settlement Cycle"])

    # Steps 2–4: match group by group
    group_rows = []
    for n, (gkey, g) in enumerate(trades[todo].groupby("Group Key", sort=False), start=1):
        gid = f"R{n:03d}"
        first = g.iloc[0]
        total = round(abs(g["Net Amount"].sum()), 2)
        res = match_group(first["Match Key"], first["Currency"], total, first, debits, rules, sd)
        group_rows.append({"Group ID": gid, "Match Key Type": first["Match Key Type"],
                           "Match Key": first["Match Key"], "Currency": first["Currency"],
                           "Settlement Cycle": first["Settlement Cycle"], "No. of Trades": len(g),
                           "Funds": ", ".join(sorted(g["Fund"].unique())), "Group Net Total": total,
                           "_index": list(g.index), **res})

    # One bank entry Reconciled / Pending Review in two or more groups → all become Unmatched (Bank Entry Used Twice)
    used = {}
    for gr in group_rows:
        if gr["Status"] in (S.RECONCILED, S.PENDING_REVIEW):
            used.setdefault(gr["Remarks (Net amount)"], []).append(gr["Group ID"])
    for gr in group_rows:
        ref = gr["Remarks (Net amount)"]
        if gr["Status"] in (S.RECONCILED, S.PENDING_REVIEW) and len(used[ref]) > 1:
            others = ", ".join(g for g in used[ref] if g != gr["Group ID"])
            gr.update(Status=S.UNMATCHED, Reason=S.label(S.USED_TWICE, f"Bank ref {ref} also matched group {others}"),
                      **{"Suggested Bank Ref": ref, "Remarks (Net amount)": None})

    # A Name Mismatch whose Remarks entry is used by another group → Remarks left empty, so one payment is not
    # pasted back twice
    taken = {}
    for gr in group_rows:
        if gr["Status"] in (S.RECONCILED, S.PENDING_REVIEW, S.NAME_MISMATCH) and gr["Remarks (Net amount)"]:
            taken.setdefault(gr["Remarks (Net amount)"], []).append(gr["Group ID"])
    for gr in group_rows:
        ref = gr["Remarks (Net amount)"]
        if gr["Status"] == S.NAME_MISMATCH and ref and len(taken[ref]) > 1:
            others = ", ".join(g for g in taken[ref] if g != gr["Group ID"])
            gr.update(Reason=gr["Reason"] + f" (bank ref {ref} is also used by group {others})",
                      **{"Remarks (Net amount)": None})

    # Name Mismatch never fills Remarks – the bank ref goes to Suggested Bank Ref and stays reserved
    for gr in group_rows:
        S.hold_name_mismatch(gr)

    # Write each group's result back to every trade in it
    for gr in group_rows:
        for idx in gr["_index"]:
            for col in RESULT_COLUMNS:
                if col in gr:
                    trades.at[idx, col] = gr[col]

    groups = pd.DataFrame(group_rows).drop(columns="_index") if group_rows else pd.DataFrame()
    return trades, groups
