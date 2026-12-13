"""
run_recon.py — daily run of Redemption + Subscription + the new modules, one result file,
and the run saved to the database.

Usage (VS Code terminal, inside the the engine folder):
    python3 run_recon.py 2026-11-13
    python3 run_recon.py                      (asks for the SD)
    python3 run_recon.py 2026-11-13 --no-db   (do not save to the database)

Steps:
  1. read config.ini, P&R (Redemption + Subscription), Bank Statement, Dealer Mapping, Fund Matrix
  2. Redemption checks (stop if they fail) and matching – same rules as the original tool
  3. Subscription checks; load the new modules' inputs (transaction extract, listings, rejections, breakdowns)
  4. Subscription matching with the Platform C checks, then the CPF/SRS and Platform A / Platform B modules
  5. write the result workbook (output folder) with the new sheets; save the run to data/recon.db
the original tool is not used or changed; both programs only read the input folders.
Only input files inside the date windows are opened; files read before come from data/cache.
"""
import configparser
import os
import sys
import traceback
from datetime import timedelta
from pathlib import Path

from recon import checks, readers
from recon.checks import ReconError, SubSkip
from recon.ext.apply import apply_modules, load_inputs
from recon.ext.earlier import EarlierResults
from recon.ext.platform_c import PlatformCChecks
from recon.close import osfile
from recon.close.late import find_dnr_payments as LT_find_dnr, find_late_payments
from recon.close.report import add_late_to_result
from recon.ext.report import add_module_sheets
from recon.redemption import reconcile_redemption
from recon.report import write_report
from recon.settings import PROJECT_DIR, Settings
from recon.subscription import RuleBook, SubOutput, reconcile_subscription
from run_redemption import parse_sd

VERSION = "engine 0.5 (2026-11-25)"


def new_module_paths(config_file: Path) -> dict:
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(config_file, encoding="utf-8")
    n = cfg["new_modules"] if cfg.has_section("new_modules") else {}

    def p(key, default=""):
        text = (n.get(key, default) or "").strip()
        if not text:
            return None
        path = Path(text)
        return (path if path.is_absolute() else PROJECT_DIR / path).resolve()

    return {"tee_folder": p("tee_folder"), "listing_folders": [x for x in [p("listing_folder")] if x],
            "rejection_folder": p("rejection_folder"), "platform_a_folder": p("platform_a_folder"),
            "platform_b_folder": p("platform_b_folder"), "new_mapping_file": p("new_mapping_file"),
            "database": Path(os.environ["RECON_DB"]) if os.environ.get("RECON_DB") else p("database", "data/recon.db"),
            "cache_folder": Path(os.environ["RECON_CACHE"]) if os.environ.get("RECON_CACHE") else
            p("cache_folder", "data/cache")}


