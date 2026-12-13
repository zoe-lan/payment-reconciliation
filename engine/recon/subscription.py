"""
subscription.py: the core matching logic for subscriptions.

Overall flow (one P&R subscription trade comes in):
    Step 1  Set aside what the program does not match: Exchange / Transfer (matched on the Redemption tab),
             funds not in the Fund Matrix, CPF/SRS (has a Registration Agent Code), dealers with Handling = Manual
    Step 2  Group by the Group By of Sub_Payment_Rules and add up Net Amount within each group
    Step 3  Look in the Bank Statement Detail Credits for money of exactly the same amount:
             value date from 4 working days before SD up to SD; money that came before SD but is no longer in the
             previous day's Outstanding is not a candidate; money in the collection account is left out
    Step 4  Check the Text: payer keyword, the items marked "Y" in the mapping, the general fund-name / TD rules
    Step 5  Early payments (value date before SD) are also checked against the previous day's Outstanding:
             amount + TD + SD + fund + ref
    Last    Value date unlike the habit, or a pick among same-amount credits → Matched - Pending Review;
             the same credit used by two groups → Unmatched (Bank Entry Used Twice)

Also handled:
    - Group By = TD + Cycle: the dealer pays all of one TD at once. When a fund holiday splits one TD over two SDs:
        first day (when the money comes): a credit for the same TD, larger than the day's total → ref, Pending Review
        later SD: the previous day's Outstanding recorded the trade (amount, TD, SD, fund, ref) → ref, Pending Review
    - Several identical trades of one dealer, with as many identical credits that all pass the checks →
      one credit per trade, Pending Review
    - Fund names are looked for in the OBI part only (a bank address in the full Text could read as a fund name)
    - "… FUND FOR PB CLIENT" (a pooled private-bank payment) is treated like "… FUNDS FOR … CLIENT": no fund check
    - The payer keyword can be written "OGB: …" to check the OGB= line instead

Status priority: hard mismatch (Unmatched, Name Mismatch) > Manual > Matched - Pending Review > Reconciled.
Remarks hold only the bank reference; every explanation goes in Reason. Name Mismatch leaves Remarks empty
(the ref goes in Suggested Bank Ref).
"""
import re
from dataclasses import dataclass, field
from datetime import date
from difflib import SequenceMatcher

import pandas as pd

from . import statuses as S
from .collection import is_collection
from .text_utils import clean_spaces, is_blank, normalize, similarity
from .workdays import add_business_days, business_days_between, is_business_day

# Result columns the program puts in front of each trade (the left columns of the output; column 4 = Remarks,
# pasted back into column B of the P&R Subscription tab)
SUB_RESULT_COLUMNS = ["Status", "Reason", "Group ID", "Remarks (Net amount)", "Suggested Bank Ref",
                      "Group Net Total", "Bank Statement Amount", "Bank Statement As of Date", "Outstanding Check",
                      "Payer (ORG)", "Mapping Rule"]

LOOKBACK_DAYS = 4                       # money arrives at the earliest 4 working days before SD (the 4th day included)

# Which holidays to skip when counting working days for the arrival habit (Expected Arrival):
#   SD                        → no counting: the P&R SD is used as is (it already allows for fund holidays)
#   TD+N                      → skips weekends and Singapore public holidays, NOT fund holidays
#                               (dealers pay on the Nth bank working day after the order, not later for a fund holiday)
#   Dealer SD (weekends + SG public holidays) (formerly "Dealer SD (weekends only)", counted the same way)
#                             → TD + settlement cycle, skipping weekends and SG public holidays, not fund holidays
# This only affects "value date unlike the habit → Matched - Pending Review", not whether a match is found.
# The two switches are kept in case this changes: swap True / False.
#   HABIT_DEALER_SD_SKIPS_PUBLIC_HOLIDAYS = False → count Monday to Friday only; landing on a public holiday moves
#   on to the next bank working day
HABIT_TD_SKIPS_FUND_HOLIDAYS = False
HABIT_DEALER_SD_SKIPS_PUBLIC_HOLIDAYS = True
EXCHANGE_PATTERN = "exchange|transfer"  # "exchange" or "transfer" in Trans Type Desc = exchange / transfer

# Bank Credits sheet: money of dealers handled by hand shows who it is in Recon Status (display only)
MANUAL_PAYERS = [("PLATFORMAFINANCIAL", "Manual dealer – Platform A"),
                 ("PLATFORMBSECURITIES", "Manual dealer – Platform B"),
                 ("CPF", "Manual – CPF/SRS")]

# Fund-name recognition: these "common words" are not core words of a fund (any fund name may hold them)
STOP_WORDS = {"NORTHWIND", "STANDARD", "FUND", "FUNDS", "CLASS", "SGD", "USD", "THE", "OF", "A",
              "ACC", "INC", "SELECT", "PORTFOLIO", "L1"}
FUZZY_MIN_LENGTH = 6      # words of 6+ letters may be spelled slightly differently
FUZZY_RATIO = 0.85        # similarity ≥ 85% counts as the same word (e.g. INDONEDIA ≈ INDONESIA)

# How the TD can be written in Text (Text has its spaces removed and is upper-cased first)
TD_PATTERNS = [
    (r"TRADEDATE(\d{4}-\d{2}-\d{2})", "%Y-%m-%d"),          # e.g. TRADEDATE 2026-09-10
    (r"DEALINGDATE(\d{1,2}/\d{1,2}/\d{4})", "%d/%m/%Y"),     # e.g. DEALING DATE 10/09/2026
    (r"DEALINGDATE(\d{1,2}[A-Z]{3}\d{4})", "%d%b%Y"),        # e.g. DEALING DATE 10 SEP 2026
    (r"(?:TRADEDATE|TD)(\d{1,2}[A-Z]{3}\d{2})", "%d%b%y"),   # e.g. TRADE DATE 10SEP26, TD 10SEP26
    (r"TD(\d{1,2}\.\d{1,2}\.\d{4})", "%d.%m.%Y"),            # e.g. TD16.3.2026
    (r"(\d{1,2}-[A-Z]{3}-\d{2})", "%d-%b-%y"),               # e.g. "BANK-FUND 24-JUL-26"
]


# ==================================================================
# Helpers
# ==================================================================
def _date_text(d) -> str:
    return f"{d:%d %b %Y}" if d else ""


def _num_text(v) -> str:
    """Number → how it is written in Text: 1000562.0 → "1000562"."""
    if is_blank(v):
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return normalize(v)


def payer_of(text, org) -> str:
    """Payer: the ORG= line of Text; with no ORG= line, the first line (not a numbered line starting with "/")."""
    if clean_spaces(org):
        return clean_spaces(org)
    for line in str(text or "").splitlines():
        line = clean_spaces(line)
        if line and not line.startswith("/"):
            return line
    return ""


def ogb_of(text) -> str:
    """Paying bank: the OGB= line of Text (cut where OBI= follows on the same line)."""
    m = re.search(r"^\s*OGB\s*=(.*)$", str(text or ""), flags=re.MULTILINE)
    return clean_spaces(re.split(r"OBI\s*=", m.group(1))[0]) if m else ""


def obi_part(text) -> str:
    """
    The part of Text from OBI= on (the payment details). Fund names are looked for in this part only:
    the full Text also holds the bank address (e.g. "SINGAPORE 018982"), which could join with "EQUITY" in the OBI
    and read as a Singapore equity fund.
    No OBI= in Text → the whole Text.
    """
    s = str(text or "")
    i = s.upper().find("OBI=")
    return s[i:] if i >= 0 else s


