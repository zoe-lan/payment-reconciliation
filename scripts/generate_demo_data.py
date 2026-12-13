"""
Generate a fictitious, internally consistent set of daily input files for the rule engine.

Everything here is invented: the fund house, funds, dealers, investors, banks, account numbers and amounts.
The files have the same layout as the real ones, so the engine's own readers are exercised. Output is
deterministic for a given seed (fixed workbook timestamps), so the generated files can be committed.

Each trade is built for one scenario and listed in scenarios.json with the status the engine should give it;
tests/engine/test_demo_data.py runs the engine on the generated files and compares.

    python scripts/generate_demo_data.py                 # writes demo_data/scenarios/
    python scripts/generate_demo_data.py --out /tmp/demo --seed 7
"""

from __future__ import annotations

import argparse
import io
import json
import os
import random
import re
import sys
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from faker import Faker
from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # run as a script: the app's engine adapter is used to balance the demo days
    sys.path.insert(0, str(ROOT))
ENGINE_DIR = ROOT / "engine"
DEFAULT_OUT = ROOT / "demo_data" / "scenarios"
FIXED_TIME = datetime(2026, 11, 21, 9, 0, 0)

SD = date(2026, 11, 20)  # Friday
PREV_DAY = date(2026, 11, 19)  # previous working day: the Outstanding Report VD
SD2 = date(2026, 11, 23)  # Monday: the second demo day, run after SD 20 Nov is closed
SECOND_DAY_FOLDER = "inputs-sd2"
PUBLIC_HOLIDAYS_2026 = [
    (date(2026, 1, 1), "New Year's Day"),
    (date(2026, 4, 3), "Good Friday"),
    (date(2026, 5, 1), "Labour Day"),
    (date(2026, 8, 10), "National Day (observed)"),
    (date(2026, 12, 25), "Christmas Day"),
]

COMPANY = "Northwind Select Portfolio"
MANAGER = "NORTHWIND ASSET MANAGEMENT"
COLLECTION_KEYWORD = "FUND COLLECTION TRANSFER"
ACCOUNTS = {"SGD": "6000100026", "USD": "6000100034"}
OUTSTANDING_PREFIX = "Daily Outstanding Report_NWS_VD"


# --------------------------------------------------------------------------- reference data
@dataclass(frozen=True)
class Fund:
    code: str
    name: str
    currency: str
    sub_cycle: str
    red_cycle: str
    isin: str


FUNDS = [
    Fund("NWAE", "Northwind Asia Equity Fund", "SGD", "T+3", "T+3", "SGDEMO000011"),
    Fund("NWTC", "Northwind Global Technology Fund", "SGD", "T+3", "T+3", "SGDEMO000029"),
    Fund("NWIN", "Northwind Income Fund", "SGD", "T+2", "T+2", "SGDEMO000037"),
    Fund("NWMM", "Northwind Money Market Fund", "SGD", "T+1", "T+1", "SGDEMO000045"),
    Fund("NWGB", "Northwind Global Bond Fund", "USD", "T+2", "T+2", "SGDEMO000052"),
]
FUND = {f.code: f for f in FUNDS}


@dataclass(frozen=True)
class Dealer:
    key: str
    code: str
    dealer_name: str
    account_name: str
    category: str
    red_keyword: str | None  # BNF keyword in Red_Name_Rules; None = not in the mapping
    sub_payer: str | None  # ORG keyword in Sub_Payment_Rules
    sub_handling: str = "Auto"
    group_by: str = "Single"
    arrival: str = "SD"
    in_mapping: bool = True


DEALERS = [
    Dealer(
        "HLA0000001",
        "HLA",
        "HARBOURLINE LIFE A/C POLICY",
        "HARBOURLINE LIFE ASSURANCE LTD - INVESTMENT OPS",
        "Insurer",
        "HARBOURLINE LIFE ASSURANCE",
        "HARBOURLINE LIFE ASSURANCE",
    ),
    Dealer(
        "KFP0000001",
        "KFP",
        "KESTREL FUND PLATFORM",
        "KESTREL FUND PLATFORM PTE LTD - CLIENTS A/C",
        "Platform",
        "KESTREL FUND PLATFORM",
        "KESTREL FUND PLATFORM",
        group_by="SD",
    ),
    Dealer(
        "MBN0000001",
        "MBN",
        "MERIDIAN BANK NOMINEES",
        "MERIDIAN BANK NOMINEES PTE LTD - CUSTODY",
        "Bank nominee",
        "MERIDIAN BANK NOMINEES",
        "MERIDIAN BANK NOMINEES",
    ),
    Dealer(
        "SPB0000001",
        "SPB",
        "SILVERBAY PRIVATE BANK",
        "SILVERBAY PRIVATE BANK LTD - DISCRETIONARY",
        "Private bank",
        "SILVERBAY PRIVATE BANK",
        "SILVERBAY PRIVATE BANK",
    ),
    Dealer(
        "ORS0000001",
        "ORS",
        "ORCHID SECURITIES",
        "ORCHID SECURITIES PTE LTD - HOUSE",
        "Broker",
        "ORCHID SECURITIES",
        "ORCHID SECURITIES",
        sub_handling="Manual",
    ),
    Dealer(
        "PEL0000001",
        "PEL",
        "PELICAN ADVISERS",
        "PELICAN ADVISERS PTE LTD - CLIENTS",
        "Adviser",
        None,
        None,
        in_mapping=False,
    ),
    Dealer(
        "MBN0000009", "MBN", "MERIDIAN BANK NOMINEES - RETAIL", "", "Bank nominee", None, None
    ),  # individuals' account; Account Name is the investor
]
DEALER = {d.key: d for d in DEALERS}


