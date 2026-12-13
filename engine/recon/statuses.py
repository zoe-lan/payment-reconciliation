"""
statuses.py: the names, colours and required actions of every status, in one place.

To change a colour or a status name, change only this file.
Colours are Excel hex: two digits red, two green, two blue.

Redemptions and subscriptions use the same scheme:
    Status only says "what you need to do"; "why" goes in Reason. An Unmatched Reason starts with a fixed label,
    so Excel can filter Reason by "begins with".
"""

# ---------------- Statuses ----------------
RECONCILED = "Reconciled"                       # grey: done (exchange / transfer pairs included)
PENDING_REVIEW = "Matched - Pending Review"     # light blue: matched, needs your final review
NAME_MISMATCH = "Name Mismatch"                 # light red: amount found, name does not fit; Remarks empty (ref in Suggested Bank Ref)
UNMATCHED = "Unmatched"                         # light red: every other case that does not match; see the label at the start of Reason
MANUAL_CPF = "Manual - CPF/SRS"                 # light yellow: not handled by the program (subscriptions)
MANUAL_BREAKDOWN = "Manual - Breakdown Dealer"  # light yellow (subscriptions)
MANUAL = "Manual"                               # light yellow (subscriptions)
# money backed by a payment document but not received by SD (agent bank listing / dealer breakdown)
CREDIT_NOT_RECEIVED = "Credit Not Received"     # light red: record in Outstanding "Credits not received"
REJECTED = "Rejected"                           # grey: rejected trade (rejection advice / reversal); Remarks "Rejection"
                                                #

# ---------------- Reason labels of Unmatched ----------------
AMOUNT_NOT_FOUND = "Amount Not Found"
MAPPING_MISSING = "Mapping Missing"
MULTIPLE_MATCHES = "Multiple Matches"
USED_TWICE = "Bank Entry Used Twice"
FUND_NOT_IN_MATRIX = "Fund Not in Fund Matrix"
EXCH_PAIR_NOT_FOUND = "Exchange Pair Not Found"
# the engine new modules: CPF/SRS agent banks, Platform A / Platform B breakdowns, Platform C
BREAKDOWN_NOT_FOUND = "Breakdown Not Found"
BREAKDOWN_TOTAL_MISMATCH = "Breakdown Total Mismatch"
BREAKDOWN_LINE_NOT_FOUND = "Breakdown Line Not Found"
LISTING_NOT_FOUND = "Listing Not Found"
AGENT_BANK_PAYMENT_SHORT = "Agent Bank Payment Short"
NOT_IN_TEE = "Not in Transaction Extract"
REJECTION_REMARK = "Rejection"                    # Remarks for rejected CPF/SRS trades (status Rejected since v0.4)

# Exchange / Transfer pair found: Status = Reconciled, Reason starts with this; Remarks = Trans Type Desc
# (e.g. "Exchange Out")
EXCH_REASON = "Exchange - Not payout not required"   # the name already used on the P&R Table sheet

# (label, action needed): order = display order on the Summary sheet
UNMATCHED_LABELS = [
    (AMOUNT_NOT_FOUND,    "Investigate: payment not found in Bank Statement"),
    (MAPPING_MISSING,     "Add this dealer to Dealer Mapping (Suggested Bank Ref has the likely entry)"),
    (MULTIPLE_MATCHES,    "Choose the correct bank entry manually"),
    (USED_TWICE,          "Decide which group the bank entry belongs to"),
    (FUND_NOT_IN_MATRIX,  "Add fund to Fund Matrix, then re-run"),
    (EXCH_PAIR_NOT_FOUND, "Find the matching exchange/transfer on the other tab"),
    (BREAKDOWN_NOT_FOUND, "Save the dealer's breakdown for that payment day, then re-run"),
    (BREAKDOWN_TOTAL_MISMATCH, "Breakdown lines do not add up to the payment – check with the dealer"),
    (BREAKDOWN_LINE_NOT_FOUND, "Trade is in no breakdown of the last 10 working days – check with the dealer"),
    (LISTING_NOT_FOUND, "No listing row agrees with P&R – save the listing or check listing vs P&R, then re-run"),
    (AGENT_BANK_PAYMENT_SHORT, "Agent bank payment differs from the listing – check which trades were not paid"),
    (NOT_IN_TEE, "Check the trade in the Transaction Extract Extended (missing, reversed or different)"),
]