def is_combined_payment(obi_compact: str) -> bool:
    """
    Pooled payments whose OBI names no fund (no fund-name check, still Reconciled):
      "… FUNDS FOR … CLIENT" (e.g. "BEING SUBSCRIPTION FOR <MANAGER> FUNDS FOR PB CLIENT")
      "… FOR PB CLIENT"      (e.g. "BEING SUBSCRIPTION FOR <MANAGER> EQUITY FUND FOR PB CLIENT")
    obi_compact = the normalised OBI (no spaces or punctuation, upper case).
    """
    return ("FUNDSFOR" in obi_compact and "CLIENT" in obi_compact) or "FORPBCLIENT" in obi_compact


def _ref_in_text(text) -> str:
    m = re.search(r"/REF-\s*([A-Z0-9]+)", str(text or "").upper())
    return m.group(1) if m else ""


def is_truncated(text) -> bool:
    """Long Bank Statement Text is cut off and ends with "+"."""
    return str(text or "").rstrip().endswith("+")


def parse_text_td(text):
    """Read the TD from Text (None when there is none)."""
    s = re.sub(r"\s+", "", str(text or "").upper())
    for pattern, fmt in TD_PATTERNS:
        m = re.search(pattern, s)
        if m:
            try:
                return pd.to_datetime(m.group(1), format=fmt).date()
            except (ValueError, TypeError):
                continue
    return None


def units_in_text(units, compact_text: str) -> bool:
    """Whether the P&R Units appear after QTY in Text (2 to 4 decimals, written in different ways)."""
    try:
        u = float(units)
    except (TypeError, ValueError):
        return False
    forms = {normalize(f"{u:.2f}"), normalize(f"{u:.3f}"), normalize(f"{u:.4f}"),
             normalize(("%f" % u).rstrip("0").rstrip("."))}
    return any(("QTY" + f) in compact_text for f in forms)


class FundFinder:
    """
    Which funds the Bank Statement Text names:
      1. each fund's "core words": its name without common words (manager name, FUND, CLASS…; plural S dropped)
      2. Text in upper case → abbreviations expanded from Sub_Fund_Abbrev (GLB → GLOBAL) → spaces and punctuation out
      3. ALL core words found → Text names this fund (words of 6+ letters may differ by a letter or two)
    """

    def __init__(self, fund_names: dict, abbrev: list):
        self.abbrev = abbrev
        self.cores = {code: self._core(name) for code, name in fund_names.items() if name}
        self._cache = {}

    @staticmethod
    def _core(name) -> list:
        words = [w for w in re.findall(r"[A-Z0-9]+", str(name).upper()) if w not in STOP_WORDS]
        return [w[:-1] if len(w) > 4 and w.endswith("S") else w for w in words]

    def _expand(self, upper_text: str) -> str:
        for a, b in self.abbrev:
            upper_text = re.sub(rf"\b{re.escape(a)}\b", b, upper_text)
        return upper_text

    @staticmethod
    def _fuzzy(word: str, text: str) -> bool:
        if len(word) < FUZZY_MIN_LENGTH:
            return False
        n = len(word)
        return any(SequenceMatcher(None, word, text[i:i + n]).ratio() >= FUZZY_RATIO
                   for i in range(len(text) - n + 1))

    def mentioned(self, text) -> dict:
        """{fund code: how it was found}: "exact" = as written; "abbrev" = via an abbreviation; "fuzzy" = close spelling."""
        key = str(text or "")
        if key in self._cache:
            return self._cache[key]
        upper = key.upper()
        plain, expanded = normalize(upper), normalize(self._expand(upper))
        found = {}
        for code, words in self.cores.items():
            if not words:
                continue
            if len(words) > 1 and not any(w in expanded for w in words):
                continue                           # no core word at all: no need to try spelling differences
            how = "exact"
            for w in words:
                if w in plain:
                    continue
                if w in expanded:
                    how = "abbrev" if how == "exact" else how
                elif self._fuzzy(w, expanded):
                    how = "fuzzy"
                else:
                    break
            else:
                found[code] = how
        self._cache[key] = found
        return found


# ==================================================================
# Payment rules (Sub_Payment_Rules)
# ==================================================================
class RuleBook:
    """Find the Sub_Payment_Rules row for a trade."""

    def __init__(self, rules: list):
        self.contains = [r for r in rules if r["key_type"] == "Account Name Contains"]
        self.by_key = {}
        for r in rules:
            if r["key_type"] != "Account Name Contains":
                self.by_key.setdefault((r["key_type"], clean_spaces(r["key"]).upper()), []).append(r)

    @staticmethod
    def _pick(cands: list, currency: str):
        """The row for this currency first, else the row with a blank Currency."""
        exact = [r for r in cands if r["currency"] == currency]
        blank = [r for r in cands if not r["currency"]]
        return (exact or blank or [None])[0]

    def find(self, trade):
        """
        Which rule row a trade uses:
          1. Account Name holds the text of an "Account Name Contains" row → that row (the currency must fit)
          2. otherwise look up the Key by Registration Agent Code → Dealer Account Number → Account Name (first filled)
        Several rows for one Key: the row for this currency first, else the row with a blank Currency. None → None.
        """
        currency = clean_spaces(trade["Currency"]).upper()
        account_name = normalize(trade["Account Name"])
        hits = [r for r in self.contains if normalize(r["key"]) and normalize(r["key"]) in account_name]
        picked = self._pick(hits, currency) if hits else None
        if picked is not None:
            return picked
        for key_type, col in (("Reg Agent Code", "Registration Agent Code"),
                              ("Dealer Account", "Dealer Account Number"), ("Account Name", "Account Name")):
            value = clean_spaces(trade[col]).upper()
            if value:
                return self._pick(self.by_key.get((key_type, value), []), currency)
        return None


def rule_text(rule) -> str:
    """One rule row as a sentence, for the Mapping Rule column of the result."""
    if rule is None:
        return "(no rule)"
    checks = [name for flag, name in (("isin", "ISIN"), ("qty", "QTY"), ("account", "Account #"),
                                      ("fund_name", "Fund Name"), ("fund_code", "Fund Code")) if rule[flag]]
    parts = [f"Sub_Payment_Rules row {rule['row']}: {rule['key_type']} {rule['key']}"
             + (f" ({rule['currency']})" if rule["currency"] else "")]
    if rule["handling"] != "Auto":
        return parts[0] + f" | {rule['handling']}"
    field_note = " (OGB)" if rule.get("payer_field") == "OGB" else ""
    parts.append(f"Payer{field_note}: {rule['payer'] or '(not checked)'}")
    if checks:
        parts.append("Check: " + ", ".join(checks))
    parts.append(f"Group: {rule['group_by']}")
    parts.append(f"Arrival: {rule['arrival']}")
    return " | ".join(parts)


# ==================================================================
# Everything the matching uses, in one place
# ==================================================================
@dataclass
class SubContext:
    sd: date
    credits: pd.DataFrame          # Detail Credits, As of Date ≤ SD, collection-account money removed
    outstanding: pd.DataFrame      # "Debits not realized" of the previous working day's Outstanding (rows with a Transaction Nb)
    outstanding_vd: date
    holidays: object               # readers.Holidays
    funds: dict                    # Fund Matrix: {fund code: {"name", "sub_cycle"}}
    finder: FundFinder
    known_isins: set = field(default_factory=set)   # every ISIN of the Fund Matrix and today's P&R (to tell when Text shows another ISIN)
    os_by_tn: dict = field(default_factory=dict)
    ext: object = None             # optional extension (recon.ext.platform_c.PlatformCChecks); None = original rules

    def __post_init__(self):
        for _, e in self.outstanding.iterrows():
            self.os_by_tn.setdefault((e["Currency"], e["Transaction Nb"]), []).append(e)

    def os_entries(self, currency, ref, trans_numbers) -> list:
        """This credit's entry in the previous day's Outstanding: by bank reference first, then by P&R Trans Number
        (common on the USD tab)."""
        hit = self.os_by_tn.get((currency, clean_spaces(ref).upper()), [])
        if hit:
            return hit
        out = []
        for tn in trans_numbers:
            out += self.os_by_tn.get((currency, _num_text(tn)), [])
        return out


