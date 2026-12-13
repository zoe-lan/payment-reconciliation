"""
checks.py: checks before the run. If any one fails, the program stops with an error and writes no result.

Why stop?
    If the data itself is wrong (e.g. the Bank Statement report does not cover the day yet), a forced run gives
    "everything Unmatched", which looks like nothing matched. Stopping with an error is safer.
"""
from datetime import date

import pandas as pd


class ReconError(Exception):
    """Our own error type: a data problem that a person must fix before running again."""


class SubSkip(ReconError):
    """
    Files the subscriptions need are missing (e.g. the previous day's Outstanding Report is not in the folder yet):
    subscriptions do not run, redemptions still give results, and the Summary sheet says why in red.
    """


def check_pr_file_exists(pr_file) -> None:
    if not pr_file.exists():
        raise ReconError(f"P&R file not found:\n  {pr_file}\nCheck the settlement date, or pr_folder in config.ini.")


def check_single_sd(trades: pd.DataFrame, sd: date, sheet_name: str) -> str:
    """Every trade in the P&R must have this run's settlement date."""
    if trades.empty:
        raise ReconError(f"The P&R {sheet_name} tab has no trades.")
    wrong = trades[trades["Settlement Date"] != sd]
    if not wrong.empty:
        lines = [f"  Excel row {r.excel_row}  Trans {r['Trans Number']}  SD = {r['Settlement Date']}"
                 for _, r in wrong.head(20).iterrows()]
        raise ReconError(f"The P&R {sheet_name} tab has {len(wrong)} trades whose SD is not {sd:%d %b %Y}:\n"
                         + "\n".join(lines) + "\nThis must not happen: check the P&R report first.")
    return f"PASS – all {len(trades)} trades SD {sd:%d %b %Y}"


def check_bank_statement_has_sd(bank_statement: pd.DataFrame, sd: date) -> str:
    """The Bank Statement report must already hold data with As of Date = the settlement date."""
    day = bank_statement[bank_statement["As of Date"] == sd]
    if day.empty:
        latest = bank_statement["As of Date"].max()
        raise ReconError(f"The Bank Statement report has no data for {sd:%d %b %Y} yet (the latest is {latest:%d %b %Y}).\n"
                         "Download a report that includes that date and run again.")
    n = (day["Data Type"] == "Detail Debits").sum()
    return f"PASS – {n} Detail Debits on {sd:%d %b %Y}"


# ------------------------------------------------------------------
# Subscription checks before the run (fail → SubSkip: subscriptions do not run, redemptions still do)
# ------------------------------------------------------------------
def check_outstanding(found: dict, folder, sd: date, public_holidays) -> tuple:
    """
    The previous working day's Outstanding Report must be in the folder:
    the latest one before SD (VD) must be EXACTLY the previous working day (skipping weekends and Singapore public
    holidays), otherwise stop, so a report someone forgot to save is not quietly replaced by an older one.
    found = the result of readers.find_outstanding_files(folder).
    Returns (VD, file, check result text).
    """
    from .workdays import previous_business_day
    expected = previous_business_day(sd, public_holidays)
    earlier = sorted(vd for vd in found if vd < sd)
    if not earlier:
        raise SubSkip(f"No Outstanding Report before {sd:%d %b %Y} in the folder:\n  {folder}\n"
                      f"Put in the report of VD {expected:%d %b %Y} and run again.")
    vd = earlier[-1]
    if vd != expected:
        raise SubSkip(f"The previous working day is {expected:%d %b %Y}, but the latest Outstanding Report before SD "
                      f"in the folder is VD {vd:%d %b %Y}.\nPut the report of VD {expected:%d %b %Y} in:\n  {folder}")
    return vd, found[vd], f"PASS – VD {vd:%d %b %Y} ({found[vd].name})"


def check_holiday_coverage(holidays, first_day: date, last_day: date) -> str:
    """The Fund Holiday files must cover the dates needed (e.g. a 2027 file for dates in 2027)."""
    need = set(range(first_day.year, last_day.year + 1))
    missing = sorted(need - holidays.years)
    if missing:
        raise SubSkip(f"The Fund Holiday files have no dates for {', '.join(map(str, missing))}. "
                      f"Add the file for that year to fund_holiday_files in config.ini.")
    return f"PASS – covers {', '.join(map(str, sorted(holidays.years)))}"