# --------------------------------------------------------------------------- generated rows
@dataclass
class Trade:
    side: str  # "RED" / "SUB"
    trans_number: int
    dealer: Dealer
    fund: Fund
    td: date
    net: float
    scenario: str
    expected: str
    trans_type: str = ""
    trans_type_desc: str = ""
    account_name: str = ""
    account_type: str = "CORPORATE"
    tax_type: str = "Cash"
    units: float = 0.0
    sd: date = SD
    final_status: str = ""  # the final a maker gives a trade the program leaves open (the money story)
    final_ref: str = ""


@dataclass
class Movement:
    as_of: date
    currency: str
    kind: str  # "Detail Credits" / "Detail Debits"
    amount: float
    bank_ref: str
    text: str


@dataclass
class Universe:
    trades: list[Trade] = field(default_factory=list)
    movements: list[Movement] = field(default_factory=list)
    advance_rows: list[dict] = field(default_factory=list)  # previous day's Outstanding, Debits not realized


class Builder:
    def __init__(self, seed: int, sd: date = SD, first_tn: int = 3100001):
        self.rnd = random.Random(seed)
        self.fake = Faker("en_GB")
        self.fake.seed_instance(seed)
        self.sd = sd
        self.next_tn = first_tn
        self.u = Universe()

    # ---- helpers ---------------------------------------------------------------
    def ref(self) -> str:
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789"
        return "26NW" + "".join(self.rnd.choice(alphabet) for _ in range(12))

    def amount(self, low: int = 5_000, high: int = 250_000) -> float:
        return round(self.rnd.uniform(low, high), 2)

    def td_for(self, fund: Fund, cycle: str) -> date:
        days, d = int(cycle.split("+")[1]), self.sd
        while days:
            d -= timedelta(days=1)
            if d.weekday() < 5 and d not in {h for h, _ in PUBLIC_HOLIDAYS_2026}:
                days -= 1
        return d

    def investor(self) -> tuple[str, str]:
        """(name as in P&R, name as the bank shows it: same words, different order)."""
        first, last = self.fake.first_name().upper(), self.fake.last_name().upper()
        middle = self.fake.first_name().upper()
        return f"{first} {middle} {last}", f"{last} {first} {middle}"

    def trade(self, side: str, dealer: Dealer, fund: Fund, net: float, scenario: str, expected: str, **kw) -> Trade:
        cycle = fund.red_cycle if side == "RED" else fund.sub_cycle
        t = Trade(side, self.next_tn, dealer, fund, self.td_for(fund, cycle), net, scenario, expected, **kw)
        t.sd = self.sd
        if not t.trans_type:
            t.trans_type, t.trans_type_desc = ("PW", "Redemption") if side == "RED" else ("ED", "Purchase")
        t.account_name = t.account_name or dealer.account_name
        t.units = round(net / self.rnd.uniform(0.9, 2.4), 3)
        self.next_tn += 1
        self.u.trades.append(t)
        return t

    def debit(self, amount: float, currency: str, bnf: str, as_of: date | None = None) -> str:
        as_of = as_of or self.sd
        ref = self.ref()
        text = (
            f"TED=NWS{self.rnd.randint(100000, 999999)}\nBBK=HARBOUR COMMERCIAL BANK LTD\n"
            f"BNF={bnf}\nORG={COMPANY.upper()}\nOGB=BANK OF EXAMPLE SINGAPORE"
        )
        self.u.movements.append(Movement(as_of, currency, "Detail Debits", amount, ref, text))
        return ref

    def credit(self, amount: float, currency: str, payer: str, obi: str, as_of: date | None = None) -> str:
        as_of = as_of or self.sd
        ref = self.ref()
        text = (
            f"/REF-{ref}\nTED=NWS{self.rnd.randint(100000, 999999)}\nSND=INCOMING TRANSFER\n"
            f"ORG={payer}\nOGB=HARBOUR COMMERCIAL BANK LTD\nOBI={obi}"
        )
        self.u.movements.append(Movement(as_of, currency, "Detail Credits", amount, ref, text))
        return ref

    # ---- scenarios -------------------------------------------------------------
    def build(self) -> Universe:
        D, F = DEALER, FUND

        # Redemptions -----------------------------------------------------------
        g = [
            self.trade(
                "RED",
                D["HLA0000001"],
                F["NWAE"],
                self.amount(),
                "Insurer, two trades paid in one debit",
                "Reconciled",
            )
            for _ in range(2)
        ]
        self.debit(round(sum(t.net for t in g), 2), "SGD", "HARBOURLINE LIFE ASSURANCE LTD 018989 SG")

        t = self.trade("RED", D["KFP0000001"], F["NWGB"], self.amount(), "Platform, USD fund", "Reconciled")
        self.debit(t.net, "USD", "KESTREL FUND PLATFORM PTE LTD")

        t = self.trade(
            "RED",
            D["MBN0000001"],
            F["NWTC"],
            self.amount(),
            "Amount found, payee name different",
            "Name Mismatch",
        )
        t.final_status, t.final_ref = (
            "Reconciled",
            self.debit(t.net, "SGD", "MERIDIAN TRUST SERVICES PTE LTD"),
        )

        t = self.trade("RED", D["SPB0000001"], F["NWIN"], self.amount(), "No debit for this amount", "Unmatched")
        t.final_status = "Debit Not Realized"

        t = self.trade("RED", D["PEL0000001"], F["NWAE"], self.amount(), "Dealer not in the mapping", "Unmatched")
        t.final_status, t.final_ref = "Reconciled", self.debit(t.net, "SGD", "PELICAN ADVISERS PTE LTD")

        name, bank_name = self.investor()
        t = self.trade(
            "RED",
            D["MBN0000009"],
            F["NWMM"],
            self.amount(2_000, 40_000),
            "Individual investor, same name in another order",
            "Reconciled",
            account_name=name,
            account_type="INDIVIDUAL",
        )
        self.debit(t.net, "SGD", f"{bank_name} 520123 SG")

        name, _ = self.investor()
        words = name.split()
        t = self.trade(
            "RED",
            D["MBN0000009"],
            F["NWIN"],
            self.amount(2_000, 40_000),
            "Individual investor, bank shows one word fewer",
            "Matched - Pending Review",
            account_name=name,
            account_type="INDIVIDUAL",
        )
        t.final_status, t.final_ref = (
            "Reconciled",
            self.debit(t.net, "SGD", f"{words[2]} {words[0]} 530456 SG"),
        )

        amount = self.amount()
        self.trade(
            "RED",
            D["HLA0000001"],
            F["NWAE"],
            amount,
            "Exchange out, paired with an exchange in",
            "Reconciled",
            trans_type="XO",
            trans_type_desc="Exchange Out",
        )

        # Subscriptions ---------------------------------------------------------
        self.trade(
            "SUB",
            D["HLA0000001"],
            F["NWTC"],
            amount,
            "Exchange in, paired with the exchange out",
            "Reconciled",
            trans_type="XI",
            trans_type_desc="Exchange In",
        )

        t = self.trade("SUB", D["HLA0000001"], F["NWAE"], self.amount(), "Insurer, one credit per trade", "Reconciled")
        self.credit(t.net, "SGD", "HARBOURLINE LIFE ASSURANCE", f"SUBSCRIPTION {t.fund.name.upper()}")

        g = [
            self.trade("SUB", D["KFP0000001"], F[c], self.amount(), "Platform, one credit for the day", "Reconciled")
            for c in ("NWAE", "NWTC", "NWIN")
        ]
        self.credit(round(sum(t.net for t in g), 2), "SGD", "KESTREL FUND PLATFORM", "SUBSCRIPTIONS SD 20 NOV")

        t = self.trade(
            "SUB", D["MBN0000001"], F["NWIN"], self.amount(), "Amount found, payer different", "Name Mismatch"
        )
        t.final_status = "Reconciled"
        t.final_ref = self.credit(t.net, "SGD", "MERIDIAN TRUST SERVICES", f"SUBSCRIPTION {t.fund.name.upper()}")

        t = self.trade("SUB", D["SPB0000001"], F["NWAE"], self.amount(), "No credit received", "Unmatched")
        t.final_status = "Credit Not Received"

        t = self.trade("SUB", D["ORS0000001"], F["NWTC"], self.amount(), "Dealer handled by hand", "Manual")
        t.final_status = "Reconciled"
        t.final_ref = self.credit(t.net, "SGD", "ORCHID SECURITIES", f"SUBSCRIPTION {t.fund.name.upper()}")

        t = self.trade("SUB", D["KFP0000001"], F["NWGB"], self.amount(), "Platform, USD fund", "Reconciled")
        self.credit(t.net, "USD", "KESTREL FUND PLATFORM", "SUBSCRIPTIONS SD 20 NOV")

        # Money that is not a subscription: the custodian's transfer for today's redemptions
        reds = sum(
            x.net for x in self.u.trades if x.side == "RED" and x.fund.currency == "SGD" and x.trans_type == "PW"
        )
        self.credit(round(reds, 2), "SGD", "DEMO CUSTODIAN BANK", COLLECTION_KEYWORD)

        # Advance payments in the previous Outstanding Report for later trades: they stay open
        for currency, amount, fund, dealer in (
            ("SGD", 25000.00, "NWAE", "HLA0000001"),
            ("USD", 8000.00, "NWGB", "KFP0000001"),
        ):
            self.u.advance_rows.append(
                {
                    "Currency": currency,
                    "Post Date": datetime(2026, 11, 12),
                    "Fund": fund,
                    "Transaction Nb": self.ref(),
                    "TD": datetime(2026, 11, 12),
                    "SD": datetime(2026, 12, 4),
                    "Amount": amount,
                    "Description": "Advance Payment",
                    "Comments": f"{DEALER[dealer].dealer_name} ({dealer})",
                }
            )
        return self.u

    def build_second_day(self) -> Universe:
        """SD 23 Nov: a short day after SD 20 Nov, for the previous day's final Outstanding Report (US-28)."""
        D, F = DEALER, FUND
        t = self.trade("RED", D["HLA0000001"], F["NWAE"], self.amount(), "Insurer, one debit", "Reconciled")
        self.debit(t.net, "SGD", "HARBOURLINE LIFE ASSURANCE LTD 018989 SG")
        t = self.trade(
            "RED",
            D["MBN0000001"],
            F["NWTC"],
            self.amount(),
            "Amount found, payee name different",
            "Name Mismatch",
        )
        t.final_status, t.final_ref = (
            "Reconciled",
            self.debit(t.net, "SGD", "MERIDIAN TRUST SERVICES PTE LTD"),
        )
        t = self.trade("SUB", D["HLA0000001"], F["NWAE"], self.amount(), "Insurer, one credit per trade", "Reconciled")
        self.credit(t.net, "SGD", "HARBOURLINE LIFE ASSURANCE", f"SUBSCRIPTION {t.fund.name.upper()}")
        g = [
            self.trade("SUB", D["KFP0000001"], F[c], self.amount(), "Platform, one credit for the day", "Reconciled")
            for c in ("NWAE", "NWIN")
        ]
        self.credit(round(sum(x.net for x in g), 2), "SGD", "KESTREL FUND PLATFORM", "SUBSCRIPTIONS SD 23 NOV")
        t = self.trade("SUB", D["SPB0000001"], F["NWTC"], self.amount(), "No credit received", "Unmatched")
        t.final_status = "Credit Not Received"
        reds = sum(x.net for x in self.u.trades if x.side == "RED" and x.fund.currency == "SGD")
        self.credit(round(reds, 2), "SGD", "DEMO CUSTODIAN BANK", COLLECTION_KEYWORD)
        return self.u


