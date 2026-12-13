"""
readers.py: reads the input files into tables the program can work with (pandas DataFrames).

    read_pr_sheet()     reads one tab of the P&R report (Redemption / Subscription)
    read_bank_statement()      reads the Bank Statement report
    read_red_rules()    reads Red_Name_Rules of the Dealer Mapping
    read_fund_cycles()  reads the Fund Matrix: each fund's settlement cycle (T+N)

    For subscriptions:
    read_sub_rules()        reads Sub_Payment_Rules of the Dealer Mapping
    read_fund_abbrev()      reads Sub_Fund_Abbrev of the Dealer Mapping (fund-name abbreviations)
    read_fund_info()        reads the Fund Matrix: each fund's name and subscription cycle (Settlement - Subs)
    read_fund_holidays()    reads the Fund Holiday files: each fund's holidays + Singapore public holidays
    find_outstanding_file() finds the Outstanding Report of one day (VD) in the Outstanding Report folder
    read_outstanding()      reads "Debits not realized" of the Outstanding Report (SGD and USD tabs)

A DataFrame is a table in memory, like an Excel sheet: rows and columns that can be filtered and added up.
"""
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import pandas as pd
from openpyxl import load_workbook

from .text_utils import beneficiary, clean_spaces, extract_field, is_blank


# ------------------------------------------------------------------
# 1. P&R report
# ------------------------------------------------------------------
@dataclass
class PRSheet:
    """One P&R tab as read."""
    name: str              # tab name, e.g. "Redemption"
    header_row: int        # Excel row of the header (row 3 on the Redemption tab)
    headers: list          # [(column number, column name), ...]
    trades: pd.DataFrame   # one row per trade, plus excel_row = its row number in the Excel file
    worksheet: object      # the original sheet, used to copy the columns after G as they are into the output


def _find_header_row(ws, must_have: str, search_rows: int = 15) -> int:
    """The header is the first row (of the first few) that holds a given column name, wherever it moved."""
    for r in range(1, search_rows + 1):
        values = [clean_spaces(c.value) for c in ws[r]]
        if must_have in values:
            return r
    raise ValueError(f"Sheet '{ws.title}', first {search_rows} rows: column '{must_have}' not found")


def read_pr_sheet(pr_file: Path, sheet_name: str) -> PRSheet:
    """Read one P&R tab. read_pr_sheets reads several and opens the file once, which is much faster."""
    return read_pr_sheets(pr_file, [sheet_name])[sheet_name]


def read_pr_sheets(pr_file: Path, sheet_names: list) -> dict:
    """
    Read several P&R tabs at once and return {tab name: PRSheet}.
    Opening a P&R workbook takes several seconds (it holds large sheets such as MAIN_RAW), so it is opened once.
    """
    # data_only=True: a cell with a formula gives its calculated value, not the formula
    wb = load_workbook(pr_file, data_only=True)
    return {name: parse_pr_worksheet(wb[name]) for name in sheet_names}


def parse_pr_worksheet(ws) -> PRSheet:
    """Turn an open P&R sheet into a PRSheet."""
    sheet_name = ws.title
    header_row = _find_header_row(ws, "Trans Number")

    # Read the header. Some column names repeat (the Redemption tab has two "Status"):
    # from the second one on they become "Status.1", "Status.2", so they do not overwrite each other.
    headers, seen = [], {}
    for cell in ws[header_row]:
        name = clean_spaces(cell.value)
        if not name:
            continue
        if name in seen:
            seen[name] += 1
            name = f"{name}.{seen[name]}"
        else:
            seen[name] = 0
        headers.append((cell.column, name))

    # Read the rows: every row with a Trans Number is a trade
    tn_col = next(col for col, name in headers if name == "Trans Number")
    records = []
    for r in range(header_row + 1, ws.max_row + 1):
        if ws.cell(r, tn_col).value in (None, ""):
            continue
        row = {name: ws.cell(r, col).value for col, name in headers}
        row["excel_row"] = r
        records.append(row)

    trades = pd.DataFrame(records)
    if not trades.empty:
        for col in ("Trade Date", "Settlement Date"):
            trades[col] = pd.to_datetime(trades[col], errors="coerce").dt.date
        trades["Net Amount"] = pd.to_numeric(trades["Net Amount"], errors="coerce")
        # Text columns lose extra spaces; empty cells become "" (empty string), which is easier to test later
        for col in ("Dealer Account Number", "Account Name", "Dealer Name",
                    "Registration Agent Code", "Fund", "Currency", "Trans Type Desc"):
            trades[col] = trades[col].map(clean_spaces)
    return PRSheet(sheet_name, header_row, headers, trades, ws)