# ==================================================================
# Step 3: find candidate credits
# ==================================================================
def find_candidates(ctx: SubContext, currency, total, funds, trans_numbers):
    """
    Returns (candidates, arrived too early, no longer in Outstanding).
    Candidates = same currency, exactly the same amount, value date from 4 working days before SD up to SD;
           money that came before SD must also be in the previous day's Outstanding (else it was used before).
    """
    pool = ctx.credits[(ctx.credits["Currency"] == currency) & (ctx.credits["Amount"] == total)]
    hol = ctx.holidays.for_funds(funds)         # a group with several funds: a holiday of any of them is not a working day
    ok, too_early, used_before = [], [], []
    for _, c in pool.iterrows():
        days = business_days_between(c["As of Date"], ctx.sd, hol)
        if days > LOOKBACK_DAYS:
            too_early.append((c, days))
        elif c["As of Date"] < ctx.sd and not ctx.os_entries(currency, c["Bank Reference"], trans_numbers):
            used_before.append(c)
        else:
            ok.append(c)
    return ok, too_early, used_before


# ==================================================================
# Step 4: check the Text
# ==================================================================
@dataclass
class TextCheck:
    credit: object
    fails: list = field(default_factory=list)     # hard mismatch → Name Mismatch
    reviews: list = field(default_factory=list)   # needs a final review → Matched - Pending Review
    notes: list = field(default_factory=list)     # tolerated cases → still Reconciled, noted in Reason
    checked: list = field(default_factory=list)   # items that passed (written in Reason)
    text_td: object = None


def _all_holidays_between(start: date, end: date, holidays: set) -> bool:
    """Whether every working day (Monday to Friday) from start to end (end excluded) is a holiday."""
    d = start
    while d < end:
        if d.weekday() < 5 and d not in holidays:
            return False
        d = date.fromordinal(d.toordinal() + 1)
    return True


def check_text(ctx: SubContext, rule, g: pd.DataFrame, credit) -> TextCheck:
    text = str(credit["Text"] or "")
    compact = normalize(text)
    trunc = is_truncated(text)
    res = TextCheck(credit)

    # Payer keyword (checks ORG by default; "OGB: …" in the mapping checks OGB = the paying bank)
    if rule["payer"]:
        by_ogb = rule.get("payer_field") == "OGB"
        payer = (credit.get("OGB") if hasattr(credit, "get") else None) if by_ogb else credit["Payer"]
        if by_ogb and payer is None:
            payer = ogb_of(text)
        label = "payer (OGB)" if by_ogb else "payer"
        if normalize(rule["payer"]) in normalize(payer):
            res.checked.append(label)
        else:
            res.fails.append(f'{label} "{payer}" does not contain "{rule["payer"]}"')

    # Items marked "Y" in the mapping: Text must hold the P&R value.
    # Text cut off and the item NOT visible → skipped (tolerated); visible but different (e.g. another ISIN) → mismatch.
    other_isins = sorted(i for i in ctx.known_isins if i in compact and i not in {normalize(x) for x in g["ISIN"]})
    items = [("isin", "ISIN", lambda t: normalize(t["ISIN"]), bool(other_isins)),
             ("account", "Account #", lambda t: _num_text(t["Account #"]), False),
             ("fund_code", "Fund Code", lambda t: normalize(t["Fund"]), False)]
    for flag, label, value, visible_but_different in items:
        if not rule[flag]:
            continue
        missing = sorted({value(t) for _, t in g.iterrows() if not value(t) or value(t) not in compact})
        if not missing:
            res.checked.append(label)
        elif trunc and not visible_but_different:
            res.notes.append(f"Text truncated – {label} not checked")
        else:
            seen = f" (Text shows {', '.join(other_isins)})" if label == "ISIN" and other_isins else ""
            res.fails.append(f"{label} {', '.join(m or '(blank in P&R)' for m in missing)} not found in Text{seen}")
    if rule["qty"]:
        missing = [t["Units"] for _, t in g.iterrows() if not units_in_text(t["Units"], compact)]
        if not missing:
            res.checked.append("QTY")
        elif trunc and "QTY" not in compact:
            res.notes.append("Text truncated – QTY not checked")
        else:
            res.fails.append(f"QTY {', '.join(str(m) for m in missing)} not found in Text")

    # Fund name (general rule, any dealer): when the OBI names funds, every fund of the group must be among them
    # Only the OBI part is read: a "SINGAPORE" in the bank address could otherwise read as a Singapore equity fund
    obi = obi_part(text)
    mentioned = ctx.finder.mentioned(obi)
    trade_funds = sorted(set(g["Fund"]))
    if mentioned:
        missing = [f for f in trade_funds if f not in mentioned]
        if missing:
            res.fails.append(f"Text names fund {', '.join(sorted(mentioned))} but P&R fund is {', '.join(missing)}")
        else:
            res.checked.append("fund name")
            how = {mentioned[f] for f in trade_funds}
            if "fuzzy" in how or "abbrev" in how:
                res.notes.append("fund name matched via " + " / ".join(
                    x for x, k in (("abbreviation", "abbrev"), ("spelling difference", "fuzzy")) if k in how))
    elif rule["fund_name"]:
        if is_combined_payment(normalize(obi)):
            res.notes.append("combined payment – OBI lists no fund names")
        elif trunc:
            res.notes.append("Text truncated – fund name not checked")
        else:
            res.fails.append("no fund name found in Text (Check Fund Name = Y)")

    # TD (general rule, any dealer): a TD readable in Text must equal the P&R TD
    ttd = parse_text_td(text)
    res.text_td = ttd
    if ttd:
        tds = set(g["Trade Date"])
        if ttd in tds:
            res.checked.append("TD")
        else:
            holiday_ok = all(ttd < t["Trade Date"] and _all_holidays_between(
                ttd, t["Trade Date"], ctx.holidays.for_funds([t["Fund"]])) for _, t in g.iterrows())
            td_list = ", ".join(_date_text(d) for d in sorted(tds))
            if holiday_ok:
                res.reviews.append(f"Text TD {_date_text(ttd)} ≠ P&R TD {td_list}, but the days in between "
                                   f"are fund holidays")
            else:
                res.fails.append(f"Text TD {_date_text(ttd)} ≠ P&R TD {td_list}")
    elif trunc and rule["td_format"]:
        res.notes.append("Text truncated – TD not checked")
    return res


