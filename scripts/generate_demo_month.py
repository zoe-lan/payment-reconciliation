"""
Generate one month of fictitious daily input files for the demo (demo_data/month/).

Every working day of November 2026 gets about 500–700 trades in the same layouts as the real inputs, so the
web system can be shown with a month of history: matching, late payments, the close and the Outstanding Report
of each day. Every trade ends in one of the four final statuses of the P&R record:

  * Reconciled           everything paid on its SD (most trades)
  * Credit Not Received  CPF/SRS purchases in a T+2 fund: the agent bank pays on TD + 3, a day after the SD,
                         or a few days later still; the close recognises the money as a late payment
  * Rejected             CPF/SRS purchases the agent bank rejects (rejection advice and a reversal in the
                         transaction extract); the refund comes back in the fund's collection transfer
  * Debit Not Realized   redemptions of individual investors held back while bank details are checked; the
                         maker records the final, and the payment goes out a few working days later

Each day's bank closing balance is worked out from the same story: it equals the Outstanding Report the close
writes (a float plus the items still open), so every close balances to 0.00. manifest.json lists the files of
each day and the maker's decisions (the Debit Not Realized trades); `flask load-demo` takes the system through
the month with them. Output is deterministic for a seed.

    python scripts/generate_demo_month.py                  # writes demo_data/month/
    python scripts/generate_demo_month.py --out /tmp/month --seed 7
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # run as a script
    sys.path.insert(0, str(ROOT))

from scripts.generate_demo_data import (  # noqa: E402
    ACCOUNTS,
    COLLECTION_KEYWORD,
    COMPANY,
    MANAGER,
    OS_HEADER,
    OUTSTANDING_PREFIX,
    PUBLIC_HOLIDAYS_2026,
    Dealer,
    Fund,
    Movement,
    _save,
    write_bank_statement,
    write_fund_matrix,
    write_holidays,
    write_mapping,
    write_pr,
)

DEFAULT_OUT = ROOT / "demo_data" / "month"
FIRST_SD = date(2026, 11, 2)
LAST_SD = date(2026, 11, 30)
HOLIDAYS = {d for d, _ in PUBLIC_HOLIDAYS_2026}
SNAPSHOT_TIME = "041500"  # the transaction extract is exported every morning at 04:15
TEE_WINDOW = 12  # working days of trade dates in each extract snapshot
FLOAT = {"SGD": 500_000.00, "USD": 100_000.00}  # standing float in the collection account
CUSTODY = "DEMO CUSTODIAN BANK - NORTHWIND FUNDS CUSTODY"

FUNDS = [
    Fund("NWAE", "Northwind Asia Equity Fund", "SGD", "T+3", "T+3", "SGDEMO000011"),
    Fund("NWTC", "Northwind Global Technology Fund", "SGD", "T+3", "T+3", "SGDEMO000029"),
    Fund("NWSD", "Northwind Singapore Dividend Fund", "SGD", "T+3", "T+3", "SGDEMO000060"),
    Fund("NWES", "Northwind Global Sustainable Leaders Fund", "SGD", "T+3", "T+3", "SGDEMO000078"),
    Fund("NWIN", "Northwind Income Fund", "SGD", "T+2", "T+2", "SGDEMO000037"),
    Fund("NWMM", "Northwind Money Market Fund", "SGD", "T+1", "T+1", "SGDEMO000045"),
    Fund("NWGB", "Northwind Global Bond Fund", "USD", "T+2", "T+2", "SGDEMO000052"),
    Fund("NWUE", "Northwind US Equity Fund", "USD", "T+3", "T+3", "SGDEMO000086"),
]
FUND = {f.code: f for f in FUNDS}
CPF_FUNDS = ["NWAE", "NWTC", "NWSD", "NWES"]  # T+3 funds CPF/SRS investors buy; NWIN is the T+2 one
CPF_DEALER_KEYS = ["MBN0000001", "DMN0000001", "SPB0000001", "CBP0000001", "WFC0000001"]  # distributors


def _dealer(key, code, name, account_name, category, keyword, group_by="Single") -> Dealer:
    return Dealer(key, code, name, account_name, category, keyword, keyword, group_by=group_by)


# Dealers paid on SD, one bank payment per trade ("Single") or per day ("SD")
REGULAR = [
    _dealer(
        "HLA0000001",
        "HLA",
        "HARBOURLINE LIFE A/C POLICY",
        "HARBOURLINE LIFE ASSURANCE LTD - INVESTMENT OPS",
        "Insurer",
        "HARBOURLINE LIFE ASSURANCE",
    ),
    _dealer(
        "QFA0000001",
        "QFA",
        "QUILLFEATHER ASSURANCE",
        "QUILLFEATHER ASSURANCE LTD - UNIT LINKED",
        "Insurer",
        "QUILLFEATHER ASSURANCE",
    ),
    _dealer(
        "IVC0000001",
        "IVC",
        "IVORYCREST LIFE",
        "IVORYCREST LIFE INSURANCE LTD - POLICYHOLDERS",
        "Insurer",
        "IVORYCREST LIFE",
    ),
    _dealer(
        "MBN0000001",
        "MBN",
        "MERIDIAN BANK NOMINEES",
        "MERIDIAN BANK NOMINEES PTE LTD - CUSTODY",
        "Bank nominee",
        "MERIDIAN BANK NOMINEES",
    ),
    _dealer(
        "DMN0000001",
        "DMN",
        "DRIFTMERE NOMINEES",
        "DRIFTMERE NOMINEES PTE LTD - CLIENTS",
        "Bank nominee",
        "DRIFTMERE NOMINEES",
    ),
    _dealer(
        "SPB0000001",
        "SPB",
        "SILVERBAY PRIVATE BANK",
        "SILVERBAY PRIVATE BANK LTD - DISCRETIONARY",
        "Private bank",
        "SILVERBAY PRIVATE BANK",
    ),
    _dealer(
        "CBP0000001",
        "CBP",
        "CORALBAY PRIVATE BANK",
        "CORALBAY PRIVATE BANK LTD - ADVISORY",
        "Private bank",
        "CORALBAY PRIVATE BANK",
    ),
    _dealer(
        "ELS0000001",
        "ELS",
        "ELMSTONE SECURITIES",
        "ELMSTONE SECURITIES PTE LTD - HOUSE",
        "Broker",
        "ELMSTONE SECURITIES",
    ),
    _dealer(
        "WFC0000001",
        "WFC",
        "WRENFIELD CAPITAL",
        "WRENFIELD CAPITAL PTE LTD - WEALTH CLIENTS",
        "Wealth manager",
        "WRENFIELD CAPITAL",
    ),
    _dealer(
        "TCN0000001",
        "TCN",
        "TIDEWELL CUSTODY NOMINEES",
        "TIDEWELL CUSTODY NOMINEES PTE LTD",
        "Custodian",
        "TIDEWELL CUSTODY NOMINEES",
    ),
    _dealer(
        "KFP0000001",
        "KFP",
        "KESTREL FUND PLATFORM",
        "KESTREL FUND PLATFORM PTE LTD - CLIENTS A/C",
        "Platform",
        "KESTREL FUND PLATFORM",
        "SD",
    ),
    _dealer(
        "LWP0000001",
        "LWP",
        "LARKSPUR WEALTH PLATFORM",
        "LARKSPUR WEALTH PLATFORM PTE LTD - NOMINEES",
        "Platform",
        "LARKSPUR WEALTH PLATFORM",
        "SD",
    ),
    _dealer(
        "HIP0000001",
        "HIP",
        "HAVENMOOR INVESTMENT PLATFORM",
        "HAVENMOOR INVESTMENT PLATFORM PTE LTD - CLIENTS",
        "Platform",
        "HAVENMOOR INVESTMENT PLATFORM",
        "SD",
    ),
]
CPF_DEALERS = [d for d in REGULAR if d.key in CPF_DEALER_KEYS]  # the bank's distributor sells; the agent bank pays
# Weight of each regular dealer in the day's subscriptions / redemptions, and its amount range
WEIGHT = {
    "Insurer": 5,
    "Bank nominee": 4,
    "Private bank": 2,
    "Broker": 3,
    "Wealth manager": 2,
    "Custodian": 2,
}
WEIGHT_PLATFORM = 9
AMOUNTS = {
    "Insurer": (5_000, 300_000),
    "Bank nominee": (10_000, 450_000),
    "Private bank": (50_000, 1_200_000),
    "Broker": (5_000, 150_000),
    "Wealth manager": (20_000, 600_000),
    "Custodian": (25_000, 800_000),
    "Platform": (1_000, 80_000),
    "Breakdown": (500, 60_000),
    "CPF": (1_000, 60_000),
    "Individual": (2_000, 90_000),
}

# Dealers whose payments come with a breakdown (the engine's Platform A and Platform B modules)
PLATFORM_A = "NIMBUS FUND SUPERMARKET"
PLATFORM_B = "PEREGRINE SECURITIES"
BREAKDOWN = {
    "NFS0000003": Dealer(
        "NFS0000003",
        "NFS",
        PLATFORM_A,
        f"{PLATFORM_A} PTE LTD - NON-CASH A/C",
        "Platform",
        PLATFORM_A,
        PLATFORM_A,
        sub_handling="Manual - Breakdown Dealer",
    ),
    "NFS0000004": Dealer(
        "NFS0000004",
        "NFS",
        PLATFORM_A,
        f"{PLATFORM_A} PTE LTD - CASH A/C",
        "Platform",
        PLATFORM_A,
        PLATFORM_A,
        sub_handling="Manual - Breakdown Dealer",
    ),
    "PGS0000002": Dealer(
        "PGS0000002",
        "PGS",
        PLATFORM_B,
        f"{PLATFORM_B} PTE LTD - CLIENTS TRUST A/C",
        "Platform",
        PLATFORM_B,
        PLATFORM_B,
        sub_handling="Manual - Breakdown Dealer",
    ),
}
# Breakdown dealer names the engine's readers use (they become the Dealer column of Breakdown_Dealers)
ENGINE_PLATFORM = {"NFS": "Platform A", "PGS": "Platform B"}
PLATFORM_A_METHOD = {"NFS0000003": "Non-Cash", "NFS0000004": "Cash"}
PLATFORM_A_NAMES = {  # Platform A's own short fund names (Breakdown_Fund_Names maps them)
    "NWAE": "NW Asia Equity A SGD",
    "NWTC": "NW Global Tech A SGD",
    "NWSD": "NW SG Dividend A SGD",
    "NWES": "NW Sustainable Leaders A SGD",
    "NWIN": "NW Income A SGD",
    "NWMM": "NW Money Mkt A SGD",
    "NWGB": "NW Global Bond A USD",
    "NWUE": "NW US Equity A USD",
}

# CPF/SRS agent banks: the engine's agent codes; the payer texts are fictitious
AGENT_BANKS = {"ALD": "ALDER BANK", "BRCH": "BIRCH BANK", "CDR": "CEDAR BANK"}
AGENT_CODES = [f"{bank}{scheme}" for bank in AGENT_BANKS for scheme in ("OA", "SRS")]
REJECTION_REASONS = [
    "Insufficient funds in CPF investment account",
    "Investment account closed",
    "Investment limit exceeded",
    "Name does not match bank records",
]
DNR_REASONS = [
    "Awaiting updated bank account details from the investor",
    "Bank details being verified with the investor",
    "Payment on hold pending the investor's KYC refresh",
    "Returned by the beneficiary bank - new account details requested",
]
DIRECT = Dealer("", "", "", "", "Direct", None, None)
# Investors' names come from fixed lists, so the files do not change with the version of a name library
FIRST_NAMES = [
    "ADRIAN",
    "ALICIA",
    "AMANDA",
    "ANDREW",
    "ANGELA",
    "BENJAMIN",
    "BRANDON",
    "CAROL",
    "CATHERINE",
    "CHLOE",
    "CHRISTOPHER",
    "CLARA",
    "DANIEL",
    "DAVID",
    "DEBORAH",
    "DIANA",
    "EDWARD",
    "ELAINE",
    "ELIZABETH",
    "EMILY",
    "ERIC",
    "FIONA",
    "GABRIEL",
    "GRACE",
    "HANNAH",
    "HELEN",
    "IAN",
    "IRENE",
    "ISAAC",
    "JACOB",
    "JANET",
    "JASON",
    "JESSICA",
    "JONATHAN",
    "JOSHUA",
    "JULIA",
    "KAREN",
    "KENNETH",
    "KEVIN",
    "LAURA",
    "LEONARD",
    "LUCAS",
    "MARCUS",
    "MARGARET",
    "MARTIN",
    "MELISSA",
    "MICHELLE",
    "NATALIE",
    "NICHOLAS",
    "OLIVIA",
    "PATRICK",
    "RACHEL",
    "RAYMOND",
    "REBECCA",
    "SAMUEL",
    "SARAH",
    "SIMON",
    "SOPHIA",
    "STEPHEN",
    "TERESA",
    "THOMAS",
    "VICTORIA",
    "VINCENT",
    "WILLIAM",
]
LAST_NAMES = [
    "ABBOTT",
    "ALLEN",
    "BAKER",
    "BARNES",
    "BELL",
    "BROOKS",
    "CARTER",
    "CHANDLER",
    "CHEN",
    "CLARKE",
    "COLLINS",
    "COOPER",
    "DAVIES",
    "DIXON",
    "EDWARDS",
    "ELLIS",
    "EVANS",
    "FISHER",
    "FOSTER",
    "GOH",
    "GRAHAM",
    "GREEN",
    "HALL",
    "HARRIS",
    "HUGHES",
    "HUNT",
    "JAMES",
    "KAUR",
    "KHOO",
    "KNIGHT",
    "KUMAR",
    "LAMBERT",
    "LEE",
    "LIM",
    "LOW",
    "MARSHALL",
    "MASON",
    "MENON",
    "MORGAN",
    "MURPHY",
    "NAIR",
    "NG",
    "OWEN",
    "PARKER",
    "PEREIRA",
    "PRICE",
    "RAHMAN",
    "REID",
    "ROBERTS",
    "SHAW",
    "SIM",
    "SINGH",
    "TAN",
    "TAY",
    "TEO",
    "TURNER",
    "WALKER",
    "WARD",
    "WONG",
    "YEO",
    "YOUNG",
]


# --------------------------------------------------------------------------- calendar
def is_working(d: date) -> bool:
    return d.weekday() < 5 and d not in HOLIDAYS


def add_wd(d: date, n: int) -> date:
    step = 1 if n >= 0 else -1
    while n:
        d += timedelta(days=step)
        if is_working(d):
            n -= step
    return d


def working_days(first: date, last: date) -> list[date]:
    days, d = [], first
    while d <= last:
        if is_working(d):
            days.append(d)
        d += timedelta(days=1)
    return days


def cycle_days(cycle: str) -> int:
    return int(cycle.split("+")[1])


# --------------------------------------------------------------------------- the story
@dataclass
class Trade:
    side: str  # "RED" / "SUB"
    trans_number: int
    dealer: Dealer
    fund: Fund
    td: date
    sd: date
    net: float
    account_name: str
    account_type: str = "CORPORATE"
    tax_type: str = "Cash"
    trans_type: str = ""
    trans_type_desc: str = ""
    units: float = 0.0
    agent: str = ""
    cpf_account: str = ""
    outcome: str = "Reconciled"  # Reconciled / Credit Not Received / Rejected / Debit Not Realized
    paid_on: date | None = None  # Credit Not Received / Debit Not Realized: the day the money moves
    reversed_on: date | None = None  # Rejected: the reversal in the extract
    refund_on: date | None = None  # Rejected: the refund in the fund's collection transfer
    note: str = ""  # Rejected: rejection reason; Debit Not Realized: why the payment is held
    payee: str = ""  # individual investor: the name as the bank shows it


@dataclass
class Listing:
    code: str
    td: date
    trades: list[Trade]
    pays_on: date  # the agent bank's payment (TD + 3, or later for a late listing)

    @property
    def bank(self) -> str:
        return self.code.removesuffix("OA").removesuffix("SRS")

    @property
    def scheme(self) -> str:
        return "OA" if self.code.endswith("OA") else "SRS"


@dataclass
class Month:
    trades: list[Trade] = field(default_factory=list)
    listings: list[Listing] = field(default_factory=list)
    movements: list[Movement] = field(default_factory=list)


class Story:
    def __init__(self, seed: int):
        self.rnd = random.Random(seed)
        self.names = random.Random(seed + 1)  # own stream: names never shift amounts or dates
        self.next_tn = 3_100_001
        self.m = Month()
        self.amounts: dict[tuple[date, str], set[float]] = defaultdict(set)
        self.refs: set[str] = set()

    # ---- helpers ---------------------------------------------------------------
    def ref(self) -> str:
        """A bank reference in the bank's format: seven digits, a letter, five letters or digits."""
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789"
        while True:
            ref = f"7{self.rnd.randint(0, 999999):06d}{self.rnd.choice(alphabet[:24])}" + "".join(
                self.rnd.choice(alphabet) for _ in range(5)
            )
            if ref not in self.refs:
                self.refs.add(ref)
                return ref

    def amount(self, sd: date, currency: str, kind: str) -> float:
        """An amount no other trade of the day has in that currency: each bank payment points to one trade."""
        low, high = AMOUNTS[kind]
        taken = self.amounts[(sd, currency)]
        while True:
            value = round(self.rnd.uniform(low, high) * (1 if self.rnd.random() < 0.7 else 0.25), 2)
            if value >= 500 and value not in taken:
                taken.add(value)
                return value

    def investor(self) -> tuple[str, str]:
        """(name as in the P&R, name as the bank shows it: the same words in another order)."""
        first, middle = self.names.sample(FIRST_NAMES, 2)
        last = self.names.choice(LAST_NAMES)
        return f"{first} {middle} {last}", f"{last} {first} {middle}"

    def trade(self, side: str, dealer: Dealer, fund: Fund, sd: date, net: float, **kw) -> Trade:
        cycle = fund.red_cycle if side == "RED" else fund.sub_cycle
        t = Trade(side, self.next_tn, dealer, fund, add_wd(sd, -cycle_days(cycle)), sd, net, dealer.account_name)
        for key, value in kw.items():
            setattr(t, key, value)
        if not t.trans_type:
            t.trans_type, t.trans_type_desc = ("PW", "Redemption") if side == "RED" else ("ED", "Purchase")
        t.units = round(net / self.rnd.uniform(0.9, 2.4), 3)
        self.next_tn += 1
        self.m.trades.append(t)
        return t

    def credit(self, day: date, currency: str, amount: float, org: str, ogb: str, obi: str) -> None:
        ref = self.ref()
        text = (
            f"/REF-{ref}\nTED=NWS{self.rnd.randint(100000, 999999)}\nSND=INCOMING TRANSFER\n"
            f"ORG={org}\nOGB={ogb}\nOBI={obi}"
        )
        self.m.movements.append(Movement(day, currency, "Detail Credits", round(amount, 2), ref, text))

    def debit(self, day: date, currency: str, amount: float, bnf: str) -> None:
        text = (
            f"TED=NWS{self.rnd.randint(100000, 999999)}\nBBK=HARBOUR COMMERCIAL BANK LTD\n"
            f"BNF={bnf}\nORG={COMPANY.upper()}\nOGB=BANK OF EXAMPLE SINGAPORE"
        )
        self.m.movements.append(Movement(day, currency, "Detail Debits", round(amount, 2), self.ref(), text))

    def pick_fund(self, currency: str | None = None) -> Fund:
        pool = [f for f in FUNDS if currency is None or f.currency == currency]
        weights = [4 if f.currency == "SGD" else 2 for f in pool]
        return self.rnd.choices(pool, weights)[0]

    # ---- CPF/SRS: one listing per agent code and trade date ---------------------------
    def cpf_listings(self) -> None:
        first_td = add_wd(FIRST_SD, -3)
        for td in working_days(first_td, add_wd(LAST_SD, -2)):
            late_code = self.rnd.choice(AGENT_CODES)  # one listing a day is in the T+2 fund
            for code in AGENT_CODES:
                if self.rnd.random() > 0.9:
                    continue
                t2 = code == late_code and self.rnd.random() < 0.85
                cycle = 2 if t2 else 3
                sd = add_wd(td, cycle)
                if not FIRST_SD <= sd <= LAST_SD:
                    continue
                count = self.rnd.randint(1, 4) if t2 else self.rnd.randint(6, 16)
                trades = []
                for _ in range(count):
                    fund = FUND["NWIN"] if t2 else FUND[self.rnd.choice(CPF_FUNDS)]
                    name, _ = self.investor()
                    digits = (
                        self.rnd.randint(100, 999),
                        self.rnd.randint(10000, 99999),
                        self.rnd.randint(0, 9),
                    )
                    account = "-".join(str(d) for d in digits)
                    t = self.trade(
                        "SUB",
                        CPF_DEALERS[self.next_tn % len(CPF_DEALERS)],
                        fund,
                        sd,
                        self.amount(sd, "SGD", "CPF"),
                        account_name=name,
                        account_type="INDIVIDUAL",
                        tax_type="CPFOA" if code.endswith("OA") else "SRS",
                        agent=code,
                        cpf_account=account,
                    )
                    trades.append(t)
                pays_on = add_wd(td, 3)
                if t2:
                    pays_on = add_wd(td, self.rnd.choices([3, 4, 5], [7, 2, 1])[0])
                    for t in trades:
                        t.outcome, t.paid_on = "Credit Not Received", pays_on
                elif self.rnd.random() < 0.22:
                    t = self.rnd.choice(trades)
                    t.outcome, t.note = "Rejected", self.rnd.choice(REJECTION_REASONS)
                    t.reversed_on = add_wd(td, 2)
                    t.refund_on = add_wd(t.reversed_on, 4)
                self.m.listings.append(Listing(code, td, trades, pays_on))

    # ---- one SD ------------------------------------------------------------------
    def day(self, sd: date) -> None:
        cpf = sum(1 for t in self.m.trades if t.sd == sd)
        target = self.rnd.randint(500, 700) - cpf
        n_a, n_b = self.rnd.randint(22, 38), self.rnd.randint(10, 22)
        n_exchange = self.rnd.randint(1, 4)
        n_individual = self.rnd.randint(12, 24)
        rest = target - n_a - n_b - 2 * n_exchange - n_individual
        n_sub = round(rest * self.rnd.uniform(0.55, 0.62))
        n_red = rest - n_sub

        # breakdown platforms: subscriptions paid with a breakdown on SD
        for _ in range(n_a):
            key = self.rnd.choice(list(PLATFORM_A_METHOD))
            fund = self.pick_fund()
            self.trade("SUB", BREAKDOWN[key], fund, sd, self.amount(sd, fund.currency, "Breakdown"))
        for _ in range(n_b):
            fund = self.pick_fund("SGD")
            self.trade("SUB", BREAKDOWN["PGS0000002"], fund, sd, self.amount(sd, "SGD", "Breakdown"))

        # regular dealers
        weights = [WEIGHT_PLATFORM if d.group_by == "SD" else WEIGHT[d.category] for d in REGULAR]
        for side, n in (("SUB", n_sub), ("RED", n_red)):
            for _ in range(n):
                dealer = self.rnd.choices(REGULAR, weights)[0]
                fund = self.pick_fund()
                kind = "Platform" if dealer.group_by == "SD" else dealer.category
                self.trade(side, dealer, fund, sd, self.amount(sd, fund.currency, kind))

        # exchanges: out of one fund into another, same dealer and amount, no money moves. On a day with a
        # rejection refund due, the first one comes out of that fund: the close must leave it out of the cash
        # redemptions it compares with the collection transfer.
        sgd = [f for f in FUNDS if f.currency == "SGD"]
        refund_due = sorted({t.fund.code for t in self.m.trades if t.refund_on == sd})
        for k in range(n_exchange):
            dealer = self.rnd.choice(REGULAR)
            due = [f for f in sgd if f.code in refund_due]
            out_fund = due[0] if k == 0 and due else self.rnd.choice(sgd)
            in_fund = self.rnd.choice([f for f in FUNDS if f.currency == "SGD" and f.code != out_fund.code])
            value = self.amount(sd, "SGD", "Insurer")
            self.trade("RED", dealer, out_fund, sd, value, trans_type="XO", trans_type_desc="Exchange Out")
            self.trade("SUB", dealer, in_fund, sd, value, trans_type="XI", trans_type_desc="Exchange In")

        # individual investors' redemptions, paid to their own bank account; some held back
        held = self.rnd.choices([0, 1, 2], [4, 5, 2])[0]
        for n in range(n_individual):
            fund = self.pick_fund()
            name, payee = self.investor()
            t = self.trade(
                "RED",
                DIRECT,
                fund,
                sd,
                self.amount(sd, fund.currency, "Individual"),
                account_name=name,
                account_type="INDIVIDUAL",
                payee=payee,
            )
            if n < held:
                t.outcome, t.note = "Debit Not Realized", self.rnd.choice(DNR_REASONS)
                t.paid_on = add_wd(sd, self.rnd.randint(2, 6))

    # ---- money --------------------------------------------------------------------
    def money(self) -> None:
        by_sd: dict[date, list[Trade]] = defaultdict(list)
        for t in self.m.trades:
            by_sd[t.sd].append(t)
        for sd, trades in sorted(by_sd.items()):
            subs = [t for t in trades if t.side == "SUB" and t.trans_type == "ED"]
            reds = [t for t in trades if t.side == "RED" and t.trans_type == "PW"]
            # subscriptions of regular dealers
            groups: dict[tuple, list[Trade]] = defaultdict(list)
            for t in subs:
                if t.agent or t.dealer.key in BREAKDOWN:
                    continue
                key = (t.dealer.key, t.fund.currency) if t.dealer.group_by == "SD" else ("trade", t.trans_number)
                groups[key].append(t)
            for group in groups.values():
                d, cur = group[0].dealer, group[0].fund.currency
                total = sum(t.net for t in group)
                obi = (
                    f"SUBSCRIPTION {group[0].fund.name.upper()}"
                    if len(group) == 1 and d.group_by != "SD"
                    else f"SUBSCRIPTIONS {d.code} BATCH {self.rnd.randint(1000, 9999)}"
                )
                self.credit(sd, cur, total, f"{d.sub_payer} PTE LTD", "HARBOUR COMMERCIAL BANK LTD", obi)
            # breakdown platforms: one payment per platform and currency on the SD
            for code, payer in (("NFS", PLATFORM_A), ("PGS", PLATFORM_B)):
                for cur in ("SGD", "USD"):
                    lines = [t for t in subs if t.dealer.code == code and t.fund.currency == cur]
                    if lines:
                        total = sum(t.net for t in lines)
                        self.credit(sd, cur, total, f"{payer} PTE LTD", "HARBOUR COMMERCIAL BANK LTD", "FUND PAYMENT")
            # redemptions: one payment per dealer, currency and settlement cycle; individuals one each
            groups = defaultdict(list)
            for t in reds:
                if t.dealer is DIRECT:
                    if t.outcome == "Reconciled":
                        self.debit(sd, t.fund.currency, t.net, f"{t.payee} 52{self.rnd.randint(1000, 9999)} SG")
                    continue
                groups[(t.dealer.key, t.fund.currency, t.fund.red_cycle)].append(t)
            for (_, cur, _), group in groups.items():
                d = group[0].dealer
                self.debit(
                    sd,
                    cur,
                    sum(t.net for t in group),
                    f"{d.red_keyword} PTE LTD 0{self.rnd.randint(1000, 9999)} SG",
                )
            # held-back redemptions paid later
            for t in reds:
                if t.outcome == "Debit Not Realized" and t.paid_on and t.paid_on <= LAST_SD:
                    self.debit(t.paid_on, t.fund.currency, t.net, f"{t.payee} 52{self.rnd.randint(1000, 9999)} SG")

        # agent banks: one payment per listing (rejected trades left out)
        for listing in self.m.listings:
            if listing.pays_on > LAST_SD:
                continue
            paid = [t for t in listing.trades if t.outcome != "Rejected"]
            if not paid:
                continue
            bank = AGENT_BANKS[listing.bank]
            obi = "NORTHWIND CPF OA PURCHASE (CPF)" if listing.scheme == "OA" else "NORTHWIND SRS PURCHASE (SRS)"
            self.credit(
                listing.pays_on,
                "SGD",
                sum(t.net for t in paid),
                f"{bank} CPF SRS OPERATIONS",
                f"{bank} LTD",
                obi,
            )

        # the custodian's collection transfers: each fund's redemptions of the day plus rejection refunds due
        days = working_days(FIRST_SD, LAST_SD)
        for day in days:
            for f in FUNDS:
                reds = sum(
                    t.net
                    for t in self.m.trades
                    if t.sd == day and t.side == "RED" and t.trans_type == "PW" and t.fund is f
                )
                refunds = sum(t.net for t in self.m.trades if t.refund_on == day and t.fund is f)
                if reds or refunds:
                    self.credit(
                        day,
                        f.currency,
                        reds + refunds,
                        "DEMO CUSTODIAN BANK",
                        "DEMO CUSTODIAN BANK",
                        f"{COLLECTION_KEYWORD} {f.code} REDEMPTION PROCEEDS",
                    )

    def build(self) -> Month:
        self.cpf_listings()
        for sd in working_days(FIRST_SD, LAST_SD):
            self.day(sd)
        self.money()
        return self.m