def label(tag: str, text: str) -> str:
    """Unmatched Reason: fixed label + colon + details, e.g. 'Amount Not Found: No Bank Statement debit of …'"""
    return f"{tag}: {text}"


def label_of(reason) -> str:
    """The label at the start of Reason; an empty string when there is none."""
    reason = str(reason or "")
    for tag, _ in UNMATCHED_LABELS:
        if reason.startswith(tag + ":"):
            return tag
    return ""


def split_reason(status, reason) -> tuple:
    """
    the engine result files show the reason in two columns:
      Reason Code = the fixed label (Unmatched labels, or the Exchange text); empty for every other status
      Reason      = the detail only
    Inside the program the reason keeps the "Label: detail" form, so matching code and the original tool stay the same.
    """
    text = "" if reason is None or reason != reason else str(reason)
    if text.startswith(EXCH_REASON):
        return EXCH_REASON, text[len(EXCH_REASON):].lstrip(" –-:;")
    tag = label_of(text)
    if tag and status == UNMATCHED:
        return tag, text[len(tag) + 1:].strip()
    return "", text


# (status name, fill colour, font colour, action needed): order = display order on the Summary sheet
LIGHT_RED, DARK_RED = "FFC7CE", "9C0006"
STATUS_TABLE = [
    (RECONCILED,       "D9D9D9", "000000", "None – done"),
    (REJECTED,         "D9D9D9", "000000", "None – done (goes to Outstanding: Credits not received)"),
    (PENDING_REVIEW,   "DDEBF7", "000000", "Confirm the bank reference (Reason says why)"),
    (NAME_MISMATCH,    LIGHT_RED, DARK_RED, "Check the name – Remarks is left blank; the bank ref is in Suggested Bank Ref, fill it in after checking"),
    (UNMATCHED,        LIGHT_RED, DARK_RED, "See the Reason Code"),
    (CREDIT_NOT_RECEIVED, LIGHT_RED, DARK_RED, "Record in Outstanding – Credits not received (Reason gives the amount)"),
    (MANUAL_CPF,       "FFF2CC", "000000", "Reconcile manually (CPF/SRS)"),
    (MANUAL_BREAKDOWN, "FFF2CC", "000000", "Reconcile manually with the dealer's payment breakdown"),
    (MANUAL,           "FFF2CC", "000000", "Reconcile manually"),
]
RED_STATUSES = [RECONCILED, PENDING_REVIEW, NAME_MISMATCH, UNMATCHED]   # statuses redemptions can have

# the engine Subscription summary: the two old Manual statuses are no longer used
SUB_STATUSES = [RECONCILED, REJECTED, PENDING_REVIEW, NAME_MISMATCH, UNMATCHED, CREDIT_NOT_RECEIVED, MANUAL]
# one group or trade with several findings takes the first status in this order
PRIORITY = [UNMATCHED, NAME_MISMATCH, MANUAL, CREDIT_NOT_RECEIVED, PENDING_REVIEW, REJECTED, RECONCILED]

# status of each line on the Platform A / Platform B Breakdown and CPF Listing sheets
ROW_RECONCILED_EARLIER = "Reconciled earlier"
ROW_RECONCILED_TODAY = "Reconciled today"
ROW_ADVANCE = "Advance payment"
ROW_EARLIER_NOT_RECONCILED = "Earlier SD – not reconciled"
ROW_REJECTION = "Rejection"
ROW_LEFT_OUT = "Left out of payment"

COLORS = {name: (fill, font) for name, fill, font, _ in STATUS_TABLE}
ACTIONS = {name: action for name, _, _, action in STATUS_TABLE}
LABEL_ACTIONS = dict(UNMATCHED_LABELS)


