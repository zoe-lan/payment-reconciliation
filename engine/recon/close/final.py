"""
final.py — the final statuses a person put into the saved P&R.

Subscription tab: Remarks in column B, Status in column C. Redemption tab: Remarks in column E, Status in column F
(column C is the custodian side and is not used). Every trade must be Reconciled, Credit Not Received or Rejected;
otherwise the closing run produces nothing but the list of trades that are not final.
Redemption has no Credit Not Received; it has Debit Not Realized instead.
"""
import re

import pandas as pd

from .. import statuses as S
from ..text_utils import clean_spaces

REMARKS = "Remarks (Net amount)"
BANK_REF_IN = re.compile(r"\b\d{7}[A-Z][0-9A-Z]{3,7}\b")


def status_column(pr_sheet) -> str:
    """Name of the Status column right after 'Remarks (Net amount)' (Redemption: 'Status.1')."""
    names = [name for _, name in pr_sheet.headers]
    cols = list(pr_sheet.trades.columns)
    i = names.index(REMARKS)
    want = names[i + 1]
    # pandas renames a second "Status" to "Status.1": find the trades column at the same position
    j = cols.index(REMARKS)
    return cols[j + 1] if j + 1 < len(cols) else want


def read_final(pr_sheet, side: str) -> tuple:
    """(trades with 'Final Status' / 'Final Remarks', list of trades that are not final)."""
    t = pr_sheet.trades.copy()
    col = status_column(pr_sheet)
    allowed = S.FINAL_BY_SIDE.get(side, S.PR_FINAL)
    typed = [S.final_status(v) for v in t[col]]
    t["Final Status"] = [v if v in allowed else "" for v in typed]
    t["Final Remarks"] = [clean_spaces(v) for v in t[REMARKS]]
    t["Final Remarks"] = t["Final Remarks"].where(t["Final Remarks"].str.upper() != "NONE", "")
    bad = []
    for _, r in t[t["Final Status"] == ""].iterrows():
        bad.append({"Tab": side, "P&R row": int(r["excel_row"]), "Trans Number": r["Trans Number"],
                    "Dealer": r.get("Dealer Name"), "Fund": r.get("Fund"), "Net Amount": r.get("Net Amount"),
                    "Status in P&R": clean_spaces(r[col]), "Remarks in P&R": clean_spaces(r[REMARKS]),
                    "Allowed": " / ".join(allowed)})
    return t, bad


def infer_final(trades: pd.DataFrame, side: str = "Subscription") -> pd.DataFrame:
    """
    History (backtest): the old P&R has no final Status, so it is inferred from the manual Remarks:
    bank ref → Reconciled; Rejection → Rejected; empty / NON RECEIPT / rec date … → Credit Not Received;
    Exchange → Reconciled; any other note → Reconciled with no ref. Redemption: Exchange / 'not payout' →
    Reconciled; a bank ref anywhere in the note → Reconciled; Rejection → Rejected; any other note or empty → Debit Not
    Realized (e.g. 'withhold payment until KYC documents received').
    """
    t = trades.copy()
    st, rm = [], []
    for idx, v in zip(t.index, t[REMARKS]):
        text = clean_spaces(v)
        if isinstance(v, float) and v == v and v.is_integer():
            text = str(int(v))
        u = text.upper()
        if side == "Redemption":
            # History Redemption tab: exchanges carry "Exchange – not payout" in the second Status;
            # a note without a bank ref ("withhold payment until KYC…", "Release on value date 29 Sep") = held back
            s1 = clean_spaces(trades.at[idx, "Status.1"]) if "Status.1" in trades.columns else ""
            ref = BANK_REF_IN.search(u)
            if re.search(r"EXCHANGE|NOT PAYOUT", s1.upper()) or u.startswith("EXCHANGE"):
                st.append(S.RECONCILED); rm.append(text or "Exchange")
            elif u.startswith("REJECT"):
                st.append(S.REJECTED); rm.append(S.REJECTION_REMARK)
            elif ref:
                st.append(S.RECONCILED); rm.append(ref.group(0))
            else:
                st.append(S.DEBIT_NOT_REALIZED); rm.append("")
            continue
        if u in ("", "NONE", "NAN") or "RECIEPT" in u or "RECEIPT" in u or u.startswith("REC DATE"):
            st.append(S.CREDIT_NOT_RECEIVED); rm.append("")
        elif u.startswith("REJECT"):
            st.append(S.REJECTED); rm.append(S.REJECTION_REMARK)
        else:
            st.append(S.RECONCILED); rm.append(text)
    t["Final Status"], t["Final Remarks"] = st, rm
    return t