def run_subscription(st: Settings, sd, pr_sub, pr_red, bank_statement, paths: dict = None) -> SubOutput:
    """
    Subscription with the new modules. Problems never stop the Redemption result (shown in red on Summary).
    The new modules' output is kept on out.ext (None when Subscription did not run).
    """
    out = SubOutput(pr_sheet=pr_sub)
    out.ext = None
    paths = paths or new_module_paths(PROJECT_DIR / "config.ini")
    try:
        if st.outstanding_folder is None or not st.fund_holiday_files:
            raise SubSkip("config.ini is missing outstanding_folder or fund_holiday_files.")
        for f in st.fund_holiday_files:
            if not f.exists():
                raise SubSkip(f"Fund Holiday file not found:\n  {f}")
        if not st.outstanding_folder.exists():
            raise SubSkip(f"Outstanding Report folder not found:\n  {st.outstanding_folder}")
        out.checks.append(("All P&R Subscription trades have the same SD",
                           checks.check_single_sd(pr_sub.trades, sd, "Subscription")))
        print("Reading Fund Holiday ...")
        holidays = readers.read_fund_holidays(st.fund_holiday_files)
        earliest_td = min(d for d in pr_sub.trades["Trade Date"] if d is not None)
        first_day = min(earliest_td, sd - timedelta(days=21))
        out.checks.append(("Fund Holiday file covers the dates needed",
                           checks.check_holiday_coverage(holidays, first_day, sd)))
        print("Finding the previous working day's Outstanding Report ...")
        found = readers.find_outstanding_files(st.outstanding_folder)
        vd, os_file, os_result = checks.check_outstanding(found, st.outstanding_folder, sd, holidays.public)
        out.checks.append(("Previous working day's Outstanding Report", os_result))
        out.inputs += [("Outstanding Report", os_file),
                       ("Fund Holiday", ", ".join(str(f) for f in st.fund_holiday_files))]
        rules = readers.read_sub_rules(st.mapping_file)
        abbrev = readers.read_fund_abbrev(st.mapping_file)
        funds = readers.read_fund_info(st.fund_matrix_file, st.fund_matrix_sheets)
        outstanding = readers.read_outstanding(os_file)

        print("Reading the new modules' inputs (transaction extract, listings, rejections, breakdowns) ...")
        earlier = EarlierResults(paths["database"], pr_file_of=getattr(st, "pr_file", None))
        X = load_inputs(paths, sd, bank_statement, outstanding, vd, holidays, funds, cache_dir=paths["cache_folder"],
                        earlier=earlier, progress=lambda text: print(f"  {text}"))
        for k, v in X.files.items():
            print(f"  {k}: {v}")
        print("Subscription matching ...")
        nav = PlatformCChecks(X)
        out.result = reconcile_subscription(pr_sub.trades, pr_red.trades, bank_statement, rules, abbrev, funds,
                                            holidays, outstanding, vd, sd, ext=nav)
        out.ext = ext = apply_modules(out.result, X, platform_c=nav)
        for m in ext.modules:
            out.checks.append((f"New module {m.name}", m.note or f"ran – {len(m.trades)} trade(s)"))
    except (ReconError, readers.MappingError) as err:
        out.error = str(err)
        out.checks.append(("Subscription", "NOT RUN – see the red text below"))
    except Exception:
        out.error = "Program error – Subscription did not finish. Details for the maintainer:\n" + \
                    traceback.format_exc(limit=6)
        out.checks.append(("Subscription", "NOT RUN – program error, see the red text below"))
    return out


def late_payments(st: Settings, sd, sub) -> dict:
    """
    Late payments received today for an earlier SD: marked on the Bank Credits sheet,
    listed on a Late Payments sheet and counted on the Summary. Problems never stop the run.
    """
    if sub.ext is None or sub.result is None or sub.result.credits is None:
        return {}
    try:
        X = sub.ext.inputs
        found = readers.find_outstanding_files(st.outstanding_folder)
        vd, path, _ = checks.check_outstanding(found, st.outstanding_folder, sd, X.holidays.public)
        rows = osfile.read_rows(path)
        c = sub.result.credits
        free = c[c["Recon Status"].astype(str) == "Not matched today"]
        late = find_late_payments(sd, rows, free, set(), X.tee, RuleBook(readers.read_sub_rules(st.mapping_file)),
                                  X.mapping)
    except Exception as err:                      # never stop the daily result
        print(f"  Late payment check skipped: {err}")
        return {}
    for d in late.get("received", []):
        hit = c["Bank Reference"] == d["Bank Reference"]
        if not hit.any():
            continue
        if d["Result"] == "not matched":
            c.loc[hit, "Reason"] = f"Possibly the late payment of TR {d['TR']} (SD {d['SD']:%d %b}), but: {d['Checks']}"
            continue
        c.loc[hit, "Recon Status"] = f"Late payment – TR {d['TR']} (SD {d['SD']:%d %b})"
        c.loc[hit, "Matched Trans Number(s)"] = d["TR"]
        c.loc[hit, "Reason"] = d["Checks"] + ("" if d["Result"] == "matched" else f" | {d['Action']}")
        c.loc[hit, "_color"] = "matched" if d["Result"] == "matched" else "review"
    return late