# --------------------------------------------------------------------------- balances
def open_items(m: Month, day: date) -> dict[str, float]:
    """What the Outstanding Report holds at the end of a day: the float, credits not received, rejection
    refunds not back yet and held-back redemptions (the close writes the same rows)."""
    total = dict(FLOAT)
    for t in m.trades:
        if t.sd > day or t.outcome == "Reconciled":
            continue
        settled = t.refund_on if t.outcome == "Rejected" else t.paid_on
        if settled and settled <= day:
            continue
        total[t.fund.currency] += t.net if t.outcome == "Debit Not Realized" else -t.net
    return {c: round(v, 2) for c, v in total.items()}


def ledgers(m: Month) -> dict[tuple[date, str], tuple[float, float]]:
    """Opening and closing ledger of each day. The custody sweep (today's subscriptions forwarded to the
    fund's custody account) is the one debit that makes opening + credits - debits = closing."""
    out, opening = {}, dict(FLOAT)
    for day in working_days(FIRST_SD, LAST_SD):
        closing = open_items(m, day)
        for cur in ("SGD", "USD"):
            moved = sum(
                mv.amount if mv.kind == "Detail Credits" else -mv.amount
                for mv in m.movements
                if mv.as_of == day and mv.currency == cur
            )
            sweep = round(opening[cur] + moved - closing[cur], 2)
            subs = round(
                sum(
                    t.net
                    for t in m.trades
                    if t.sd == day and t.side == "SUB" and t.trans_type == "ED" and t.fund.currency == cur
                ),
                2,
            )
            if abs(sweep - subs) > 0.005:
                raise SystemExit(f"{day} {cur}: sweep {sweep:,.2f} is not today's subscriptions {subs:,.2f}")
            if sweep:
                text = (
                    f"TED=NWS{900000 + day.toordinal() % 99999}\nBBK=DEMO CUSTODIAN BANK\nBNF={CUSTODY}\n"
                    f"ORG={COMPANY.upper()}\nOGB=BANK OF EXAMPLE SINGAPORE"
                )
                ref = f"7{day:%y%m%d}S{cur}{day.day:02d}"
                m.movements.append(Movement(day, cur, "Detail Debits", sweep, ref, text))
            out[(day, cur)] = (round(opening[cur], 2), closing[cur])
        opening = closing
    return out