# --------------------------------------------------------------------------- writers
def _fixed(wb: Workbook) -> Workbook:
    wb.properties.creator = "demo data generator"
    wb.properties.created = FIXED_TIME
    wb.properties.modified = FIXED_TIME
    return wb


def _save(wb: Workbook, path: Path) -> None:
    """Save with fixed timestamps inside the .xlsx (a zip file), so two runs give identical bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    buffer = io.BytesIO()
    _fixed(wb).save(buffer)
    with zipfile.ZipFile(io.BytesIO(buffer.getvalue())) as src, zipfile.ZipFile(path, "w") as dst:
        for item in src.infolist():
            entry = zipfile.ZipInfo(item.filename, date_time=FIXED_TIME.timetuple()[:6])
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = item.external_attr
            data = src.read(item.filename)
            if item.filename == "docProps/core.xml":  # openpyxl stamps "modified" with the current time
                data = re.sub(
                    rb"(<dcterms:modified[^>]*>)[^<]*",
                    rb"\g<1>" + FIXED_TIME.strftime("%Y-%m-%dT%H:%M:%SZ").encode(),
                    data,
                )
            dst.writestr(entry, data)


PR_COLUMNS = [
    "Account #",
    "Dealer Account Number",
    "Account Name",
    "Tax Type",
    "CIF #",
    "National ID",
    "Dividend Option",
    "CPF Invt/SRS A/c No",
    "Registration Agent Code",
    "Account Type Desc",
    "Joint Owner Name",
    "Joint Owner National ID",
    "Dealer Code",
    "Dealer Name",
    "Rep Code",
    "Rep Name",
    "Transaction Process Date",
    "Trade Date",
    "Settlement Date",
    "Direct or Wire",
    "Trans Number",
    "Trans Type",
    "Trans Type Desc",
    "Fund",
    "Fund Name",
    "Class",
    "Class Name",
    "Currency",
    "ISIN",
    "Gross Amount",
    "Dealer %",
    "Dealer $",
    "Promoter %",
    "Promoter $",
    "Redemption Fee %",
    "Redemption Fee Amount",
    "Market Value",
    "Net Amount",
    "Units",
    "Price",
    "Transaction Comment",
    "Reversal Code Description",
]


def _pr_values(t: Trade, n: int) -> list:
    iso = lambda d: d.isoformat()  # noqa: E731
    return [
        700000 + n,
        t.dealer.key,
        t.account_name,
        t.tax_type,
        900000 + n,
        f"DEMO{n:05d}X",
        "ReInvestment",
        getattr(t, "cpf_account", ""),
        getattr(t, "agent", ""),
        t.account_type,
        "",
        "",
        t.dealer.code,
        t.dealer.dealer_name,
        "0000",
        "HOUSE REP",
        iso(t.td),
        iso(t.td),
        iso(t.sd),
        "Wire",
        t.trans_number,
        t.trans_type,
        t.trans_type_desc,
        t.fund.code,
        t.fund.name,
        "A",
        f"{t.fund.currency} Class",
        t.fund.currency,
        t.fund.isin,
        t.net,
        "0.00 %",
        0,
        "0.00 %",
        0,
        "0.00 %",
        0,
        t.net,
        t.net,
        t.units,
        round(t.net / t.units, 4) if t.units else 0,
        "",
        "",
    ]


def write_pr(u: Universe, path: Path) -> None:
    wb = Workbook()
    sub = wb.active
    sub.title = "Subscription"
    sub.append(["Subscription Details"])
    sub.append(["BANK_STATEMENT BANK REFERENCE", "Remarks (Net amount)", "Status"] + PR_COLUMNS)
    red = wb.create_sheet("Redemption")
    red.append(["Redemption Details"])
    red.append(["Custody", None, None, "Bank Statement"])
    red.append(
        [
            "CUSTODY BANK REFERENCE",
            "Remarks (Gross amount)",
            "Status",
            "BANK_STATEMENT BANK REFERENCE",
            "Remarks (Net amount)",
            "Status",
        ]
        + PR_COLUMNS
    )
    for n, t in enumerate(u.trades, 1):
        if t.side == "SUB":
            sub.append([None, None, None] + _pr_values(t, n))
        else:
            red.append([None] * 6 + _pr_values(t, n))
    _save(wb, path)


BANK_STATEMENT_COLUMNS = [
    "As of Date",
    "Currency",
    "Bank ID Type",
    "Bank ID",
    "Bank ID Description",
    "Account Number",
    "Account Name",
    "Row Type",
    "Data Type",
    "BAI Code",
    "BAI Code Description",
    "Amount",
    "Value Date",
    "Customer Reference",
    "Bank Reference",
    "0 Day",
    "1 Day Float",
    "2+ Day Float",
    "Item Count",
    "Text",
]


def write_bank_statement(
    movements: list[Movement],
    path: Path,
    last_day: date,
    balances: dict[tuple[date, str], tuple[float, float]],
) -> None:
    """The bank report as downloaded the morning after `last_day`. Summary lines per day: opening (BAI 10)
    and closing ledger (BAI 15); the close compares the Outstanding Report with the closing ledger."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Bank Statement"
    ws.append(["Previous Day All Data Summary and Detail with Text Report"])
    ws.append([])
    ws.append(["Company : ", "Demo Trustee Ltd"])
    ws.append(["Requestor : ", "DEMO USER"])
    ws.append(["Run Date : ", f"{last_day + timedelta(days=1):%d-%b-%Y} 09:00:00 SGT"])
    ws.append(BANK_STATEMENT_COLUMNS)
    shown = [m for m in movements if m.as_of <= last_day]
    days = sorted({m.as_of for m in shown} | {d for d, _ in balances if d <= last_day}, reverse=True)
    for day in days:
        for cur in ("SGD", "USD"):
            base = [
                f"{day:%d-%b-%Y}",
                cur,
                "SWIFT",
                "EXAMSGSG",
                "BANK OF EXAMPLE SINGAPORE",
                int(ACCOUNTS[cur]),
                f"{COMPANY.upper()} COLLECTION",
            ]
            opening, closing = balances.get((day, cur), (0.0, 0.0))
            for code, label, value in ((10, "Opening Ledger", opening), (15, "Closing Ledger", closing)):
                ws.append(base + ["Data", "Summary", code, label, value] + [None] * 7)
            for m in [m for m in shown if m.as_of == day and m.currency == cur]:
                bai, desc = (
                    (195, "Incoming Money Transfer") if m.kind == "Detail Credits" else (495, "Outgoing Money Transfer")
                )
                ws.append(
                    base
                    + [
                        "Data",
                        m.kind,
                        bai,
                        desc,
                        m.amount,
                        f"{day:%d-%b-%Y}",
                        "NONREF",
                        m.bank_ref,
                        None,
                        None,
                        None,
                        None,
                        m.text,
                    ]
                )
    _save(wb, path)