# ------------------------------------------------------------------
# 2. Bank Statement report
# ------------------------------------------------------------------
def read_bank_statement(bank_statement_file: Path) -> pd.DataFrame:
    """
    Read the Bank Statement report, keep the rows with Row Type = Data and split BNF / BBK / ORG out of Text.
    The header row (the one with "As of Date") is found wherever it is, not fixed at row 6.
    """
    raw = pd.read_excel(bank_statement_file, header=None)
    header_idx = next(i for i in range(20)
                      if "As of Date" in [clean_spaces(v) for v in raw.iloc[i].tolist()])
    df = pd.read_excel(bank_statement_file, header=header_idx)
    df.columns = [clean_spaces(c) for c in df.columns]

    df = df[df["Row Type"] == "Data"].copy()
    df["As of Date"] = pd.to_datetime(df["As of Date"], format="%d-%b-%Y", errors="coerce").dt.date
    df["Amount"] = pd.to_numeric(df["Amount"], errors="coerce").round(2)
    df["Bank Reference"] = df["Bank Reference"].map(clean_spaces)
    df["BNF"] = df["Text"].map(beneficiary)   # BNF= when there is one, else the first line (see text_utils.beneficiary)
    df["BBK"] = df["Text"].map(lambda t: extract_field(t, "BBK"))
    df["ORG"] = df["Text"].map(lambda t: extract_field(t, "ORG"))
    return df.reset_index(drop=True)


# ------------------------------------------------------------------
# 3. Dealer Mapping
# ------------------------------------------------------------------
def read_red_rules(mapping_file: Path) -> dict:
    """
    Returns {key: [(field, keyword), ...]}, e.g.:
        {"AGENTOA": [("BNF", "CPF INVESTMENT CLEARING"), ("BBK", "EXAMPLE BANK")], ...}
    Dealers with Active = N in Dealer_Master are left out.
    """
    master = pd.read_excel(mapping_file, sheet_name="Dealer_Master")
    inactive = set(master.loc[master["Active"].astype(str).str.upper() == "N", "Key"].map(clean_spaces))

    rules_df = pd.read_excel(mapping_file, sheet_name="Red_Name_Rules")
    rules = {}
    for _, row in rules_df.iterrows():
        key = clean_spaces(row["Key"])
        field = clean_spaces(row["Check Field"]).upper()
        keyword = clean_spaces(row["Keyword"])
        if not key or not keyword or key in inactive:
            continue
        rules.setdefault(key, []).append((field, keyword))
    return rules


# ------------------------------------------------------------------
# 4. Fund Matrix
# ------------------------------------------------------------------
def read_fund_cycles(fund_matrix_file: Path, sheets: list) -> dict:
    """
    Returns {fund code: redemption settlement cycle}, e.g. {"FND1": "T+4", "FND2": "T+2", ...}
    From the "Platform A Fund Code" and "Settlement - Reds" columns of the Fund Matrix.
    """
    cycles = {}
    for sheet in sheets:
        raw = pd.read_excel(fund_matrix_file, sheet_name=sheet, header=None, nrows=15)
        header_idx = next(i for i in range(len(raw))
                          if "Platform A Fund Code" in [clean_spaces(v) for v in raw.iloc[i].tolist()])
        fm = pd.read_excel(fund_matrix_file, sheet_name=sheet, header=header_idx,
                           usecols=lambda c: clean_spaces(c) in ("Platform A Fund Code", "Settlement - Reds"))
        fm.columns = [clean_spaces(c) for c in fm.columns]
        for _, row in fm.dropna(subset=["Platform A Fund Code"]).iterrows():
            code = clean_spaces(row["Platform A Fund Code"])
            cycle = clean_spaces(row["Settlement - Reds"]).upper().replace(" ", "")
            if code and cycle and code not in cycles:
                cycles[code] = cycle
    return cycles


# ==================================================================
# Readers used for subscriptions
# ==================================================================