# ==================================================================
# Arrival habit (Expected Arrival)
# ==================================================================
def habit_dates(ctx: SubContext, rule, g: pd.DataFrame, text_td) -> set:
    """
    The day this group "usually" arrives (worked out per trade; matching any of them counts):
      SD                     = P&R SD
      TD+N                   = N working days after the Text TD (else the P&R TD), skipping weekends and SG public
                               holidays
      Dealer SD (weekends + SG public holidays) = TD + settlement cycle, skipping weekends and SG public holidays,
                               not fund holidays
      (which holidays are skipped is set by the two HABIT_… switches at the top of this file)
    Later than SD → SD is used (money after SD does not count anyway).
    """
    arrival = rule["arrival"]
    days = set()
    for _, t in g.iterrows():
        sd = t["Settlement Date"]
        base = text_td or t["Trade Date"]
        if arrival == "SD":
            d = sd
        elif arrival.startswith("TD+"):
            hol = ctx.holidays.for_funds([t["Fund"]]) if HABIT_TD_SKIPS_FUND_HOLIDAYS else ctx.holidays.public
            d = add_business_days(base, int(arrival[3:]), hol)
        elif arrival.startswith("Dealer SD"):
            cycle = ctx.funds.get(t["Fund"], {}).get("sub_cycle", "")
            m = re.match(r"T\+(\d+)", cycle)
            if not m:
                continue
            if HABIT_DEALER_SD_SKIPS_PUBLIC_HOLIDAYS:
                d = add_business_days(t["Trade Date"], int(m.group(1)), ctx.holidays.public)
            else:
                d = add_business_days(t["Trade Date"], int(m.group(1)), ())   # Monday to Friday only
                while not is_business_day(d, ctx.holidays.public):            # a public holiday → the next bank working day
                    d = date.fromordinal(d.toordinal() + 1)
        else:
            continue
        days.add(min(d, sd))
    return days


# ==================================================================
# Step 5: early payment, checked against the previous day's Outstanding
# ==================================================================
def outstanding_check(ctx: SubContext, g: pd.DataFrame, credit, total) -> tuple:
    """
    Returns (result text, list of failed items). Five items: amount, TD, SD, fund code, bank reference / Trans Number.
    """
    currency = g["Currency"].iloc[0]
    entries = ctx.os_entries(currency, credit["Bank Reference"], list(g["Trans Number"]))
    if not entries:
        return "not found in previous day's Outstanding", ["not found in previous day's Outstanding Report"]
    today = [e for e in entries if e["SD"] == ctx.sd]
    use = today or entries
    by = "bank ref" if clean_spaces(use[0]["Transaction Nb"]).upper() == clean_spaces(credit["Bank Reference"]).upper() \
        else "Trans Number"
    problems = []
    os_amount = round(sum(e["Amount"] or 0 for e in use), 2)
    if os_amount != total:
        problems.append(f"Outstanding amount {os_amount:,.2f} ≠ {total:,.2f}")
    tds = set(g["Trade Date"])
    bad_td = [e["TD"] for e in use if e["TD"] not in tds]
    if bad_td:
        problems.append(f"Outstanding TD {', '.join(_date_text(d) or '(blank)' for d in bad_td)} ≠ P&R TD "
                        f"{', '.join(_date_text(d) for d in sorted(tds))}")
    bad_sd = [e["SD"] for e in use if e["SD"] != ctx.sd]
    if bad_sd:
        problems.append(f"Outstanding SD {', '.join(_date_text(d) or '(blank)' for d in bad_sd)} ≠ SD {_date_text(ctx.sd)}")
    fund_text = " ".join(clean_spaces(e["Fund"]).upper() for e in use)
    if "MULTIPLE" in fund_text:
        problems.append('Outstanding Fund says "Multiple"')
    else:
        missing = [f for f in sorted(set(g["Fund"])) if normalize(f) not in normalize(fund_text)]
        if missing:
            problems.append(f"Outstanding Fund \"{fund_text}\" does not include {', '.join(missing)}")
    summary = (f"VD {ctx.outstanding_vd:%d %b}: " +
               ("amount, TD, SD, fund, " + by + " all match" if not problems else "; ".join(problems)))
    return summary, problems


# ==================================================================
# One group of trades vs Bank Statement
# ==================================================================
def _empty_result(rule) -> dict:
    return {"Remarks (Net amount)": None, "Suggested Bank Ref": None, "Bank Statement Amount": None,
            "Bank Statement As of Date": None, "Outstanding Check": None, "Payer (ORG)": None,
            "Mapping Rule": rule_text(rule)}


def _not_found_reason(total, currency, too_early, used_before, sd) -> str:
    text = f"No Bank Statement credit of {total:,.2f} {currency} between SD-{LOOKBACK_DAYS} working days and SD {sd:%d %b %Y}"
    extra = []
    for c, days in too_early:
        extra.append(f"same amount {c['Bank Reference']} arrived {c['As of Date']:%d %b} "
                     f"({days} working days before SD, more than {LOOKBACK_DAYS})")
    for c in used_before:
        extra.append(f"same amount {c['Bank Reference']} arrived {c['As of Date']:%d %b} but is no longer in "
                     f"the previous day's Outstanding (already used)")
    return S.label(S.AMOUNT_NOT_FOUND, text + ("; " + "; ".join(extra) if extra else ""))


def match_group(ctx: SubContext, rule, g: pd.DataFrame) -> dict:
    total = round(float(g["Net Amount"].sum()), 2)
    currency = g["Currency"].iloc[0]
    funds = sorted(set(g["Fund"]))
    result = _empty_result(rule)

    cands, too_early, used_before = find_candidates(ctx, currency, total, funds, list(g["Trans Number"]))
    if not cands:
        suggested = [c["Bank Reference"] for c, _ in too_early] + [c["Bank Reference"] for c in used_before]
        result.update(Status=S.UNMATCHED, Reason=_not_found_reason(total, currency, too_early, used_before, ctx.sd),
                      **{"Suggested Bank Ref": " / ".join(suggested) or None})
        return result

    checks = [check_text(ctx, rule, g, c) for c in cands]
    good = [k for k in checks if not k.fails]

    # None passed the checks → Name Mismatch; the one with the fewest failures and the closest payer goes first
    # in Suggested Bank Ref (as for redemptions)
    if not good:
        best = sorted(checks, key=lambda k: (len(k.fails), -similarity(k.credit["Payer"], rule["payer"])))[0]
        c = best.credit
        several = f" ({len(checks)} credits of this amount; the first suggested ref is the closest)" if len(checks) > 1 else ""
        reason = "Amount matched, but " + "; ".join(best.fails) + several
        if best.reviews:
            reason += " | also: " + "; ".join(best.reviews)
        result.update(Status=S.NAME_MISMATCH, Reason=reason,
                      **{"Remarks (Net amount)": c["Bank Reference"],
                         "Suggested Bank Ref": " / ".join(dict.fromkeys([c["Bank Reference"]] +
                                                                        [k.credit["Bank Reference"] for k in checks])),
                         "Bank Statement Amount": c["Amount"], "Bank Statement As of Date": c["As of Date"],
                         "Payer (ORG)": c["Payer"]})
        return result

    reviews, notes = [], []
    if len(good) == 1:
        chosen = good[0]
    else:
        # Several same-amount credits passed → pick by arrival habit; the pick also needs a final review
        fits = [k for k in good if k.credit["As of Date"] in habit_dates(ctx, rule, g, k.text_td)]
        refs = " / ".join(k.credit["Bank Reference"] for k in good)
        if len(fits) != 1:
            result.update(Status=S.UNMATCHED,
                          Reason=S.label(S.MULTIPLE_MATCHES, f"{len(good)} Bank Statement credits of {total:,.2f} pass all "
                                                             f"checks and the usual arrival day ({rule['arrival']}) "
                                                             f"cannot tell them apart: {refs}"),
                          **{"Suggested Bank Ref": refs, "Bank Statement Amount": total})
            return result
        chosen = fits[0]
        reviews.append(f"{len(good)} credits of this amount pass all checks ({refs}); "
                       f"chose {chosen.credit['Bank Reference']} by usual arrival day {rule['arrival']}")

    c = chosen.credit
    reviews += chosen.reviews
    notes += chosen.notes

    # Value date unlike the habit → final review
    habits = habit_dates(ctx, rule, g, chosen.text_td)
    if habits and c["As of Date"] not in habits and not any("usual arrival day" in r for r in reviews):
        reviews.append(f"arrived {c['As of Date']:%d %b}, usual day ({rule['arrival']}) is "
                       + " / ".join(f"{d:%d %b}" for d in sorted(habits)))

    # Early payment → check the previous day's Outstanding
    os_text = None
    if c["As of Date"] < ctx.sd:
        custom = ctx.ext.early_payment_check(ctx, rule, g, c, total) if ctx.ext is not None else None
        os_text, problems = custom if custom is not None else outstanding_check(ctx, g, c, total)
        if problems:
            reviews.append("advance payment – " + "; ".join(problems))
        else:
            notes.append(f"advance payment received {c['As of Date']:%d %b}; previous day's Outstanding "
                         f"(VD {ctx.outstanding_vd:%d %b}) matches")

    base = "Amount matched" + (f"; checked {', '.join(dict.fromkeys(chosen.checked))}" if chosen.checked else "")
    if reviews:
        status, reason = S.PENDING_REVIEW, "Please confirm: " + "; ".join(reviews) + " | " + base
    else:
        status, reason = S.RECONCILED, base
    if notes:
        reason += " (" + "; ".join(notes) + ")"
    result.update(Status=status, Reason=reason,
                  **{"Remarks (Net amount)": c["Bank Reference"], "Bank Statement Amount": c["Amount"],
                     "Bank Statement As of Date": c["As of Date"], "Outstanding Check": os_text,
                     "Payer (ORG)": c["Payer"]})
    return result