def write_mapping(
    path: Path,
    dealers: list | None = None,
    agent_rules: tuple = (),
    breakdown_dealers: tuple = (),
    breakdown_fund_names: tuple = (),
) -> None:
    """The Dealer Mapping workbook. The scenario data uses this module's dealers; the month generator passes
    its own dealers and the rows of the new modules' sheets."""
    wb = Workbook()
    readme = wb.active
    readme.title = "README"
    readme.append(["Dealer Mapping (demo data)"])
    readme.append(["Fictitious dealers and keywords for the demo and the automated tests."])

    master = wb.create_sheet("Dealer_Master")
    master.append(
        [
            "Key Type",
            "Key",
            "Dealer Code",
            "Dealer Name (P&R)",
            "Account Name (P&R)",
            "Category",
            "Active",
            "Seen in Red",
            "Seen in Sub",
            "Has Red Keyword",
            "Review",
            "Notes",
        ]
    )
    red = wb.create_sheet("Red_Name_Rules")
    red.append(
        [
            "Key Type",
            "Key",
            "Check Field",
            "Keyword",
            "Match Type",
            "Example in Bank Statement (most frequent)",
            "Hits in Bank Statement (30d)",
            "Last Seen",
            "Review",
            "Notes",
        ]
    )
    sub = wb.create_sheet("Sub_Payment_Rules")
    sub.append(
        [
            "Key Type",
            "Key",
            "Currency",
            "Handling",
            "Payer Keyword (ORG)",
            "Check ISIN",
            "Check QTY (Units)",
            "Check Account #",
            "Check Fund Name",
            "Check Fund Code",
            "TD in Text (format)",
            "Group By",
            "Expected Arrival",
            "Review",
            "Notes",
            "Source",
        ]
    )
    for d in DEALERS if dealers is None else dealers:
        if not d.in_mapping or d.red_keyword is None and d.sub_payer is None:
            continue
        master.append(
            [
                "Dealer Account",
                d.key,
                d.code,
                d.dealer_name,
                d.account_name,
                d.category,
                "Y",
                "Y",
                "Y",
                "Y",
                None,
                None,
            ]
        )
        if d.red_keyword is not None:
            red.append(["Dealer Account", d.key, "BNF", d.red_keyword, "Contains"] + [None] * 5)
        sub.append(
            [
                "Dealer Account",
                d.key,
                None,
                d.sub_handling,
                d.sub_payer,
                "N",
                "N",
                "N",
                "N",
                "N",
                None,
                d.group_by if d.sub_handling == "Auto" else None,
                d.arrival if d.sub_handling == "Auto" else None,
                None,
                None,
                "demo",
            ]
        )
    abbrev = wb.create_sheet("Sub_Fund_Abbrev")
    abbrev.append(["Abbreviation in Bank Statement", "Means", "Notes"])
    abbrev.append(["EQ", "EQUITY", "demo"])
    abbrev.append(["TECH", "TECHNOLOGY", "demo"])
    for name, header, rows in (
        (
            "Agent_Payer_Rules",
            ["Agent Code", "Payer Keyword (ORG)", "OGB Keyword", "OBI Keyword", "Notes"],
            agent_rules,
        ),
        (
            "Breakdown_Dealers",
            ["Dealer", "Dealer Account", "Payment Method", "Payer Keyword (ORG)", "OGB Keyword", "Notes"],
            breakdown_dealers,
        ),
        ("Breakdown_Fund_Names", ["Name in Breakdown", "Fund Code", "Notes"], breakdown_fund_names),
    ):
        ws = wb.create_sheet(name)
        ws.append(header)
        for row in rows:
            ws.append(list(row))
    wb.create_sheet("Change_Log").append(["Date", "Changed By", "Key", "Change Type", "Old", "New", "Reason / Status"])
    _save(wb, path)


