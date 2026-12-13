"""
text_utils.py: text helpers: one format for comparing, and BNF= / BBK= etc. taken from Bank Statement Text.
"""
import math
import re
from difflib import SequenceMatcher


def is_blank(value) -> bool:
    """
    Whether a cell is "empty".
    An empty Excel cell can come into Python as None or as NaN (the special "not a number" value);
    both count as empty, otherwise NaN would turn into the text "nan".
    """
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    return str(value).strip() == ""


def normalize(text) -> str:
    """
    Normalise before comparing, so one name written in different ways compares equal:
      - upper case
      - spaces, punctuation and brackets removed: only letters and digits stay
    Examples:
      "BANK NOMINEESTRADE SETTLEMENT"  → "BANKNOMINEESTRADESETTLEMENT"
      "BANK NOMINEES  TRADE SETTLEMENT" → "BANKNOMINEESTRADESETTLEMENT"   (both the same)
    """
    if is_blank(text):
        return ""
    return re.sub(r"[^A-Z0-9]", "", str(text).upper())


def clean_spaces(text) -> str:
    """Runs of spaces and line breaks become one space, ends trimmed (for display). Empty cell → ""."""
    if is_blank(text):
        return ""
    return re.sub(r"\s+", " ", str(text)).strip()


def extract_field(text, field: str) -> str:
    """
    Bank Statement Text has several lines, e.g.:
        /REF-7261104A0B12
        BBK= EXAMPLE BANK LTD ...
        BNF=EXAMPLE LIFE LTD 068807 SG
    extract_field(text, "BNF") → "EXAMPLE LIFE LTD 068807 SG"
    An empty string when not found.
    """
    if not isinstance(text, str):
        return ""
    match = re.search(rf"^\s*{field}\s*=(.*)$", text, flags=re.MULTILINE)
    return clean_spaces(match.group(1)) if match else ""


def beneficiary(text) -> str:
    """
    The payee in Bank Statement Text. Two formats:
      format 1 (usual): a line "BNF=EXAMPLE LIFE LTD 068807 SG" → what follows BNF=
      format 2 (e.g. some part payments): no BNF= line, the payee is on the first line
            EXAMPLE BANKING S.A.
            /ENTRY-21 SEP
            CLG/REF  7261104C0D34
          → the first line (a first line starting with "/" does not count: that is a number such as /REF-)
    """
    bnf = extract_field(text, "BNF")
    if bnf or not isinstance(text, str):
        return bnf
    first_line = clean_spaces(text.strip().splitlines()[0]) if text.strip() else ""
    return "" if first_line.startswith("/") else first_line


COUNTRY_CODES = {"SG", "LU", "ES", "GB", "TH", "HK", "US", "NA", "MY", "ID", "IN", "CN", "JP", "AU"}
IGNORED_NAME_WORDS = {"DECEASED"}   # the P&R adds DECEASED after a deceased investor's name; Bank Statement does not


def name_words(name) -> set:
    """
    Split a personal name into "a set of words", to compare individual investors' names (any order):
      - upper case, punctuation removed
      - words with digits (postcodes, numbers) and country codes (SG, LU…) removed
      - words in IGNORED_NAME_WORDS removed (e.g. DECEASED)
    e.g. "TAN MEI LING 670154 SG" → {"TAN", "MEI", "LING"}
        "MEI LING TAN"            → {"TAN", "MEI", "LING"}   (the same)
    """
    if is_blank(name):
        return set()
    words = re.sub(r"[^A-Z0-9 ]", " ", str(name).upper()).split()
    return {w for w in words
            if not re.search(r"\d", w) and w not in COUNTRY_CODES and w not in IGNORED_NAME_WORDS}


def strip_brackets(name) -> str:
    """
    Remove brackets and what is in them.
    Cash individual investors ONLY: P&R personal names often add a Chinese name in brackets; Bank Statement does not.
    e.g. "WEI MING (LI WEIMING) CHEN" → "WEI MING  CHEN"
    NOT used for company names: in "EXAMPLE LIFE (SINGAPORE) PTE LTD" the SINGAPORE in brackets still counts
    (companies go through contains_keyword, not here).
    """
    return re.sub(r"\([^)]*\)", " ", str(name)) if not is_blank(name) else ""


def same_person(bnf, account_name) -> bool:
    """
    Individual investor rule (only for Account Type = INDIVIDUAL and Tax Type = Cash):
    with brackets removed on both sides, the Bank Statement payee and the P&R Account Name have the same words (any order).
    """
    a, b = name_words(strip_brackets(bnf)), name_words(strip_brackets(account_name))
    return len(a) >= 2 and a == b


def similar_person(bnf, account_name) -> bool:
    """
    Individual investor: the words differ, but ALL words of one side are in the other and at least 2 are the same
    → most likely the same person with an extra word (such as an English name); a person confirms
    (Matched - Pending Review).
    e.g. Account Name "MEI LING JANE TAN", BNF "TAN MEI LING" → True (Account Name has the extra JANE)
    """
    a, b = name_words(strip_brackets(bnf)), name_words(strip_brackets(account_name))
    return len(a & b) >= 2 and a != b and (a <= b or b <= a)


def contains_keyword(haystack, keyword) -> bool:
    """After normalising, whether haystack (e.g. BNF) holds keyword."""
    k = normalize(keyword)
    return bool(k) and k in normalize(haystack)


def similarity(a, b) -> float:
    """How alike two texts are, 0 to 1. Only a pointer, when the dealer is not in the mapping."""
    a, b = normalize(a), normalize(b)
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()
