"""
run_redemption.py: runs the redemption matching only (run_recon.py runs everything).

Usage (in a terminal):
    python run_redemption.py 2026-03-20        ← the settlement date
    python run_redemption.py                   ← without it, the program asks

What it does, in order:
    1. read the settings (config.ini)
    2. read 4 input files: P&R, Bank Statement, Dealer Mapping, Fund Matrix
    3. checks before the run (stop with an error if one fails)
    4. redemption matching
    5. write the result report to the Output folder
"""
import sys
from datetime import datetime

from recon import checks, readers
from recon.redemption import reconcile_redemption
from recon.report import write_report
from recon.settings import Settings
from recon.checks import ReconError


def parse_sd(text: str):
    """Takes the usual ways of writing a date: 2026-03-20, 20/03/2026, 20 Mar 2026"""
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d %b %Y", "%d-%b-%Y"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            pass
    raise ReconError(f"Cannot read this date: '{text}'. Please write it like 2026-03-20.")


def main():
    # ---- 0. Settlement date ----
    sd_input = sys.argv[1] if len(sys.argv) > 1 else input("Settlement date SD (e.g. 2026-03-20): ")
    sd = parse_sd(sd_input)
    print(f"\n=== Redemption reconciliation – SD {sd:%d %b %Y} ===")

    # ---- 1. Settings ----
    st = Settings()
    pr_file = st.pr_file(sd)

    # ---- 2. Read the files ----
    checks.check_pr_file_exists(pr_file)
    print("Reading P&R ...")
    pr = readers.read_pr_sheets(pr_file, ["Redemption", "Subscription"])   # the file is opened once
    pr_red, pr_sub = pr["Redemption"], pr["Subscription"]
    print("Reading Bank Statement ...")
    bank_statement = readers.read_bank_statement(st.bank_statement_file)
    print("Reading Dealer Mapping and Fund Matrix ...")
    rules = readers.read_red_rules(st.mapping_file)
    cycles = readers.read_fund_cycles(st.fund_matrix_file, st.fund_matrix_sheets)

    # ---- 3. Checks before the run ----
    check_results = [
        ("All P&R Redemption trades have the same SD", checks.check_single_sd(pr_red.trades, sd, "Redemption")),
        ("Bank Statement report contains As of Date = SD", checks.check_bank_statement_has_sd(bank_statement, sd)),
    ]
    for name, result in check_results:
        print(f"  ✓ {name}: {result}")

    # ---- 4. Matching ----
    print("Matching ...")
    trades, groups = reconcile_redemption(pr_red.trades, pr_sub.trades, bank_statement, rules, cycles, sd)

    # ---- 5. Output ----
    output_file = st.output_file(sd)
    inputs = [("P&R Record", pr_file), ("Bank Statement", st.bank_statement_file),
              ("Dealer Mapping", st.mapping_file), ("Fund Matrix", st.fund_matrix_file)]
    try:
        write_report(output_file, sd, check_results, inputs, pr_red, trades, groups)
    except PermissionError:
        raise ReconError(f"Cannot save the result file; it may be open in Excel:\n  {output_file}\nClose it and run again.")

    # ---- Short result on screen ----
    print("\nResult:")
    for status, n in trades["Status"].value_counts().items():
        print(f"  {status:<40s} {n:>4d} trades")
    print(f"\nReport saved: {output_file}\n")


if __name__ == "__main__":
    try:
        main()
    except ReconError as err:
        print(f"\n✗ Stopped: {err}\n")
        sys.exit(1)