def write_fund_matrix(path: Path, funds: list | None = None) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Fund Matrix"
    ws.append(["Environment Code: DEMO"])
    ws.append(["Registry", "Demo"])
    # "Platform A Fund Code" is the column name the engine's reader looks for (registry export format)
    ws.append(
        [
            "Umbrella Name",
            "Fund Name",
            "Class Name",
            "Platform A Fund Code",
            "Class Code",
            "Base Currency",
            "Class Currency",
            "Domicile",
            "Dealing Day",
            "Settlement - Subs",
            "Settlement - Reds",
            "ISIN",
        ]
    )
    for f in FUNDS if funds is None else funds:
        ws.append(
            [
                COMPANY,
                f.name,
                f"{f.currency} Class",
                f.code,
                "A",
                f.currency,
                f.currency,
                "Singapore",
                "Daily",
                f.sub_cycle,
                f.red_cycle,
                f.isin,
            ]
        )
    _save(wb, path)


def write_holidays(path: Path, fund_holidays: tuple = (("NWGB", date(2026, 11, 26)),)) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Holiday_List"
    ws.append(["Fund Code", "Holiday Date", "Weekday", "Type"])
    for day, name in PUBLIC_HOLIDAYS_2026:
        ws.append([None, day, f"{day:%A}", f"Public Holiday – {name}"])
    for fund, day in fund_holidays:
        ws.append([fund, day, f"{day:%A}", "Fund holiday (demo)"])
    _save(wb, path)