def match_unmapped(ctx: SubContext, key, g: pd.DataFrame) -> dict:
    """Dealer not in the mapping: no Text checks; credits with the right amount only as a pointer (as for redemptions)."""
    total = round(float(g["Net Amount"].sum()), 2)
    currency = g["Currency"].iloc[0]
    cands, _, _ = find_candidates(ctx, currency, total, sorted(set(g["Fund"])), list(g["Trans Number"]))
    result = _empty_result(None)
    if cands:
        names = [clean_spaces(g["Account Name"].iloc[0]), clean_spaces(g["Dealer Name"].iloc[0])]
        best = max(cands, key=lambda c: max(similarity(c["Payer"], n) for n in names))
        reason = (f"Amount matched ({len(cands)} credit(s), e.g. payer \"{best['Payer']}\"); '{key}' is not in "
                  f"Sub_Payment_Rules – please add it")
        result.update({"Suggested Bank Ref": " / ".join(c["Bank Reference"] for c in cands),
                       "Bank Statement Amount": best["Amount"], "Bank Statement As of Date": best["As of Date"],
                       "Payer (ORG)": best["Payer"]})
    else:
        reason = f"'{key}' is not in Sub_Payment_Rules; no Bank Statement credit of {total:,.2f} {currency} found either"
    result.update(Status=S.UNMATCHED, Reason=S.label(S.MAPPING_MISSING, reason))
    return result


# ==================================================================
# Group By = TD + Cycle: a fund holiday splits one TD over two SDs and the dealer pays all of it on the first day
# (both days get the ref and Matched - Pending Review)
#   e.g. TD 24 Jul: funds A and B settle 30 Jul, fund C (its market closed) settles 3 Aug;
#        the dealer pays 80,000.00 on 30 Jul ("PAYMENT FOR TD24.7.2026")
#        first day 30 Jul: the P&R has only A + B = 78,000.00 → paid_with_later_sd() finds the 80,000.00
#        later SD 3 Aug: the previous day's Outstanding recorded fund C 2,000.00 (ref, TD, SD) → paid_with_earlier_sd()
# ==================================================================
PAYS_WHOLE_TD = "TD + Cycle"


def _payer_ok(rule, credit) -> bool:
    if not rule["payer"]:
        return True
    payer = ogb_of(credit["Text"]) if rule.get("payer_field") == "OGB" else credit["Payer"]
    return normalize(rule["payer"]) in normalize(payer)


def paid_with_earlier_sd(ctx: SubContext, trades: pd.DataFrame, idxs: list, rule_of: dict) -> list:
    """
    Later SD: today's trades were already paid on an earlier SD, together with other trades of the same TD.
    Evidence = an entry in the previous day's Outstanding: SD = today, TD = the trade TD, Fund holds the trade's
    fund, amount = this trade (or the total of several trades of that TD and fund), and its ref is a credit that
    came before SD for MORE than the entry (one credit paid trades of several SDs),
    with a matching payer.
    Returns [(trade indexes, result dict), ...]; matched trades leave the normal grouping, the rest are grouped as usual.
    """
    out, used = [], set()
    if ctx.outstanding is None or ctx.outstanding.empty:
        return out
    cands = [i for i in idxs if rule_of.get(i) and rule_of[i]["group_by"] == PAYS_WHOLE_TD]
    if not cands:
        return out
    credits = ctx.credits.set_index("Bank Reference", drop=False)
    for _, e in ctx.outstanding.iterrows():
        ref = clean_spaces(e["Transaction Nb"]).upper()
        if e["SD"] != ctx.sd or ref not in credits.index or e["Amount"] is None or pd.isna(e["Amount"]):
            continue
        c = credits.loc[ref]
        if isinstance(c, pd.DataFrame):
            c = c.iloc[0]
        amount = round(float(e["Amount"]), 2)
        if not (c["As of Date"] < ctx.sd and c["Currency"] == e["Currency"] and round(c["Amount"], 2) > amount):
            continue
        fund_text = normalize(e["Fund"])
        mine = [i for i in cands if i not in used and trades.at[i, "Currency"] == e["Currency"]
                and trades.at[i, "Trade Date"] == e["TD"] and normalize(trades.at[i, "Fund"]) in fund_text
                and _payer_ok(rule_of[i], c)]
        if not mine:
            continue
        if round(float(trades.loc[mine, "Net Amount"].sum()), 2) != amount:
            mine = [i for i in mine if round(float(trades.at[i, "Net Amount"]), 2) == amount][:1]
        # The TD on that credit's Text must fit too (= the trade TD, or earlier with only fund holidays in between),
        # so a wrong fund / TD in the Outstanding is not followed (e.g. recorded as TD 11 Aug, the money says TD 7 Aug)
        ttd = parse_text_td(c["Text"])
        if ttd and any(not (ttd == trades.at[i, "Trade Date"] or (ttd < trades.at[i, "Trade Date"] and _all_holidays_between(
                ttd, trades.at[i, "Trade Date"], ctx.holidays.for_funds([trades.at[i, "Fund"]])))) for i in mine):
            continue
        if not mine:
            continue
        used.update(mine)
        rule = rule_of[mine[0]]
        os_text = (f"VD {ctx.outstanding_vd:%d %b}: {clean_spaces(e['Description']) or 'entry'} – amount {amount:,.2f}, "
                   f"TD, SD, fund, bank ref all match")
        reason = (f"Please confirm: {rule['key']} paid TD {_date_text(e['TD'])} in one payment on "
                  f"{c['As of Date']:%d %b} together with trades of an earlier SD – bank ref {ref} "
                  f"({c['Amount']:,.2f}) covers more than these trades; the previous day's Outstanding "
                  f"(VD {ctx.outstanding_vd:%d %b}) lists this part ({amount:,.2f}) with the same TD, SD, fund and bank ref")
        if ctx.ext is not None:
            os_text, reason = ctx.ext.late_sd_check(ctx, rule, trades.loc[mine], c, os_text, reason)
        out.append((mine, {"Status": S.PENDING_REVIEW, "Reason": reason, "Remarks (Net amount)": ref,
                           "Suggested Bank Ref": None, "Bank Statement Amount": c["Amount"],
                           "Bank Statement As of Date": c["As of Date"], "Outstanding Check": os_text,
                           "Payer (ORG)": c["Payer"], "Mapping Rule": rule_text(rule)}))
    return out