def check_unique(m: Month) -> None:
    """Each bank payment points to one trade or group: no two credits (or debits) of a day share an amount."""
    seen = set()
    for mv in m.movements:
        key = (mv.as_of, mv.currency, mv.kind, mv.amount)
        if key in seen:
            raise SystemExit(f"Two {mv.kind} of {mv.amount:,.2f} {mv.currency} on {mv.as_of}: change the seed")
        seen.add(key)


# --------------------------------------------------------------------------- writers
TEE_COLUMNS = [
    "Trans Number",
    "Trans Type",
    "Trans Type Desc",
    "Account #",
    "Dealer Account Number",
    "Dealer Code",
    "Dealer Name",
    "Registration Agent Code",
    "CPF Invt/SRS A/c No",
    "Account Name",
    "Fund",
    "Fund Name",
    "ISIN",
    "Currency",
    "Trade Date",
    "Settlement Date",
    "Transaction Process Date",
    "Direct or Wire",
    "Gross Amount",
    "Dealer %",
    "Dealer $",
    "Promoter $",
    "Redemption Fee %",
    "Redemption Fee Amount",
    "Net Amount",
    "Units",
    "Reversal Code Description",
]


def tee_rows(m: Month, snapshot: date) -> list[list]:
    """The trades the extract of that morning lists: trades entered in the last TEE_WINDOW working days of the
    CPF/SRS agent banks, the breakdown platforms and the held-back redemptions (the modules look them up)."""
    since = add_wd(snapshot, -TEE_WINDOW)
    rows = []
    for t in m.trades:
        if not since <= t.td < snapshot:
            continue
        if not (t.agent or t.dealer.key in BREAKDOWN or t.outcome == "Debit Not Realized"):
            continue
        reversed_ = t.reversed_on is not None and t.reversed_on < snapshot
        rows.append(
            [
                t.trans_number,
                t.trans_type,
                t.trans_type_desc,
                700000 + t.trans_number % 100000,
                t.dealer.key,
                t.dealer.code,
                t.dealer.dealer_name,
                t.agent,
                t.cpf_account,
                t.account_name,
                t.fund.code,
                t.fund.name,
                t.fund.isin,
                t.fund.currency,
                t.td,
                t.sd,
                t.reversed_on if reversed_ else t.td,
                "Wire",
                t.net,
                "0.00 %",
                0,
                0,
                "0.00 %",
                0,
                t.net,
                t.units,
                "Insufficient funds" if reversed_ else "",
            ]
        )
    return rows