OS_HEADER = [
    "Post Date",
    "Fund",
    "Transaction Nb",
    "TD",
    "SD",
    "Amount",
    "Type",
    "Description",
    "Comments",
    "Age",
    "Error",
    "Name Error",
    "Action",
]


def write_outstanding(u: Universe, path: Path) -> None:
    wb = Workbook()
    wb.remove(wb.active)
    for cur in ("SGD", "USD"):
        balance = round(sum(r["Amount"] for r in u.advance_rows if r["Currency"] == cur), 2)
        ws = wb.create_sheet(f"({cur}) {ACCOUNTS[cur]}")
        ws.append([f"{COMPANY.upper()} / RECONCILIATION"])
        ws.append(["Bank of Example Singapore (Bank Statement)"])
        ws.append([f"Collection account: {ACCOUNTS[cur]} {cur}"])
        ws.append([])
        ws.append([f"Opening Balance ({cur}): {balance:,.2f}"])
        ws.append([f"Closing Balance ({cur}): {balance:,.2f}"])
        ws.append(["Reconciliation performed by: ", "Alex Tan"])
        ws.append(["Reconciliation checked by: ", "Bella Lim"])
        ws.append([f"Statement Date : {PREV_DAY:%d-%b-%Y}"])
        ws.append([])
        ws.append(["Credits not received - Description"])
        ws.append(OS_HEADER)
        ws.append([None] * 5 + [0, None, None, None, None, None, None, None])
        ws.append(["Sub Total", None, None, None, None, 0])
        ws.append([])
        ws.append(["Debits not realized - Description"])
        ws.append(OS_HEADER)
        total = 0.0
        for row in [r for r in u.advance_rows if r["Currency"] == cur]:
            ws.append(
                [
                    row["Post Date"],
                    row["Fund"],
                    row["Transaction Nb"],
                    row["TD"],
                    row["SD"],
                    row["Amount"],
                    "Advance",
                    row["Description"],
                    row["Comments"],
                    None,
                    None,
                    None,
                    None,
                ]
            )
            total += row["Amount"]
        ws.append(["Sub Total", None, None, None, None, round(total, 2)])
    _save(wb, path)


