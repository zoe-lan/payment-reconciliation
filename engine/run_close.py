"""
run_close.py — the closing run: run it after the P&R of the SD is final and saved.

    python3 run_close.py 2026-11-20
    python3 run_close.py 2026-11-20 --no-db            (do not save the final statuses to the database)
    python3 run_close.py 2026-09-30 --config hist_config.ini

1. Reads the saved P&R. Every trade's P&R Status must be Reconciled, Credit Not Received or Rejected; otherwise only
   the list of trades that are not final is written (Closing - SD … .xlsx) and nothing else.
2. Runs the matching again (same inputs as run_recon.py) to get the listing / breakdown details.
3. Writes output/Closing - SD … .xlsx (Summary, Platform A Settlement, Commission pages, Bank Credits (Final), Late
   Payments, Changes, CPF Listing / Platform A / Platform B with final statuses) and
   output/Daily Outstanding Report_NWS_VD… - DRAFT.xlsx (a copy of the previous report rolled forward).
"""
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

from recon import checks, readers
from recon import statuses as S
from recon.close import commission as C
from recon.close import final as FN
from recon.close import late as LT
from recon.close import osfile
from recon.close import outstanding as OS
from recon.close import report as RP
from recon.close import settlement as ST
from recon.settings import PROJECT_DIR, Settings, sd_text
from recon.subscription import RuleBook, prepare_credits
from recon.text_utils import clean_spaces
from run_recon import VERSION, ReconError, new_module_paths, parse_sd, run_subscription

PAYEE_DEFAULT = "NORTHWIND ASSET MANAGEMENT"


def close_settings(config_file: Path) -> dict:
    import configparser
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(config_file, encoding="utf-8")
    c = cfg["closing"] if cfg.has_section("closing") else {}

    def p(key):
        text = (c.get(key, "") or "").strip()
        if not text:
            return None
        path = Path(text)
        return (path if path.is_absolute() else PROJECT_DIR / path).resolve()
    return {"broker_fee_folder": p("broker_fee_folder"), "payee": (c.get("manager_payee", "") or PAYEE_DEFAULT).strip()}


def module_later(ext) -> dict:
    out = {}
    if ext is None:
        return out
    for m in ext.modules:
        for ref, p in m.payments.items():
            if p.get("later"):
                out[ref] = list(p["later"])
    nav = ext.platform_c
    if nav is not None:
        for ref, (_, later) in getattr(nav, "partial", {}).items():
            out.setdefault(ref, list(later))
    return out


def prev_month_amounts(rows: pd.DataFrame) -> dict:
    out = {}
    for _, r in rows[rows["Section"] == osfile.DNR].iterrows():
        m = OS.MONTH_ROW.match(clean_spaces(r["Description"]))
        if m and r["Currency"] == "SGD":
            mon = datetime.strptime(f"{m.group(2)} {m.group(3)}", "%b %Y")
            kind = "rfee" if clean_spaces(r["Description"]).upper().startswith("NWDD") else "broker"
            out.setdefault((mon.year, mon.month), {})[kind] = round(float(r["Amount"] or 0), 2)
    return out


def credits_final(sd, credits: pd.DataFrame, used: dict, who: dict, os_res, late: dict, confirmed: set) -> dict:
    """Bank Credits (Final) rows per currency, coloured by the final result."""
    alloc, fill = set(), set()
    for cur, sec, action, ref, amt, det in os_res.changes:
        if action.startswith("new – TO FILL"):
            fill.add(str(ref).upper())
        elif action.startswith("new –") and "advance" in action:
            alloc.add(str(ref).upper())
    late_by_ref = {d["Bank Reference"]: d for d in late.get("received", []) if d["Result"] in ("matched", "review")}
    out = {}
    for cur in ("SGD", "USD"):
        rows = []
        for _, c in credits[(credits["As of Date"] == sd) & (credits["Currency"] == cur)].iterrows():
            ref = clean_spaces(c["Bank Reference"]).upper()
            amount = round(float(c["Amount"]), 2)
            u = round(used.get(ref, 0.0), 2)
            if bool(c["Collection"]):
                st, colour, det = "Collection Account", "grey", "Transfer from the custodian to pay redemptions"
            elif c["Bank Reference"] in late_by_ref:
                d = late_by_ref[c["Bank Reference"]]
                ok = d["Result"] == "matched" or set(d["trs"]) <= confirmed
                st, colour = ("Late payment received" if ok else "Late payment – to confirm"), ("yellow" if ok else "white")
                det = f"TR {d['TR']} (SD {d['SD']:%d %b}); {d['Action']}"
            elif u and abs(u - amount) < 0.005:
                st, colour, det = "Reconciled", "yellow", "used up today"
            elif u and ref in alloc:
                st, colour, det = "Partly used", "orange", f"used today {u:,.2f}; {amount - u:,.2f} in the Outstanding Report"
            elif ref in alloc:
                st, colour, det = "Advance payment", "blue", "whole credit in the Outstanding Report"
            elif ref in fill:
                st, colour, det = "To fill", "white", "advance payment – Fund / TD / SD to fill in the draft (yellow)"
            elif u:
                st, colour, det = "Check", "white", f"used today {u:,.2f} of {amount:,.2f}"
            else:
                st, colour, det = "Check", "white", "not used and not in the Outstanding Report"
            rows.append({"Final Status": st, "Trans Number(s)": ", ".join(who.get(ref, [])), "Detail": det,
                         "As of Date": c["As of Date"], "Amount": amount, "Bank Reference": c["Bank Reference"],
                         "Payer": c.get("Payer"), "Text": c.get("Text"), "_fill": RP._fill(colour)})
        out[cur] = rows
    return out