def paid_with_later_sd(ctx: SubContext, rule, g: pd.DataFrame, taken: set):
    """
    First day: this group's total (one TD) is not found → look for one LARGER credit of the dealer for the same TD
    (Text TD = the group's TD, payer and other checks pass, arrival window as for normal candidates).
    Exactly one → result dict (ref, Pending Review, the difference in Reason); none or several → None.
    """
    total = round(float(g["Net Amount"].sum()), 2)
    currency = g["Currency"].iloc[0]
    tds = set(g["Trade Date"])
    hol = ctx.holidays.for_funds(sorted(set(g["Fund"])))
    pool = ctx.credits[(ctx.credits["Currency"] == currency) & (ctx.credits["Amount"] > total)]
    found = []
    for _, c in pool.iterrows():
        if c["Bank Reference"] in taken or parse_text_td(c["Text"]) not in tds:
            continue
        if business_days_between(c["As of Date"], ctx.sd, hol) > LOOKBACK_DAYS:
            continue
        if c["As of Date"] < ctx.sd and not ctx.os_entries(currency, c["Bank Reference"], list(g["Trans Number"])):
            continue
        k = check_text(ctx, rule, g, c)
        if not k.fails:
            found.append(k)
    if len(found) != 1:
        return None
    k = found[0]
    c = k.credit
    diff = round(c["Amount"] - total, 2)
    td_list = ", ".join(_date_text(d) for d in sorted(tds))
    reason = (f"Please confirm: {rule['key']} pays all trades of TD {td_list} in one payment – bank ref "
              f"{c['Bank Reference']} ({c['Amount']:,.2f}) is {diff:,.2f} more than these trades ({total:,.2f}); "
              f"the difference is probably for trades of the same TD with a later SD (fund holiday) – "
              f"record it in the Outstanding Report as usual")
    if k.reviews:
        reason += "; " + "; ".join(k.reviews)
    reason += " | Payment found by TD" + (f"; checked {', '.join(dict.fromkeys(k.checked))}" if k.checked else "")
    if k.notes:
        reason += " (" + "; ".join(k.notes) + ")"
    if ctx.ext is not None:              # the difference must be explained by the transaction extract
        ok, note = ctx.ext.later_sd_check(ctx, rule, g, c, diff)
        if not ok:
            return {"Status": S.UNMATCHED, "Reason": S.label(S.AMOUNT_NOT_FOUND, note),
                    "Remarks (Net amount)": None, "Suggested Bank Ref": c["Bank Reference"],
                    "Bank Statement Amount": c["Amount"], "Bank Statement As of Date": c["As of Date"], "Payer (ORG)": c["Payer"]}
        reason += " | " + note
    return {"Status": S.PENDING_REVIEW, "Reason": reason, "Remarks (Net amount)": c["Bank Reference"],
            "Suggested Bank Ref": None, "Bank Statement Amount": c["Amount"], "Bank Statement As of Date": c["As of Date"],
            "Payer (ORG)": c["Payer"]}


# ==================================================================
# Identical trades meet identical credits → one credit per trade (ref + Pending Review)
#   e.g. a dealer with two identical trades of 991.20 and two identical credits of 991.20
# ==================================================================
def pair_identical_trades(ctx: SubContext, trades: pd.DataFrame, group_rows: list, rule_of: dict) -> None:
    """
    Several groups are Multiple Matches with the same rule row (dealer) and currency, identical trades in each
    group (fund, amount, units, TD),
    the same candidate credits, and as many credits as groups → one credit per group in order (any order gives
    the same result), Pending Review.
    Amounts of different dealers that happen to clash are not affected (still Multiple Matches).
    """
    def units(v):
        try:
            return round(float(v), 4)
        except (TypeError, ValueError):
            return clean_spaces(v)

    buckets = {}
    for gr in group_rows:
        if gr["Status"] != S.UNMATCHED or S.label_of(gr["Reason"]) != S.MULTIPLE_MATCHES:
            continue
        rule = rule_of.get(gr["_index"][0])
        if rule is None or not gr.get("Suggested Bank Ref"):
            continue
        g = trades.loc[gr["_index"]]
        sig = tuple(sorted((t["Fund"], round(float(t["Net Amount"]), 2), units(t.get("Units")), t["Trade Date"])
                           for _, t in g.iterrows()))
        refs = tuple(sorted(r.strip() for r in str(gr["Suggested Bank Ref"]).split("/") if r.strip()))
        buckets.setdefault((rule["row"], g["Currency"].iloc[0], sig, refs), []).append(gr)

    credits = ctx.credits.set_index("Bank Reference", drop=False)
    for (_, _, _, refs), grs in buckets.items():
        if len(grs) < 2 or len(grs) != len(refs) or any(r not in credits.index for r in refs):
            continue
        grs = sorted(grs, key=lambda gr: min(str(x) for x in trades.loc[gr["_index"], "Trans Number"]))
        for gr, ref in zip(grs, refs):
            c = credits.loc[ref]
            if isinstance(c, pd.DataFrame):
                c = c.iloc[0]
            g = trades.loc[gr["_index"]]
            reason = (f"Please confirm: {len(grs)} identical trades of this dealer (same fund, amount, units, TD) and "
                      f"{len(refs)} identical Bank Statement credits that pass all checks ({' / '.join(refs)}) – "
                      f"assigned one credit to each trade (which goes where makes no difference)")
            os_text = None
            if c["As of Date"] < ctx.sd:
                os_text, problems = outstanding_check(ctx, g, c, round(float(g["Net Amount"].sum()), 2))
                if problems:
                    reason += "; advance payment – " + "; ".join(problems)
            gr.update({"Status": S.PENDING_REVIEW, "Reason": reason, "Remarks (Net amount)": ref,
                       "Suggested Bank Ref": " / ".join(refs), "Bank Statement Amount": c["Amount"],
                       "Bank Statement As of Date": c["As of Date"], "Outstanding Check": os_text, "Payer (ORG)": c["Payer"]})


# ==================================================================
# Step 1: Exchange / Transfer
# ==================================================================
def pair_exchanges(trades: pd.DataFrame, is_exchange: pd.Series, red_trades: pd.DataFrame) -> None:
    """
    For each exchange / transfer subscription, find one on the Redemption tab:
    Trans Type Desc also exchange / transfer, the same Net Amount (absolute), the same Dealer Account Number
    (Account Name when there is no dealer account). Each is used once. Same as for redemptions.
    """
    if red_trades is None or red_trades.empty:
        cands = pd.DataFrame(columns=["Trans Number", "Net Amount", "Dealer Account Number", "Account Name"])
    else:
        cands = red_trades[red_trades["Trans Type Desc"].str.contains(EXCHANGE_PATTERN, case=False, na=False)]
    used = set()
    for idx in trades.index[is_exchange]:
        t = trades.loc[idx]
        amount = round(abs(t["Net Amount"]), 2)
        col = "Dealer Account Number" if t["Dealer Account Number"] else "Account Name"
        who = t[col]
        hit = cands[(cands[col] == who) & (cands["Net Amount"].abs().round(2) == amount) & (~cands.index.isin(used))]
        if not hit.empty:
            used.add(hit.index[0])
            trades.loc[idx, "Status"] = S.RECONCILED
            trades.loc[idx, "Reason"] = (f"{S.EXCH_REASON} – paired with Redemption Trans "
                                         f"{hit.iloc[0]['Trans Number']} ({who}, Net {amount:,.2f})")
            trades.loc[idx, "Remarks (Net amount)"] = clean_spaces(t["Trans Type Desc"])
        else:
            trades.loc[idx, "Status"] = S.UNMATCHED
            trades.loc[idx, "Reason"] = S.label(S.EXCH_PAIR_NOT_FOUND,
                                                f"No exchange/transfer redemption with Net {amount:,.2f} for {who}")
        trades.loc[idx, "Group ID"] = "—"