# ------------------------------------------------------------------
# 5. Dealer Mapping: Sub_Payment_Rules, Sub_Fund_Abbrev
# ------------------------------------------------------------------
SUB_RULE_COLUMNS = {           # Excel column name → name used in the program
    "Key Type": "key_type", "Key": "key", "Currency": "currency", "Handling": "handling",
    "Payer Keyword (ORG)": "payer", "Check ISIN": "isin", "Check QTY (Units)": "qty",
    "Check Account #": "account", "Check Fund Name": "fund_name", "Check Fund Code": "fund_code",
    "TD in Text (format)": "td_format", "Group By": "group_by", "Expected Arrival": "arrival",
}
SUB_CHECK_FIELDS = ("isin", "qty", "account", "fund_name", "fund_code")
KEY_TYPES = ("Reg Agent Code", "Dealer Account", "Account Name", "Account Name Contains")
HANDLINGS = ("Auto", "Manual - Breakdown Dealer", "Manual - CPF/SRS", "Manual")
GROUP_BYS = ("Single", "SD", "SD + TD", "Fund + TD", "TD + Cycle", "SD (all matching accounts)", "Single, then TD")
DEALER_SD = "Dealer SD (weekends + SG public holidays)"
ARRIVALS = ("SD", "TD+1", "TD+2", "TD+3", DEALER_SD)
# Renamed (counted the same way; the old name did not say it skips Singapore public holidays); the old name is
# still read and becomes the new name
OLD_ARRIVAL_NAMES = {"Dealer SD (weekends only)": DEALER_SD}
# The payer keyword checks the ORG= line of Text by default; "OGB: <BANK NAME>" checks the OGB= line instead
# (OGB = the paying bank)
PAYER_FIELDS = ("ORG", "OGB")


class MappingError(ValueError):
    """The Dealer Mapping has a wrong entry (e.g. a value that is not in the drop-down list)."""


def read_sub_rules(mapping_file: Path) -> list:
    """
    Read Sub_Payment_Rules, one dict per row, e.g.:
        {"row": 9, "key_type": "Dealer Account", "key": "DLR0000001", "currency": "", "handling": "Auto",
         "payer": "EXAMPLE PORTFOLIO", "payer_field": "ORG", "isin": True, "qty": False, "account": True, ...,
         "group_by": "Single", "arrival": "TD+1"}
    Payer "OGB: EXAMPLE BANK" → payer_field = "OGB", payer = "EXAMPLE BANK" (checks the OGB= line).
    "row" = the Excel row of this rule; results say "Sub_Payment_Rules row 9" so it is easy to look up.
    Keys with Active = N in Dealer_Master are left out (Account Name Contains rows are not in Dealer_Master).
    A wrong value (not in a drop-down list) → MappingError naming the rows.
    """
    master = pd.read_excel(mapping_file, sheet_name="Dealer_Master", dtype=object)
    inactive = {clean_spaces(k).upper() for k, a in zip(master["Key"], master["Active"])
                if clean_spaces(a).upper() == "N"}

    df = pd.read_excel(mapping_file, sheet_name="Sub_Payment_Rules", dtype=object)
    df.columns = [clean_spaces(c) for c in df.columns]
    missing = [c for c in SUB_RULE_COLUMNS if c not in df.columns]
    if missing:
        raise MappingError(f"Sub_Payment_Rules is missing these columns: {missing} (please do not rename the headers)")

    rules, problems = [], []
    for i, row in df.iterrows():
        r = {name: clean_spaces(row[col]) for col, name in SUB_RULE_COLUMNS.items()}
        if not r["key"]:
            continue
        r["row"] = i + 2                                   # the header is row 1, data starts at row 2
        for f in SUB_CHECK_FIELDS:
            r[f] = r[f].upper() == "Y"
        r["currency"] = r["currency"].upper()
        r["arrival"] = OLD_ARRIVAL_NAMES.get(r["arrival"], r["arrival"])
        m = re.match(r"^\s*([A-Za-z]{3})\s*:\s*(.*)$", r["payer"])
        r["payer_field"] = "ORG"
        if m and m.group(1).upper() in PAYER_FIELDS:
            r["payer_field"], r["payer"] = m.group(1).upper(), clean_spaces(m.group(2))
        if r["key_type"] != "Account Name Contains" and r["key"].upper() in inactive:
            continue
        bad = []
        if r["key_type"] not in KEY_TYPES:
            bad.append(f"Key Type '{r['key_type']}'")
        if r["handling"] not in HANDLINGS:
            bad.append(f"Handling '{r['handling']}'")
        if r["handling"] == "Auto":
            if r["group_by"] not in GROUP_BYS:
                bad.append(f"Group By '{r['group_by']}'")
            if r["arrival"] not in ARRIVALS:
                bad.append(f"Expected Arrival '{r['arrival']}'")
        if r["currency"] not in ("", "SGD", "USD"):
            bad.append(f"Currency '{r['currency']}'")
        if bad:
            problems.append(f"  row {r['row']} ({r['key']}): " + ", ".join(bad))
        rules.append(r)
    if problems:
        raise MappingError("Sub_Payment_Rules in the Dealer Mapping has values that are not in the drop-down lists:\n"
                           + "\n".join(problems))
    return rules