def write_config(out: Path, engine_dir: Path) -> Path:
    rel = Path(os.path.relpath(out, engine_dir)).as_posix()
    inputs = f"{rel}/inputs"
    text = f"""# Engine configuration for the demo data (generated by scripts/generate_demo_data.py)
# Run from the engine folder:  python run_recon.py {SD:%Y-%m-%d} --config {rel}/engine.ini --no-db

[paths]
pr_folder = {inputs}/Payment and Reconciliation
pr_filename = Payment and Reconciliation Record - SD {{sd}}.xlsx
bank_statement_file = {inputs}/Bank Statement/Bank Statement Report.xlsx
mapping_file = {inputs}/Dealer Mapping.xlsx
fund_matrix_file = {inputs}/Fund Matrix.xlsx
outstanding_folder = {inputs}/Outstanding Reporting
fund_holiday_files = {inputs}/Fund Holiday 2026.xlsx
output_folder = {rel}/output

[fund_matrix]
sheets = Fund Matrix

[new_modules]
tee_folder = {inputs}/Transaction Extract Extended
listing_folder = {inputs}/Agent Bank Listing
rejection_folder = {inputs}/Failed Trades Report
platform_a_folder = {inputs}/Payment Breakdown/Platform A
platform_b_folder = {inputs}/Payment Breakdown/Platform B
new_mapping_file = {inputs}/Dealer Mapping.xlsx
database = {rel}/.state/recon.db
cache_folder = {rel}/.state/cache

[closing]
broker_fee_folder = {inputs}/Broker Fee Accumulation
manager_payee = {MANAGER}

[bank_statement]
collection_keyword = {COLLECTION_KEYWORD}
"""
    path = out / "engine.ini"
    path.write_text(text, encoding="utf-8")
    return path


def _scenario_rows(u: Universe) -> list[dict]:
    rows = []
    for t in u.trades:
        row = {
            "side": t.side,
            "trans_number": t.trans_number,
            "dealer": t.dealer.key,
            "fund": t.fund.code,
            "net": t.net,
            "scenario": t.scenario,
            "expected_status": t.expected,
        }
        if t.final_status:
            row["final_status"] = t.final_status
            row["final_remarks"] = t.final_ref
        rows.append(row)
    return rows


def write_scenarios(day1: Universe, day2: Universe, path: Path) -> None:
    data = {
        "sd": SD.isoformat(),
        "trades": _scenario_rows(day1),
        "second_day": {"sd": SD2.isoformat(), "folder": SECOND_DAY_FOLDER, "trades": _scenario_rows(day2)},
    }
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _pr_name(sd: date) -> str:
    return f"Payment and Reconciliation Record - SD {sd:%d %b %Y}.xlsx"


def _engine_finals(result: Path, u: Universe):
    """The final status of every trade, as the web gives it: the program's when it is final, otherwise the
    final the scenario's money story calls for (what the maker picks in the demo)."""
    from app.engine_adapter import final_pnr
    from app.engine_adapter.result_workbook import read_result_workbook

    story = {(t.side, str(t.trans_number)): t for t in u.trades}
    writes: final_pnr.Writes = {"Redemption": {}, "Subscription": {}}
    for r in read_result_workbook(result).trades:
        t = story[(r.side, r.trans_number)]
        if t.final_status:
            final = (t.final_status, t.final_ref)
        else:
            if not r.pr_status:
                raise SystemExit(f"{r.side} {r.trans_number} has no program final")
            final = (r.pr_status, r.remarks or "")
        writes["Redemption" if r.side == "RED" else "Subscription"][r.pr_row] = final
    return writes