def earlier_final_reader(st):
    """sd, tab → that SD's P&R with Final Status / Final Remarks (None when the file is not in the folder)."""
    cache = {}

    def read(sd, side):
        if (sd, side) not in cache:
            path = st.pr_file(sd)
            table = None
            if Path(path).exists():
                try:
                    table = FN.read_final(readers.read_pr_sheets(path, [side])[side], side)[0]
                except Exception:                  # unreadable: treated as missing
                    table = None
            cache[(sd, side)] = table
        return cache[(sd, side)]
    return read


def run_close(sd, config=None, use_db=True, prev_os_path=None, quiet=False):
    say = (lambda *a: None) if quiet else print
    config_file = config or PROJECT_DIR / "config.ini"
    st = Settings(config) if config else Settings()
    paths = new_module_paths(config_file)
    cs = close_settings(config_file)
    pr_file = st.pr_file(sd)
    checks.check_pr_file_exists(pr_file)
    say("Reading the saved P&R ...")
    pr = readers.read_pr_sheets(pr_file, ["Redemption", "Subscription"])
    pr_red, pr_sub = pr["Redemption"], pr["Subscription"]
    fsub, bad1 = FN.read_final(pr_sub, "Subscription")
    fred, bad2 = FN.read_final(pr_red, "Redemption")
    closing_file = st.output_folder / f"Closing - SD {sd_text(sd)}.xlsx"
    if bad1 or bad2:
        RP.write_not_final(closing_file, sd, bad1 + bad2)
        say(f"\n✗ {len(bad1) + len(bad2)} trade(s) are not final – nothing else produced. List: {closing_file}\n")
        return {"closing": closing_file, "not_final": bad1 + bad2}
    return close_with(sd, st, paths, cs, pr_file, pr_sub, pr_red, fsub, fred, closing_file, use_db, say,
                      prev_os_path=prev_os_path)