def write_tee(m: Month, snapshot: date, path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Transaction Extract"
    ws.append(["Transaction Extract Extended"])
    ws.append([f"Exported {snapshot:%d %b %Y} 04:15"])
    ws.append(TEE_COLUMNS)
    for row in sorted(tee_rows(m, snapshot), key=lambda r: r[0]):
        ws.append(row)
    _save(wb, path)


def _pdf(path: Path):
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.pdfgen import canvas

    path.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(path), pagesize=landscape(A4), invariant=1)
    c.setCreator("demo data generator")
    c.setAuthor("")
    return c


def write_listing(listing: Listing, path: Path) -> None:
    """The agent bank's listing: one page per fund, a header with the trade date and value payment date, one
    row per trade and a TOTAL line."""
    c = _pdf(path)
    by_fund: dict[str, list[Trade]] = defaultdict(list)
    for t in listing.trades:
        by_fund[t.fund.code].append(t)
    pages = sorted(by_fund)
    vpd = listing.trades[0].sd
    for n, code in enumerate(pages, 1):
        fund = FUND[code]
        lines = [
            f"{COMPANY.upper()} - CPF / SRS INVESTMENT LISTING{' ' * 20}PAGE NO : {n} OF {len(pages)}",
            f"FUND COMPANY : {MANAGER}",
            "TRANSACTION TYPE : PURCHASE",
            f"BANK : {listing.code}",
            f"SCHEME TYPE : {listing.scheme}",
            f"TRADE DATE : {listing.td:%d/%m/%Y}",
            f"VALUE PAYMENT DATE : {vpd:%d/%m/%Y}",
            f"REPORT DATE : {add_wd(listing.td, 2):%d/%m/%Y}",
            "",
            f"Fund : {fund.name}",
            f"ISIN : {fund.isin}",
            "",
            "NO   NRIC        ACCOUNT NO       NAME                                  AMOUNT (SGD)   TXN NO",
        ]
        rows = sorted(by_fund[code], key=lambda t: t.trans_number)
        for i, t in enumerate(rows, 1):
            nric = f"S****{t.trans_number % 1000:03d}{'ABCDEFGHIZJ'[t.trans_number % 11]}"
            name = t.account_name[:36]
            lines.append(f"{i:<4} {nric:<11} {t.cpf_account:<16} {name:<36} {t.net:>14,.2f}   {t.trans_number}")
        lines += [
            "",
            f"TOTAL {fund.name.upper()}                                   {sum(t.net for t in rows):,.2f}",
        ]
        c.setFont("Courier", 9)
        y = 560
        for line in lines:
            c.drawString(30, y, line)
            y -= 14
        c.showPage()
    c.save()


