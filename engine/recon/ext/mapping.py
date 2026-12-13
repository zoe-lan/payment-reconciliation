"""
mapping.py — mapping used only by the new modules. Since 22 Nov 2026 the three sheets are part
of the Dealer Mapping workbook (the original tool does not read them); config.ini new_mapping_file points to it.

Sheets (the program reads the named columns; other columns are notes for people):
  Agent_Payer_Rules     Agent Code | Payer Keyword (ORG) | OGB Keyword | OBI Keyword
                        (every keyword that is filled in must be found; ALD = ORG + OGB + OBI, BRCH = OGB + OBI)
  Breakdown_Dealers     Dealer | Dealer Account | Payment Method | Payer Keyword (ORG) | OGB Keyword (blank = ORG only)
  Breakdown_Fund_Names  Name in Breakdown | Fund Code

Breakdown fund names are also matched automatically against the transaction extract's Fund Name after removing
"Northwind", "Fund", "SGD", "USD", "Class"; the sheet is only needed for names that do not match that way.
Keywords are compared in upper case with spaces removed ("(CPF)" and "(SRS)" keep their brackets).
"""
import re
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from ..text_utils import clean_spaces

DEFAULT_AGENT_RULES = [
    # (agent code, payer keyword in ORG, keyword in OGB, keyword in OBI, notes)
    ("ALDOA", "RETAIL CPF SRS OPS", "ALD BANK LTD", "(CPF)", "History Jul–Oct: all three 49/49"),
    ("ALDSRS", "RETAIL CPF SRS OPS", "ALD BANK LTD", "(SRS)", "History Jul–Oct: all three 71/71"),
    ("BRCHOA", "", "BIRCH BANKING CORPORATION", "BRCH SRS APPLICATION",
     "ORG not used (two spellings); OA and SRS credits have the same text – told apart only by amount"),
    ("BRCHSRS", "", "BIRCH BANKING CORPORATION", "BRCH SRS APPLICATION",
     "ORG not used (two spellings); OA and SRS credits have the same text – told apart only by amount"),
    ("CDROA", "CDR SINGAPORE - CPFIS/SRS OPS", "", "CDR CPFIS .OA", "only 1 payment in History"),
    ("CDRSRS", "CDR SINGAPORE - CPFIS/SRS OPS", "", "", "no subscription payment in History – ORG only"),
]
DEFAULT_BREAKDOWN_DEALERS = [
    # (dealer, dealer account, payment method in breakdown, payer keyword, OGB keyword) – ORG only
    ("Platform A", "PLA0000003", "Non-Cash", "PLATFORM A FINANCIAL", ""),
    ("Platform A", "PLA0000004", "Cash", "PLATFORM A FINANCIAL", ""),
    ("Platform B", "PLB0000002", "", "PLATFORM B SECURITIES", ""),
    ("Platform B", "PLB0000027", "", "PLATFORM B SECURITIES", ""),
]
FUND_STOP = re.compile(r"\b(NORTHWIND|FUND|SGD|USD|CLASS|THE)\b")


def fund_key(name) -> str:
    s = FUND_STOP.sub(" ", clean_spaces(name).upper())
    return re.sub(r"[^A-Z]", "", s)


@dataclass
class NewModuleMapping:
    agent_rules: dict = field(default_factory=dict)        # {agent code: {"payer", "obi"}}
    dealers: dict = field(default_factory=dict)            # {"Platform A": {"accounts": {acct: method}, "payer", "ogb"}}
    fund_names: dict = field(default_factory=dict)         # {fund_key(name): code}
    file: Path = None

    def dealer_of_account(self, account) -> str:
        account = clean_spaces(account).upper()
        for dealer, d in self.dealers.items():
            if account in d["accounts"]:
                return dealer
        return ""

    def fund_code(self, breakdown_name, tee_names: dict) -> str:
        """breakdown fund name → fund code (sheet first, then the transaction extract's names)."""
        k = fund_key(breakdown_name)
        return self.fund_names.get(k) or tee_names.get(k, "")


def read_new_mapping(path: Path) -> NewModuleMapping:
    m = NewModuleMapping(file=path)
    if path is not None and Path(path).exists():
        book = pd.ExcelFile(path)
        a = pd.read_excel(book, "Agent_Payer_Rules", dtype=str).fillna("")
        for _, r in a.iterrows():
            code = clean_spaces(r["Agent Code"]).upper()
            if code:
                m.agent_rules[code] = {"payer": clean_spaces(r["Payer Keyword (ORG)"]),
                                       "ogb": clean_spaces(r.get("OGB Keyword", "")),
                                       "obi": clean_spaces(r["OBI Keyword"])}
        d = pd.read_excel(book, "Breakdown_Dealers", dtype=str).fillna("")
        for _, r in d.iterrows():
            dealer = clean_spaces(r["Dealer"])
            if not dealer:
                continue
            x = m.dealers.setdefault(dealer, {"accounts": {}, "payer": clean_spaces(r["Payer Keyword (ORG)"]),
                                              "ogb": clean_spaces(r["OGB Keyword"])})
            x["accounts"][clean_spaces(r["Dealer Account"]).upper()] = clean_spaces(r["Payment Method"])
        f = pd.read_excel(book, "Breakdown_Fund_Names", dtype=str).fillna("")
        for _, r in f.iterrows():
            if clean_spaces(r["Name in Breakdown"]) and clean_spaces(r["Fund Code"]):
                m.fund_names[fund_key(r["Name in Breakdown"])] = clean_spaces(r["Fund Code"]).upper()
    else:                                                    # no workbook yet → built-in defaults
        for code, payer, ogb, obi, _ in DEFAULT_AGENT_RULES:
            m.agent_rules[code] = {"payer": payer, "ogb": ogb, "obi": obi}
        for dealer, acct, method, payer, ogb in DEFAULT_BREAKDOWN_DEALERS:
            x = m.dealers.setdefault(dealer, {"accounts": {}, "payer": payer, "ogb": ogb})
            x["accounts"][acct] = method
    return m


def write_default_mapping(path: Path) -> None:
    """Create the workbook with the values suggested in  (used once when setting up)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    sheets = [
        ("Agent_Payer_Rules", ["Agent Code", "Payer Keyword (ORG)", "OGB Keyword", "OBI Keyword", "Notes"],
         [list(r) for r in DEFAULT_AGENT_RULES]),
        ("Breakdown_Dealers", ["Dealer", "Dealer Account", "Payment Method", "Payer Keyword (ORG)", "OGB Keyword", "Notes"],
         [list(r) + [""] for r in DEFAULT_BREAKDOWN_DEALERS]),
        ("Breakdown_Fund_Names", ["Name in Breakdown", "Fund Code", "Notes"],
         [["(add a row only when a breakdown name does not match the transaction extract automatically)", "", ""]]),
    ]
    readme = wb.active
    readme.title = "README"
    for line in ["New Module Mapping – used by the engine only (CPF/SRS agent banks, Platform A, Platform B).",
                 "Values suggested in  (History Jul–Oct 2026); review before relying on them.",
                 "Keywords: upper case, spaces ignored; (CPF) / (SRS) keep their brackets.",
                 "Do not rename sheets or header cells."]:
        readme.append([line])
    for name, header, rows in sheets:
        ws = wb.create_sheet(name)
        ws.append(header)
        for c in ws[1]:
            c.font = Font(bold=True)
            c.fill = PatternFill("solid", fgColor="DDEBF7")
        for r in rows:
            ws.append(r)
        for col, width in zip("ABCDEF", (22, 34, 26, 24, 28, 60)):
            ws.column_dimensions[col].width = width
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