# ==================================================================
# Grouping
# ==================================================================
def group_key(rule, t, funds) -> tuple:
    """Which trades join this one in a group, by Group By (one group = one bank credit)."""
    by = rule["group_by"]
    base = (rule["row"], t["Currency"])
    if by in ("Single", "Single, then TD"):
        return base + ("trade", t["Trans Number"])
    if by in ("SD", "SD (all matching accounts)"):
        return base + (t["Settlement Date"],)
    if by == "SD + TD":
        return base + (t["Settlement Date"], t["Trade Date"])
    if by == "Fund + TD":
        return base + (t["Fund"], t["Trade Date"])
    if by == "TD + Cycle":
        return base + (t["Trade Date"], funds.get(t["Fund"], {}).get("sub_cycle", ""))
    return base + ("trade", t["Trans Number"])


# ==================================================================
# Main function
# ==================================================================
@dataclass
class SubResult:
    trades: pd.DataFrame           # one row per trade, with the result columns
    groups: pd.DataFrame           # one row per group (= per bank credit)
    credits: pd.DataFrame          # Detail Credits with As of Date = SD (for the Bank Credits sheet)
    outstanding_vd: date = None


def prepare_credits(bank_statement: pd.DataFrame, sd: date) -> pd.DataFrame:
    """Bank Statement Detail Credits, As of Date ≤ SD, with Payer and the collection-account flag. One row per credit."""
    c = bank_statement[(bank_statement["Data Type"] == "Detail Credits") & (bank_statement["As of Date"].notna())].copy()
    c = c[c["As of Date"] <= sd]
    # Now and then Bank Statement shows one credit twice, one with an empty Bank Reference → take it from "/REF-…" in
    # Text, then drop the duplicate
    c["Bank Reference"] = [ref if clean_spaces(ref) else _ref_in_text(t) for ref, t in zip(c["Bank Reference"], c["Text"])]
    c = c.drop_duplicates(subset=["Bank Reference", "As of Date", "Amount", "Currency"])
    c["Payer"] = [payer_of(t, o) for t, o in zip(c["Text"], c["ORG"])]
    c["OGB"] = c["Text"].map(ogb_of)
    c["Collection"] = c["Text"].map(is_collection)
    return c