def write_rejections(trades: list[Trade], path: Path) -> None:
    c = _pdf(path)
    for t in trades:
        lines = [
            "REJECTION ADVICE",
            "",
            f"Agent Bank: {t.agent}",
            f"Fund Manager: {MANAGER}",
            f"Transaction Number: {t.trans_number}",
            f"Trade Date: {t.td:%d %b %Y}",
            f"Fund: {t.fund.name}",
            f"Investor: {t.account_name}",
            f"Account Number: {t.cpf_account}",
            f"Gross Amount: {t.net:,.2f}",
            f"Rejection Reason: {t.note}",
            f"Date: {t.reversed_on:%d %b %Y}",
        ]
        c.setFont("Helvetica", 11)
        y = 540
        for line in lines:
            c.drawString(60, y, line)
            y -= 20
        c.showPage()
    c.save()


def write_platform_a(m: Month, until: date, path: Path) -> None:
    """Platform A's monthly breakdown workbook as it stands on `until`: one sheet per payment day."""
    wb = Workbook()
    wb.remove(wb.active)
    for day in working_days(FIRST_SD, until):
        lines = [t for t in m.trades if t.sd == day and t.dealer.code == "NFS"]
        if not lines:
            continue
        ws = wb.create_sheet(f"{day:%d %b}")
        ws.append([f"{PLATFORM_A} - Payment breakdown to {COMPANY}"])
        ws.append([f"Payment date: {day:%d %b %Y}"])
        ws.append([])
        ws.append(
            [
                "Settlement Date",
                "Transaction Date",
                "Client Ref",
                "Fund Name",
                "Payment Method",
                "Curr",
                "Investment Amount",
                "Commission",
                "Amount to settle",
            ]
        )
        for t in sorted(lines, key=lambda t: (t.fund.currency, t.trans_number)):
            ws.append(
                [
                    t.sd,
                    t.td,
                    f"NF{t.trans_number % 1000000:06d}",
                    PLATFORM_A_NAMES[t.fund.code],
                    PLATFORM_A_METHOD[t.dealer.key],
                    t.fund.currency,
                    t.net,
                    0,
                    t.net,
                ]
            )
        ws.append(["Total", None, None, None, None, None, None, None, round(sum(t.net for t in lines), 2)])
    _save(wb, path)