def read_fund_abbrev(mapping_file: Path) -> list:
    """Read Sub_Fund_Abbrev: [("GLB", "GLOBAL"), ("EM", "EMERGING"), ...]. No such sheet → empty list."""
    try:
        df = pd.read_excel(mapping_file, sheet_name="Sub_Fund_Abbrev", dtype=object)
    except ValueError:
        return []
    df.columns = [clean_spaces(c) for c in df.columns]
    pairs = []
    for a, m in zip(df.get("Abbreviation in Bank Statement", []), df.get("Means", [])):
        a, m = clean_spaces(a).upper(), clean_spaces(m).upper()
        if a and m:
            pairs.append((a, m))
    return pairs


# ------------------------------------------------------------------
# 6. Fund Matrix: fund names and subscription cycles
# ------------------------------------------------------------------
def read_fund_info(fund_matrix_file: Path, sheets: list) -> dict:
    """
    Returns {fund code: {"name": "Example Indonesia Equity Fund", "sub_cycle": "T+4", "isins": [...]}, ...}
    From the "Platform A Fund Code", "Fund Name", "Settlement - Subs" and "ISIN" columns of the Fund Matrix
    (one ISIN per share class, to tell when Bank Statement Text shows "the ISIN of another fund").
    """
    wanted = ("Platform A Fund Code", "Fund Name", "Settlement - Subs", "ISIN")
    info = {}
    for sheet in sheets:
        raw = pd.read_excel(fund_matrix_file, sheet_name=sheet, header=None, nrows=15)
        header_idx = next(i for i in range(len(raw))
                          if "Platform A Fund Code" in [clean_spaces(v) for v in raw.iloc[i].tolist()])
        fm = pd.read_excel(fund_matrix_file, sheet_name=sheet, header=header_idx,
                           usecols=lambda c: clean_spaces(c) in wanted)
        fm.columns = [clean_spaces(c) for c in fm.columns]
        for _, row in fm.iterrows():
            code = clean_spaces(row["Platform A Fund Code"]).upper()
            if not code:
                continue
            isin = clean_spaces(row["ISIN"]).upper() if "ISIN" in fm.columns else ""
            if code not in info:
                info[code] = {"name": clean_spaces(row["Fund Name"]),
                              "sub_cycle": clean_spaces(row["Settlement - Subs"]).upper().replace(" ", ""),
                              "isins": []}
            if isin:
                info[code]["isins"].append(isin)
    return info


# ------------------------------------------------------------------
# 7. Fund Holiday files
# ------------------------------------------------------------------
@dataclass
class Holidays:
    """Each fund's holidays + Singapore public holidays."""
    by_fund: dict = field(default_factory=dict)    # {"FND1": {date, ...}, ...} (Singapore public holidays included)
    public: set = field(default_factory=set)       # Singapore public holidays
    years: set = field(default_factory=set)        # years the files cover, e.g. {2026}
    files: list = field(default_factory=list)

    def for_funds(self, funds) -> set:
        """The holidays of several funds together (any one closed counts), plus public holidays."""
        days = set(self.public)
        for f in funds:
            days |= self.by_fund.get(clean_spaces(f).upper(), set())
        return days


def read_fund_holidays(files: list) -> Holidays:
    """
    Read the Holiday_List sheet of one or more Fund Holiday files (e.g. one for 2026 and one for 2027):
    Fund Code | Holiday Date | Weekday | Type. A Type holding "Public Holiday" is a Singapore public holiday.
    """
    h = Holidays(files=list(files))
    for f in files:
        df = pd.read_excel(f, sheet_name="Holiday_List", dtype=object)
        df.columns = [clean_spaces(c) for c in df.columns]
        for code, day, kind in zip(df["Fund Code"], df["Holiday Date"], df["Type"]):
            d = pd.to_datetime(day, errors="coerce")
            if pd.isna(d):
                continue
            d = d.date()
            code = clean_spaces(code).upper()
            if code:
                h.by_fund.setdefault(code, set()).add(d)
            if "PUBLIC" in clean_spaces(kind).upper():
                h.public.add(d)
            h.years.add(d.year)
    return h