def reconcile_subscription(sub_trades: pd.DataFrame, red_trades: pd.DataFrame, bank_statement: pd.DataFrame,
                           rules: list, abbrev: list, funds: dict, holidays, outstanding: pd.DataFrame,
                           outstanding_vd: date, sd: date, ext=None) -> SubResult:
    trades = sub_trades.copy()
    for col in SUB_RESULT_COLUMNS:
        trades[col] = None
    trades["Fund"] = trades["Fund"].map(lambda f: clean_spaces(f).upper())
    trades["Currency"] = trades["Currency"].map(lambda c: clean_spaces(c).upper())

    all_credits = prepare_credits(bank_statement, sd)
    known_isins = {normalize(i) for f in funds.values() for i in f.get("isins", [])} | \
                  {normalize(i) for i in trades["ISIN"] if normalize(i)}
    ctx = SubContext(sd=sd, credits=all_credits[~all_credits["Collection"]], outstanding=outstanding,
                     outstanding_vd=outstanding_vd, holidays=holidays, funds=funds,
                     finder=FundFinder({k: v["name"] for k, v in funds.items()}, abbrev),
                     known_isins={i for i in known_isins if len(i) == 12}, ext=ext)
    book = RuleBook(rules)

    # ---- Step 1: set aside what the program does not match ----
    is_exchange = trades["Trans Type Desc"].str.contains(EXCHANGE_PATTERN, case=False, na=False)
    pair_exchanges(trades, is_exchange, red_trades)

    todo = ~is_exchange
    no_fund = todo & ~trades["Fund"].isin(list(funds))
    trades.loc[no_fund, "Status"] = S.UNMATCHED
    trades.loc[no_fund, "Reason"] = trades.loc[no_fund, "Fund"].map(
        lambda f: S.label(S.FUND_NOT_IN_MATRIX, f"Fund '{f}' not found in Fund Matrix"))
    trades.loc[no_fund, "Group ID"] = "—"
    todo &= ~no_fund

    rule_of = {}
    manual_status = {"Manual - Breakdown Dealer": S.MANUAL_BREAKDOWN, "Manual - CPF/SRS": S.MANUAL_CPF,
                     "Manual": S.MANUAL}
    for idx in trades.index[todo]:
        t = trades.loc[idx]
        rule = book.find(t)
        rule_of[idx] = rule
        agent = clean_spaces(t["Registration Agent Code"])
        if agent:
            trades.loc[idx, ["Status", "Reason", "Group ID", "Mapping Rule"]] = [
                S.MANUAL_CPF, f"CPF/SRS (Registration Agent Code {agent}) – reconcile manually", "—", rule_text(rule)]
        elif rule is not None and rule["handling"] != "Auto":
            trades.loc[idx, ["Status", "Reason", "Group ID", "Mapping Rule"]] = [
                manual_status[rule["handling"]], f"{rule['handling']} ({rule['key']}) – reconcile manually", "—",
                rule_text(rule)]
    todo &= trades["Status"].isna()
    group_rows = []

    def add_group(idxs, rule, res):
        g = trades.loc[idxs]
        group_rows.append({
            "Group ID": f"S{len(group_rows) + 1:03d}", "Rule": rule_text(rule) if rule else "",
            "Group By": rule["group_by"] if rule else "", "Currency": g["Currency"].iloc[0],
            "No. of Trades": len(g), "Funds": ", ".join(sorted(set(g["Fund"]))),
            "Trade Dates": ", ".join(f"{d:%d %b}" for d in sorted(set(g["Trade Date"]))),
            "Group Net Total": round(float(g["Net Amount"].sum()), 2),
            "Expected Arrival": rule["arrival"] if rule else "", "_index": list(idxs), **res})

    # ---- Later SD of a TD + Cycle dealer: paid on an earlier SD, recorded in the previous day's Outstanding ----
    for idxs, res in paid_with_earlier_sd(ctx, trades, list(trades.index[todo]), rule_of):
        add_group(idxs, rule_of[idxs[0]], res)
        todo &= ~trades.index.isin(idxs)

    # ---- Step 2: grouping ----
    keys = {}
    for idx in trades.index[todo]:
        t, rule = trades.loc[idx], rule_of[idx]
        if rule is None:
            key = clean_spaces(t["Dealer Account Number"]) or clean_spaces(t["Account Name"])
            keys[idx] = ("unmapped", key, t["Currency"], t["Settlement Date"])
        else:
            keys[idx] = group_key(rule, t, funds)

    # ---- Steps 3–5: match group by group ----
    def run(key, idxs):
        g = trades.loc[idxs]
        first = rule_of[idxs[0]]
        if key[0] == "unmapped":
            res = match_unmapped(ctx, key[1], g)
        else:
            res = match_group(ctx, first, g)
        add_group(idxs, first, res)
        if not first:
            group_rows[-1]["Rule"] = f"(not in mapping) {key[1]}"

    order = {}
    for idx, key in keys.items():
        order.setdefault(key, []).append(idx)
    for key, idxs in order.items():
        run(key, idxs)

    # "Single, then TD": trades not found one by one are tried again, added up by TD
    retry = {}
    for gr in group_rows:
        idx0 = gr["_index"][0]
        rule = rule_of.get(idx0)
        if rule and rule["group_by"] == "Single, then TD" and S.label_of(gr["Reason"]) == S.AMOUNT_NOT_FOUND:
            t = trades.loc[idx0]
            retry.setdefault((rule["row"], t["Currency"], "TD", t["Trade Date"]), []).append(gr)
    for key, grs in retry.items():
        if len(grs) < 2:
            continue
        idxs = [i for gr in grs for i in gr["_index"]]
        before = len(group_rows)
        run(key, idxs)
        new = group_rows[before]
        if S.label_of(new["Reason"]) == S.AMOUNT_NOT_FOUND:
            group_rows.pop()                              # not found added up either → keep the one-by-one results
        else:
            new["Reason"] += " (no single payment found; matched as one payment per TD)"
            for gr in grs:
                group_rows.remove(gr)

    # First day of a TD + Cycle dealer: the TD total not found → a larger credit for the same TD (it also paid a
    # later SD)
    taken_refs = {gr["Remarks (Net amount)"] for gr in group_rows
                  if gr["Status"] in (S.RECONCILED, S.PENDING_REVIEW) and gr["Remarks (Net amount)"]}
    for gr in group_rows:
        rule = rule_of.get(gr["_index"][0])
        if (rule and rule["group_by"] == PAYS_WHOLE_TD and gr["Status"] == S.UNMATCHED
                and S.label_of(gr["Reason"]) == S.AMOUNT_NOT_FOUND):
            res = paid_with_later_sd(ctx, rule, trades.loc[gr["_index"]], taken_refs)
            if res:
                gr.update(res)
                taken_refs.add(res["Remarks (Net amount)"])

    # Identical trades meet identical credits → one credit per trade
    pair_identical_trades(ctx, trades, group_rows, rule_of)

    # One credit Reconciled / Pending Review in two or more groups → all become Unmatched (Bank Entry Used Twice)
    used = {}
    for gr in group_rows:
        if gr["Status"] in (S.RECONCILED, S.PENDING_REVIEW):
            used.setdefault(gr["Remarks (Net amount)"], []).append(gr["Group ID"])
    for gr in group_rows:
        ref = gr["Remarks (Net amount)"]
        if gr["Status"] in (S.RECONCILED, S.PENDING_REVIEW) and len(used[ref]) > 1:
            others = ", ".join(x for x in used[ref] if x != gr["Group ID"])
            gr.update(Status=S.UNMATCHED, Reason=S.label(S.USED_TWICE, f"Bank ref {ref} also matched group {others}"),
                      **{"Suggested Bank Ref": ref, "Remarks (Net amount)": None})

    # A Name Mismatch whose Remarks credit is used by another group → Remarks left empty (as for redemptions)
    taken = {}
    for gr in group_rows:
        if gr["Status"] in (S.RECONCILED, S.PENDING_REVIEW, S.NAME_MISMATCH) and gr["Remarks (Net amount)"]:
            taken.setdefault(gr["Remarks (Net amount)"], []).append(gr["Group ID"])
    for gr in group_rows:
        ref = gr["Remarks (Net amount)"]
        if gr["Status"] == S.NAME_MISMATCH and ref and len(taken[ref]) > 1:
            others = ", ".join(x for x in taken[ref] if x != gr["Group ID"])
            gr.update(Reason=gr["Reason"] + f" (bank ref {ref} is also used by group {others})",
                      **{"Remarks (Net amount)": None})

    # Name Mismatch never fills Remarks – the bank ref goes to Suggested Bank Ref and stays reserved
    for gr in group_rows:
        S.hold_name_mismatch(gr)

    # Write each group's result back to every trade in it
    group_rows.sort(key=lambda gr: gr["Group ID"])
    for gr in group_rows:
        for idx in gr["_index"]:
            for col in SUB_RESULT_COLUMNS:
                if col in gr:
                    trades.at[idx, col] = gr[col]
    groups = pd.DataFrame(group_rows).drop(columns="_index") if group_rows else pd.DataFrame()

    return SubResult(trades, groups, credits_of_the_day(all_credits, trades, group_rows, sd), outstanding_vd)


# ==================================================================
# Bank Credits sheet (credits with As of Date = SD, showing which were matched today)
# ==================================================================
def credits_of_the_day(all_credits: pd.DataFrame, trades: pd.DataFrame, group_rows: list, sd: date) -> pd.DataFrame:
    day = all_credits[all_credits["As of Date"] == sd].copy()
    by_ref = {}
    for gr in group_rows:
        # Reconciled / Pending Review: the ref in Remarks; Name Mismatch: the reserved ref (Remarks is left blank)
        ref = gr["Remarks (Net amount)"] if gr["Status"] in (S.RECONCILED, S.PENDING_REVIEW) else \
            gr.get(S.RESERVED_REF) if gr["Status"] == S.NAME_MISMATCH else None
        if ref:
            tns = trades.loc[gr["_index"], "Trans Number"].astype(str).tolist() if "_index" in gr else []
            by_ref.setdefault(ref, []).append((gr, tns))
    status, tns_col, reason, color = [], [], [], []
    for _, c in day.iterrows():
        ref = c["Bank Reference"]
        if ref in by_ref:
            grs = by_ref[ref]
            status.append(" / ".join(dict.fromkeys(
                f"{gr['Status']} – suggested, please confirm" if gr["Status"] == S.NAME_MISMATCH else gr["Status"]
                for gr, _ in grs)))
            tns_col.append(", ".join(tn for _, tns in grs for tn in tns))
            reason.append(" / ".join(f"{gr['Group ID']}: {gr['Reason']}" for gr, _ in grs))
            # the engine colours by status: white > orange > green > yellow
            color.append(S.credit_colour([gr["Status"] for gr, _ in grs]))
        elif c["Collection"]:
            status.append("Collection Account"), tns_col.append(None)
            reason.append("Transfer from the custodian to pay redemptions – not a subscription"), color.append("collection")
        else:
            payer = normalize(c["Payer"])
            label = next((lab for key, lab in MANUAL_PAYERS if key in payer), None)
            status.append(label or "Not matched today"), tns_col.append(None)
            reason.append(None if label else "Not used for SD trades (often an advance payment for a later SD)")
            color.append("white")
    day.insert(0, "Reason", reason)
    day.insert(0, "Matched Trans Number(s)", tns_col)
    day.insert(0, "Recon Status", status)
    day["_color"] = color
    return day


# ==================================================================
# Wrapper for the report: whether Sub ran, check results, input files
# ==================================================================
@dataclass
class SubOutput:
    pr_sheet: object = None                        # the P&R Subscription tab (readers.PRSheet)
    result: SubResult = None                       # only when the run succeeded
    error: str = ""                                # why it did not run (shown in red on the Summary sheet)
    checks: list = field(default_factory=list)     # [(check name, result), ...]
    inputs: list = field(default_factory=list)     # [(file name, path), ...]