def write_platform_b(m: Month, day: date, path: Path) -> bool:
    lines = [t for t in m.trades if t.sd == day and t.dealer.code == "PGS"]
    if not lines:
        return False
    wb = Workbook()
    ws = wb.active
    ws.title = "Payment"
    ws.append([f"{PLATFORM_B} PTE LTD"])
    ws.append([f"Payment to {COMPANY} on {day:%d %b %Y}"])
    ws.append([])
    ws.append(["TransDate", "Client No", "Fund Name", "FdCcy", "Units", "Gross Amount", "WH Comm", "Net Amount"])
    for t in sorted(lines, key=lambda t: t.trans_number):
        ws.append(
            [
                int(f"{t.td:%Y%m%d}"),
                f"PG{t.trans_number % 100000:05d}",
                t.fund.name,
                "SGD",
                t.units,
                t.net,
                0,
                t.net,
            ]
        )
    ws.append([None, None, None, None, None, None, "Total SGD:", round(sum(t.net for t in lines), 2)])
    _save(wb, path)
    return True


def write_opening_outstanding(path: Path, vd: date) -> None:
    """The Outstanding Report of the working day before the month: only the standing float is open."""
    wb = Workbook()
    wb.remove(wb.active)
    for cur in ("SGD", "USD"):
        ws = wb.create_sheet(f"({cur}) {ACCOUNTS[cur]}")
        ws.append([f"{COMPANY.upper()} / RECONCILIATION"])
        ws.append(["Bank of Example Singapore (Bank Statement)"])
        ws.append([f"Collection account: {ACCOUNTS[cur]} {cur}"])
        ws.append([])
        ws.append([f"Opening Balance ({cur}): {FLOAT[cur]:,.2f}"])
        ws.append([f"Closing Balance ({cur}): {FLOAT[cur]:,.2f}"])
        ws.append(["Reconciliation performed by: ", "Alex Tan"])
        ws.append(["Reconciliation checked by: ", "Bella Lim"])
        ws.append([f"Statement Date : {vd:%d-%b-%Y}"])
        ws.append([])
        ws.append(["Credits not received - Description"])
        ws.append(OS_HEADER)
        ws.append([None] * 5 + [0, None, None, None, None, None, None, None])
        ws.append(["Sub Total", None, None, None, None, 0])
        ws.append([])
        ws.append(["Debits not realized - Description"])
        ws.append(OS_HEADER)
        ws.append([datetime(2026, 1, 2), None, None, None, None, FLOAT[cur], "DR", "FLOAT", "Standing float", None])
        ws.append(["Sub Total", None, None, None, None, FLOAT[cur]])
    _save(wb, path)