# ------------------------------------------------------------------
# 8. Outstanding Report
# ------------------------------------------------------------------
# Any short prefix before "VD" is accepted (the company code in production, another code in demo data)
OUTSTANDING_NAME = re.compile(r"Daily Outstanding Report_(?:[A-Za-z0-9]+_)?VD\s*(\d{8})", re.IGNORECASE)


def find_outstanding_files(folder: Path) -> dict:
    """
    Find every Outstanding Report in the folder (month subfolders included): {VD date: file}.
    File names "Daily Outstanding Report_XYZ_VD 15092026" or "…_VD15092026" (with or without a space after VD);
    an "(Updated)" version of the same day wins; "~$" temporary files that Excel makes while open are ignored.
    """
    found = {}
    for p in sorted(Path(folder).rglob("*.xls*")):
        if p.name.startswith("~$"):
            continue
        m = OUTSTANDING_NAME.search(p.name)
        if not m:
            continue
        try:
            vd = datetime.strptime(m.group(1), "%d%m%Y").date()
        except ValueError:
            continue
        updated = "updated" in p.name.lower()
        if vd not in found or (updated and "updated" not in found[vd].name.lower()):
            found[vd] = p
    return found


def _cell_text(v) -> str:
    return "" if is_blank(v) else str(v)


def _transaction_nb(v) -> str:
    """Transaction Nb as text: 2658900.0 → "2658900"; "-" or an empty cell → ""."""
    if is_blank(v):
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = clean_spaces(v).upper()
    return "" if s in ("-", "NAN") else s


def _to_date(v):
    d = pd.to_datetime(v, errors="coerce", dayfirst=True) if not isinstance(v, (date, datetime)) else pd.Timestamp(v)
    return None if pd.isna(d) else d.date()


def read_outstanding(path: Path) -> pd.DataFrame:
    """
    Read the "Debits not realized" part of the (SGD) and (USD) tabs of the Outstanding Report,
    keeping only rows with a Transaction Nb (money that came early; float, fee accruals and other rows without one
    are left out).
    Columns returned: Currency | Fund | Transaction Nb | TD | SD | Amount | Post Date | Description
    """
    book = pd.ExcelFile(path)
    rows = []
    for sheet in book.sheet_names:
        m = re.match(r"\((SGD|USD)\)", sheet.strip(), re.IGNORECASE)
        if not m:
            continue
        currency = m.group(1).upper()
        df = pd.read_excel(book, sheet_name=sheet, header=None, dtype=object)
        first_col = [_cell_text(v).strip().lower() for v in df[0]]
        starts = [i for i, v in enumerate(first_col) if v.startswith("debits not realized")]
        if not starts:
            continue
        # Find the header in the rows under the section title (the row with "Transaction Nb")
        hdr = next((k for k in range(starts[0] + 1, min(starts[0] + 6, len(df)))
                    if any("transaction nb" in _cell_text(v).lower() for v in df.iloc[k])), None)
        if hdr is None:
            continue
        names = [clean_spaces(_cell_text(v)).split(" (")[0] for v in df.iloc[hdr]]
        col = {n: i for i, n in reversed(list(enumerate(names))) if n}   # column name → column number (the first one when names repeat)
        for k in range(hdr + 1, len(df)):
            values = df.iloc[k]
            if any("sub total" in _cell_text(v).lower() for v in values):
                break
            tn = _transaction_nb(values[col["Transaction Nb"]]) if "Transaction Nb" in col else ""
            if not tn:
                continue
            amount = pd.to_numeric(values[col["Amount"]], errors="coerce") if "Amount" in col else None
            rows.append({
                "Currency": currency,
                "Fund": clean_spaces(_cell_text(values[col["Fund"]])) if "Fund" in col else "",
                "Transaction Nb": tn,
                "TD": _to_date(values[col["TD"]]) if "TD" in col else None,
                "SD": _to_date(values[col["SD"]]) if "SD" in col else None,
                "Amount": None if amount is None or pd.isna(amount) else round(float(amount), 2),
                "Post Date": _to_date(values[col["Post Date"]]) if "Post Date" in col else None,
                "Description": clean_spaces(_cell_text(values[col["Description"]])) if "Description" in col else "",
            })
    return pd.DataFrame(rows, columns=["Currency", "Fund", "Transaction Nb", "TD", "SD", "Amount",
                                       "Post Date", "Description"])