def _close_totals(ini: Path, sd: date, u: Universe, pnr_folder: Path, sources: list[Path]) -> tuple[dict, Path]:
    """Run matching and the close on a copy of the inputs with every trade final; return the draft's
    SGD / USD totals (what the Bank Statement closing ledger must be for the close to balance) and the draft."""
    import configparser
    import shutil

    from app.engine_adapter import final_pnr, outstanding_file, runner

    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    parser.read(ini, encoding="utf-8")
    pnr_folder.mkdir(parents=True, exist_ok=True)
    for source in sources:
        shutil.copy2(source, pnr_folder / source.name)
    parser.set("paths", "pr_folder", str(pnr_folder))
    with ini.open("w", encoding="utf-8") as handle:
        parser.write(handle)
    result = runner.run_matching(sd, ini)
    target = pnr_folder / _pr_name(sd)
    final_pnr.write_final_pnr(target, target, _engine_finals(result, u))
    _, draft = runner.run_close(sd, ini)
    totals = outstanding_file.read(draft).totals()
    return {c: float(v) for c, v in totals.items()}, draft


def build(out: Path = DEFAULT_OUT, seed: int = 2026, engine_dir: Path = ENGINE_DIR) -> Path:
    """Write both demo days. The Bank Statement closing ledgers are set so that each day's close balances when the
    trades get the finals of their story: the engine is run once on a copy to work them out."""
    import shutil
    import tempfile

    out = Path(out).resolve()
    day1 = Builder(seed).build()
    day2 = Builder(seed + 1, sd=SD2, first_tn=3200001).build_second_day()
    inputs, second = out / "inputs", out / SECOND_DAY_FOLDER
    pnr1 = inputs / "Payment and Reconciliation" / _pr_name(SD)
    pnr2 = second / _pr_name(SD2)
    write_pr(day1, pnr1)
    write_pr(day2, pnr2)
    write_mapping(inputs / "Dealer Mapping.xlsx")
    write_fund_matrix(inputs / "Fund Matrix.xlsx")
    write_holidays(inputs / "Fund Holiday 2026.xlsx")
    write_outstanding(day1, inputs / "Outstanding Reporting" / f"{OUTSTANDING_PREFIX}{PREV_DAY:%d%m%Y}.xlsx")
    for folder in (
        "Transaction Extract Extended",
        "Agent Bank Listing",
        "Failed Trades Report",
        "Payment Breakdown/Platform A",
        "Payment Breakdown/Platform B",
        "Broker Fee Accumulation",
    ):
        (inputs / folder).mkdir(parents=True, exist_ok=True)
        (inputs / folder / ".gitkeep").touch()
    write_scenarios(day1, day2, out / "scenarios.json")
    write_config(out, engine_dir)

    movements = day1.movements + day2.movements
    start = {c: round(sum(r["Amount"] for r in day1.advance_rows if r["Currency"] == c), 2) for c in ("SGD", "USD")}
    balances = {(PREV_DAY, c): (start[c], start[c]) for c in start}
    balances.update({(SD, c): (start[c], start[c]) for c in start})
    bank_statement1, bank_statement2 = (
        inputs / "Bank Statement" / "Bank Statement Report.xlsx",
        second / "Bank Statement Report.xlsx",
    )
    write_bank_statement(movements, bank_statement1, SD, balances)
    write_bank_statement(movements, bank_statement2, SD2, balances)

    from app.engine_adapter import runner

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        ini1 = runner.write_config(out / "engine.ini", work / "day1")
        totals1, draft1 = _close_totals(ini1, SD, day1, work / "day1" / "pnr", [pnr1])
        balances.update({(SD, c): (start[c], round(totals1[c], 2)) for c in start})
        os2 = work / "day2" / "outstanding"
        os2.mkdir(parents=True)
        shutil.copy2(draft1, os2 / f"{OUTSTANDING_PREFIX}{SD:%d%m%Y}.xlsx")
        ini2 = runner.write_config(out / "engine.ini", work / "day2")
        text = ini2.read_text(encoding="utf-8")
        text = text.replace(str(bank_statement1), str(bank_statement2)).replace(
            str(inputs / "Outstanding Reporting"), str(os2)
        )
        ini2.write_text(text, encoding="utf-8")
        filled1 = work / "day1" / "pnr" / _pr_name(SD)
        totals2, _ = _close_totals(ini2, SD2, day2, work / "day2" / "pnr", [filled1, pnr2])
        for c in start:
            balances[(SD2, c)] = (round(totals1[c], 2), round(totals2[c], 2))
    write_bank_statement(movements, bank_statement1, SD, balances)
    write_bank_statement(movements, bank_statement2, SD2, balances)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()
    out = build(args.out, args.seed)
    print(f"Demo data written to {out}")


if __name__ == "__main__":
    main()