def _mapping(path: Path) -> None:
    dealers = REGULAR + list(BREAKDOWN.values())
    agent_rules = [
        (
            code,
            f"{AGENT_BANKS[code.removesuffix('OA').removesuffix('SRS')]} CPF SRS OPERATIONS",
            f"{AGENT_BANKS[code.removesuffix('OA').removesuffix('SRS')]} LTD",
            "(CPF)" if code.endswith("OA") else "(SRS)",
            "demo",
        )
        for code in AGENT_CODES
    ]
    breakdown = [
        (ENGINE_PLATFORM["NFS"], "NFS0000003", "Non-Cash", PLATFORM_A, "", "demo"),
        (ENGINE_PLATFORM["NFS"], "NFS0000004", "Cash", PLATFORM_A, "", "demo"),
        (ENGINE_PLATFORM["PGS"], "PGS0000002", "", PLATFORM_B, "", "demo"),
    ]
    names = [(name, code, "Platform A short name") for code, name in PLATFORM_A_NAMES.items()]
    write_mapping(path, dealers, tuple(agent_rules), tuple(breakdown), tuple(names))


# --------------------------------------------------------------------------- the month on disk
ENGINE_SETTINGS = f"""# Engine settings for the demo month in the web system (scripts/generate_demo_month.py).
# The system lays out each SD's files itself and fills in every file location; only these settings are read.

[fund_matrix]
sheets = Fund Matrix

[closing]
manager_payee = {MANAGER}

[bank_statement]
collection_keyword = {COLLECTION_KEYWORD}
"""