# ---------------- Name Mismatch: Remarks left blank ----------------
RESERVED_REF = "Reserved Bank Ref"   # group column (not written to the result file): the bank entry kept for this group


def hold_name_mismatch(gr: dict) -> dict:
    """
    the engine never fills Remarks for Name Mismatch: the chosen bank ref goes to the front of Suggested Bank Ref
    and into the Reason, and is kept in RESERVED_REF so no other trade uses that bank entry.
    Other statuses are returned unchanged.
    """
    if gr.get("Status") != NAME_MISMATCH:
        return gr
    ref = gr.get("Remarks (Net amount)")
    ref = ref if ref and ref == ref else None
    sugg = [r.strip() for r in str(gr.get("Suggested Bank Ref") or "").split("/") if r.strip() and r.strip() != "nan"]
    if ref:
        sugg = [ref] + [r for r in sugg if r != ref]
        gr["Reason"] = f"{gr.get('Reason') or ''} | suggested bank ref {ref} – Remarks left blank: check, then fill it in"
    gr["Suggested Bank Ref"] = " / ".join(dict.fromkeys(sugg)) or None
    gr[RESERVED_REF] = ref
    gr["Remarks (Net amount)"] = None
    return gr


# ---------------- Bank Credits colours ----------------
# yellow = every trade on it Reconciled and the whole amount used today; green = Matched - Pending Review;
# orange = part used today, the rest is advance payment for a later SD; white = Unmatched / Name Mismatch / Manual,
# not matched today, or advance payment only; grey = collection account. One credit, several statuses: white > orange >
# green > yellow.
CREDIT_COLOUR_LEGEND = ("Colours: yellow = Reconciled, used up today; green = Matched - Pending Review; "
                        "orange = partly used today, the rest is advance payment for a later SD; white = Unmatched, "
                        "Name Mismatch, Manual, not matched today or advance payment only; grey = collection account. "
                        "Several statuses on one credit: white > orange > green > yellow.")


def credit_colour(statuses, advance: bool = False, used_today: bool = True) -> str:
    """Colour key of one Bank Statement credit from the statuses of the trades / groups it pays today."""
    statuses = [s for s in statuses if s]
    if not used_today or not statuses:
        return "white"
    if any(s not in (RECONCILED, PENDING_REVIEW) for s in statuses):
        return "white"
    if advance:
        return "partial"
    if PENDING_REVIEW in statuses:
        return "review"
    return "matched"


# ---------------- P&R Status (v0.4) ----------------
# The result file has a "P&R Status" column next to Remarks: columns D:E are pasted together into the P&R
# (Subscription B:C, Redemption E:F). Only the three final values are pre-filled; every status that still needs a
# person (Pending Review, Name Mismatch, Unmatched, Manual) is left blank, so the closing run stops until it is filled.
PR_STATUS = "P&R Status"
DEBIT_NOT_REALIZED = "Debit Not Realized"      # Redemption paid later (e.g. missing SSI)
PR_FINAL = (RECONCILED, CREDIT_NOT_RECEIVED, REJECTED, DEBIT_NOT_REALIZED)
FINAL_BY_SIDE = {"Subscription": (RECONCILED, CREDIT_NOT_RECEIVED, REJECTED),
                 "Redemption": (RECONCILED, REJECTED, DEBIT_NOT_REALIZED)}


def pr_status(status, remarks) -> str:
    """The value pre-filled in the result file's P&R Status column."""
    if str(remarks or "").strip().upper().startswith("REJECT") or status == REJECTED:
        return REJECTED
    if status in (RECONCILED, CREDIT_NOT_RECEIVED):
        return status
    return ""


def final_status(value) -> str:
    """A P&R Status typed by a person → one of PR_FINAL, or '' when it is not final."""
    text = " ".join(str(value or "").split()).upper()
    for s in PR_FINAL:
        if text == s.upper():
            return s
    return ""