def dnr_payments(st: Settings, sd, bank_statement, red_trades, sub, red_rules) -> dict:
    """Held-back redemptions of an earlier SD paid today – shown on the Late Payments sheet."""
    try:
        from run_close import earlier_final_reader
        found = readers.find_outstanding_files(st.outstanding_folder)
        holidays = sub.ext.inputs.holidays if sub.ext is not None else readers.read_fund_holidays(st.fund_holiday_files)
        vd, path, _ = checks.check_outstanding(found, st.outstanding_folder, sd, holidays.public)
        rows = osfile.read_rows(path)
        debits = bank_statement[(bank_statement["Data Type"] == "Detail Debits") & (bank_statement["As of Date"] == sd)]
        used = {str(v).strip().upper() for v in red_trades["Remarks (Net amount)"] if v is not None and str(v).strip()}
        tee = sub.ext.inputs.tee if sub.ext is not None else None
        earlier = earlier_final_reader(st)
        return LT_find_dnr(sd, rows, debits, used, tee, red_rules, lambda d: earlier(d, "Redemption"))
    except Exception as err:                      # never stop the daily result
        print(f"  Held-back redemption check skipped: {err}")
        return {}


def main():
    args = sys.argv[1:]
    use_db = "--no-db" not in args
    args = [a for a in args if a != "--no-db"]
    config = None
    if "--config" in args:
        i = args.index("--config")
        config = Path(args[i + 1])
        config = config if config.is_absolute() else PROJECT_DIR / config
        del args[i:i + 2]
    sd = parse_sd(args[0] if args else input("Settlement date SD (e.g. 2026-11-13): "))
    print(f"\n=== the engine – SD {sd:%d %b %Y} ===")
    st = Settings(config) if config else Settings()
    paths = new_module_paths(config or PROJECT_DIR / "config.ini")
    pr_file = st.pr_file(sd)
    checks.check_pr_file_exists(pr_file)
    print("Reading P&R ...")
    pr = readers.read_pr_sheets(pr_file, ["Redemption", "Subscription"])
    pr_red, pr_sub = pr["Redemption"], pr["Subscription"]
    print("Reading Bank Statement ...")
    bank_statement = readers.read_bank_statement(st.bank_statement_file)
    red_rules = readers.read_red_rules(st.mapping_file)
    cycles = readers.read_fund_cycles(st.fund_matrix_file, st.fund_matrix_sheets)
    check_results = [
        ("All P&R Redemption trades have the same SD", checks.check_single_sd(pr_red.trades, sd, "Redemption")),
        ("Bank Statement report contains As of Date = SD", checks.check_bank_statement_has_sd(bank_statement, sd)),
    ]
    print("Redemption matching ...")
    trades, groups = reconcile_redemption(pr_red.trades, pr_sub.trades, bank_statement, red_rules, cycles, sd)
    sub = run_subscription(st, sd, pr_sub, pr_red, bank_statement, paths)
    ext = sub.ext
    late = late_payments(st, sd, sub)
    dnr = dnr_payments(st, sd, bank_statement, trades, sub, red_rules)
    if dnr and any(dnr.values()):
        late = dict(late or {}, dnr=dnr)

    output_file = st.output_file(sd)
    inputs = [("P&R Record", pr_file), ("Bank Statement", st.bank_statement_file), ("Dealer Mapping", st.mapping_file),
              ("Fund Matrix", st.fund_matrix_file)] + ([("Mapping for the new modules", paths["new_mapping_file"])]
                                                       if paths["new_mapping_file"] else [])
    try:
        output_file.parent.mkdir(parents=True, exist_ok=True)
        write_report(output_file, sd, check_results, inputs, pr_red, trades, groups, sub)
        if ext is not None:
            add_module_sheets(output_file, ext)
        if late:
            add_late_to_result(output_file, late)
    except PermissionError:
        raise ReconError(f"Cannot save the result file – is it open in Excel?\n  {output_file}")
    if use_db and paths["database"]:
        from recon.db import RunStore
        store = RunStore(paths["database"])
        run_id = store.save_run(sd, VERSION, inputs + sub.inputs, trades, groups, sub, ext)
        store.close()
        print(f"Saved to database: run {run_id} ({paths['database'].name})")

    print("\nRedemption:")
    for status, n in trades["Status"].value_counts().items():
        print(f"  {status:<40s} {n:>4d}")
    if sub.result is not None:
        print("\nSubscription:")
        for status, n in sub.result.trades["Status"].value_counts().items():
            print(f"  {status:<40s} {n:>4d}")
    else:
        print(f"\n✗ Subscription did not run: {sub.error}")
    print(f"\nResult saved: {output_file}\n")


if __name__ == "__main__":
    try:
        main()
    except ReconError as err:
        print(f"\n✗ Stopped: {err}\n")
        sys.exit(1)