def _pr_name(sd: date) -> str:
    return f"Payment and Reconciliation Record - SD {sd:%d %b %Y}.xlsx"


def build(out: Path = DEFAULT_OUT, seed: int = 2611) -> Path:
    out = Path(out).resolve()
    if out.exists():
        shutil.rmtree(out)
    m = Story(seed).build()
    check_unique(m)
    balances = ledgers(m)
    check_unique(m)
    days = working_days(FIRST_SD, LAST_SD)

    out.mkdir(parents=True)
    (out / "engine.ini").write_text(ENGINE_SETTINGS, encoding="utf-8")
    reference = out / "reference"
    _mapping(reference / "Dealer Mapping.xlsx")
    write_fund_matrix(reference / "Fund Matrix.xlsx", FUNDS)
    write_holidays(reference / "Fund Holiday 2026.xlsx", fund_holidays=())
    before = add_wd(FIRST_SD, -1)
    opening = out / "opening" / f"{OUTSTANDING_PREFIX}{before:%d%m%Y}.xlsx"
    write_opening_outstanding(opening, before)

    # where each shared file is uploaded: the first SD whose run can use it
    listing_day = {id(lst): max(FIRST_SD, add_wd(lst.td, 2)) for lst in m.listings}
    manifest = {
        "first_sd": FIRST_SD.isoformat(),
        "last_sd": LAST_SD.isoformat(),
        "reference": [f"reference/{p.name}" for p in sorted(reference.iterdir())],
        "opening_outstanding": f"opening/{opening.name}",
        "days": [],
    }
    first_snapshot = add_wd(add_wd(FIRST_SD, 1), -(TEE_WINDOW + 8))
    for sd in days:
        folder = out / "days" / sd.isoformat()
        files: list[str] = []

        def add(path: Path, files: list[str] = files) -> None:
            files.append(path.relative_to(out).as_posix())

        trades = [t for t in m.trades if t.sd == sd]
        pnr = folder / _pr_name(sd)
        write_pr(SimpleNamespace(trades=trades), pnr)
        add(pnr)
        bank_statement = folder / f"Bank Statement Report - {sd:%d %b %Y}.xlsx"
        write_bank_statement(
            [mv for mv in m.movements if mv.as_of == sd],
            bank_statement,
            sd,
            {(sd, c): balances[(sd, c)] for c in ("SGD", "USD")},
        )
        add(bank_statement)
        run_date = add_wd(sd, 1)
        snapshots = working_days(first_snapshot, run_date) if sd == FIRST_SD else [run_date]
        for snap in snapshots:
            path = folder / "Transaction Extract" / f"TRNEXTRACTEXTEND{snap:%Y%m%d}{SNAPSHOT_TIME}.xlsx"
            write_tee(m, snap, path)
            add(path)
        for lst in [x for x in m.listings if listing_day[id(x)] == sd]:
            path = folder / "Agent Bank Listing" / f"{lst.code} CPF SRS Listing TD {lst.td:%d%m%Y}.pdf"
            write_listing(lst, path)
            add(path)
        rejected = [t for t in m.trades if t.outcome == "Rejected" and max(FIRST_SD, add_wd(t.td, 2)) == sd]
        for code in sorted({t.agent for t in rejected}):
            mine = [t for t in rejected if t.agent == code]
            path = folder / "Failed Trades Report" / f"Rejection Advice {code} TD {mine[0].td:%d%m%Y}.pdf"
            write_rejections(mine, path)
            add(path)
        path = folder / "Payment Breakdown" / f"Platform A Breakdown - {sd:%b %Y}.xlsx"
        write_platform_a(m, sd, path)
        add(path)
        path = folder / "Payment Breakdown" / f"Payment to Northwind on VD {sd:%Y%m%d}.xlsx"
        if write_platform_b(m, sd, path):
            add(path)
        outcomes = defaultdict(int)
        for t in trades:
            outcomes[t.outcome] += 1
        manifest["days"].append(
            {
                "sd": sd.isoformat(),
                "files": files,
                "trades": len(trades),
                "outcomes": dict(sorted(outcomes.items())),
                "held_back": [
                    {"trans_number": t.trans_number, "reason": t.note}
                    for t in trades
                    if t.outcome == "Debit Not Realized"
                ],
            }
        )
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--seed", type=int, default=2611)
    args = parser.parse_args()
    out = build(args.out, args.seed)
    data = json.loads((out / "manifest.json").read_text())
    total = sum(d["trades"] for d in data["days"])
    print(f"{len(data['days'])} days, {total:,} trades written to {out}")


if __name__ == "__main__":
    main()