def close_with(sd, st, paths, cs, pr_file, pr_sub, pr_red, fsub, fred, closing_file, use_db, say,
               bank_statement=None, prev_os_path=None, sub_out=None, earlier_pr=None):
    say("Reading Bank Statement ...")
    bank_statement = bank_statement if bank_statement is not None else readers.read_bank_statement(st.bank_statement_file)
    say("Matching again (for the listing / breakdown details) ...")
    sub = sub_out if sub_out is not None else run_subscription(st, sd, pr_sub, pr_red, bank_statement, paths)
    if sub.result is None:
        raise ReconError(f"Subscription matching did not run: {sub.error}")
    ext = sub.ext
    X = ext.inputs if ext is not None else None
    # final table = the run's trades (Reason, Bank Statement Amount …) + the final status and remarks from the P&R
    t = sub.result.trades.copy()
    fmap = fsub.set_index("excel_row")
    t["Final Status"] = [fmap.at[r, "Final Status"] for r in t["excel_row"]]
    t["Final Remarks"] = [fmap.at[r, "Final Remarks"] for r in t["excel_row"]]
    red = fred
    holidays = X.holidays if X is not None else readers.read_fund_holidays(st.fund_holiday_files)
    found = readers.find_outstanding_files(st.outstanding_folder)
    if prev_os_path is None:
        vd, prev_os_path, _ = checks.check_outstanding(found, st.outstanding_folder, sd, holidays.public)
    prev_rows = osfile.read_rows(prev_os_path)
    recent = [p for d, p in sorted(found.items()) if p != prev_os_path][-15:] + [prev_os_path]
    names = osfile.dealer_names(recent)
    credits = prepare_credits(bank_statement, sd)
    rules = readers.read_sub_rules(st.mapping_file)
    book = RuleBook(rules)
    used, who = OS._used(t)
    late = LT.find_late_payments(sd, prev_rows, credits, set(used), X.tee if X else None, book,
                                 X.mapping if X else None)
    earlier = earlier_pr or earlier_final_reader(st)
    confirmed = set()
    for d in late.get("received", []):
        if d["Result"] == "review" and d["SD"] is not None:
            # green late payment: confirmed when that SD's P&R has the ref AND Status Reconciled
            table = earlier(d["SD"], "Subscription")
            if table is None:
                d["Note"] = f"P&R of SD {d['SD']:%d %b} not in the folder – put it back, or delete the row by hand"
                continue
            for tr in d["trs"]:
                hit = table[table["Trans Number"].astype(str).str.replace(r"\.0$", "", regex=True) == tr]
                if len(hit) and hit.iloc[0]["Final Status"] == S.RECONCILED and \
                        clean_spaces(hit.iloc[0]["Final Remarks"]).upper() == clean_spaces(d["Bank Reference"]).upper():
                    confirmed.add(tr)
    # held-back redemptions (Debit Not Realized) paid today
    debits = bank_statement[(bank_statement["Data Type"] == "Detail Debits") & (bank_statement["As of Date"] == sd)]
    red_used = {clean_spaces(v).upper() for v in red["Final Remarks"] if clean_spaces(v)}
    late["dnr"] = LT.find_dnr_payments(sd, prev_rows, debits, red_used, X.tee if X else None,
                                       readers.read_red_rules(st.mapping_file), lambda d: earlier(d, "Redemption"))
    say("Commission pages ...")
    final_sub = {str(k).replace(".0", ""): v for k, v in zip(t["Trans Number"].astype(str), t["Final Status"])}
    final_red = {str(k).replace(".0", ""): v for k, v in zip(red["Trans Number"].astype(str), red["Final Status"])}
    comm = C.build(sd, pr_sub, pr_red, final_sub, final_red, cs["broker_fee_folder"], X.tee if X else None,
                   prev_month_amounts(prev_rows))
    say("Outstanding Report draft ...")
    ctx = OS.Inputs(sd=sd, prev_path=prev_os_path, prev_rows=prev_rows, sub=t, red=red, credits=credits,
                    bank_statement=bank_statement, public=holidays.public, tee=X.tee if X else None, book=book,
                    funds=X.funds if X else {}, mapping=X.mapping if X else None, module_later=module_later(ext),
                    late=late, late_confirmed=confirmed, names=names, commission=comm.mtd, payee=cs["payee"],
                    dnr=late["dnr"])
    res = OS.build(ctx)
    draft = st.output_folder / f"Daily Outstanding Report_NWS_VD{sd:%d%m%Y} - DRAFT.xlsx"
    OS.write(ctx, res, draft)
    say("Platform A Settlement ...")
    late_ok = [d for d in late.get("received", []) if d["Result"] == "matched" or
               (d["Result"] == "review" and set(d["trs"]) <= confirmed)]
    settle = ST.build(red, t, late_ok, late["dnr"].get("paid", []))
    finals = {str(k).replace(".0", ""): (s, r) for k, s, r in zip(t["Trans Number"].astype(str), t["Final Status"],
                                                                  t["Final Remarks"])}
    views = RP.final_views(ext, finals)
    cf = credits_final(sd, credits, used, who, res, late, confirmed)
    info = {"P&R": pr_file.name, "Previous Outstanding": Path(prev_os_path).name, "Program": VERSION,
            "Run at": f"{datetime.now():%d %b %Y %H:%M}",
            "Broker Fee files": ", ".join(p.name for p in comm.files.values()) or "none found"}
    RP.write_closing(closing_file, sd, info, settle, comm, cf, late, res, views, draft)
    if use_db and paths.get("database"):
        from recon.db import RunStore
        store = RunStore(paths["database"])
        store.save_close(sd, t, red, late, confirmed, res)
        store.close()
    for cur, (cn, dn, cl, diff) in res.totals.items():
        say(f"  {cur}: Credits not received {cn:,.2f} + Debits not realized {dn:,.2f} = {cn + dn:,.2f}; "
            f"closing {cl if cl is None else f'{cl:,.2f}'}; difference {diff}")
    say(f"\nClosing file: {closing_file}\nOutstanding draft: {draft}\n")
    return {"closing": closing_file, "draft": draft, "result": res, "commission": comm, "settle": settle,
            "late": late, "ctx": ctx}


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
    sd = parse_sd(args[0] if args else input("Settlement date SD (e.g. 2026-11-20): "))
    print(f"\n=== the engine closing – SD {sd:%d %b %Y} ===")
    run_close(sd, config, use_db)


if __name__ == "__main__":
    try:
        main()
    except ReconError as err:
        print(f"\n✗ Stopped: {err}\n")
        sys.exit(1)
    except PermissionError as err:
        print(f"\n✗ Cannot save – is a result file open in Excel?\n  {err}\n")
        sys.exit(1)
