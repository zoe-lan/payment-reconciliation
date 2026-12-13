"""
apply.py — load the new modules' inputs, run them, and write their results into the Subscription result.

Order for one SD:
  1. load inputs (transaction extract snapshots inside the date window, listings, rejections, breakdowns, mapping)
  2. the engine runs Subscription with the Platform C hooks (PlatformCChecks)
  3. agent_bank.run and breakdown.run take over the CPF/SRS and Platform A / Platform B trades
  4. merge: trade rows, group rows, Bank Statement credits sheet (colours)
"""
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

from .. import statuses as S
from ..subscription import SUB_RESULT_COLUMNS, prepare_credits
from . import agent_bank, breakdown, sources, tee
from .common import (ExtInputs, LOOKBACK_WORKING_DAYS, fmt, minus_working_days, money, next_working_day, r2)
from .mapping import read_new_mapping

TEE_WINDOW = 20            # working days of transaction-extract snapshots read (SD from the first snapshot)
LISTING_TD_WINDOW = 25     # working days of listing trade dates kept (same as agent_bank.LISTING_WINDOW)


def load_inputs(paths: dict, sd: date, bank_statement: pd.DataFrame, outstanding, outstanding_vd, holidays, funds,
                cache_dir: Path = None, snapshots=None, listings=None, rejections=None, breakdowns=None,
                earlier=None, progress=None) -> ExtInputs:
    """
    paths = {"tee_folder", "listing_folders" (list), "rejection_folder", "platform_a_folder", "platform_b_folder",
             "new_mapping_file"}. The optional arguments let the backtest pass inputs it has already read.
    Only files inside the date windows are opened; see tee.py / sources.py.
    """
    run_date = next_working_day(sd, holidays.public)
    tee_since = minus_working_days(sd, TEE_WINDOW, holidays.public)
    bd_since = minus_working_days(sd, LOOKBACK_WORKING_DAYS, holidays.public)
    listing_since = minus_working_days(sd, LISTING_TD_WINDOW, holidays.public)
    problems, files = [], {}
    snaps = snapshots if snapshots is not None else tee.load_snapshots(paths.get("tee_folder"), cache_dir,
                                                                       tee_since, run_date, progress)
    store = tee.TeeStore(snaps, until=run_date, since=tee_since)
    files["Transaction Extract Extended"] = (f"{len(store.files)} snapshot(s) {store.files[0][0]:%d %b} – "
                                             f"{store.files[-1][0]:%d %b %Y %H:%M}" if store.files else "none found")
    recent = [minus_working_days(run_date, n, holidays.public) for n in range(LOOKBACK_WORKING_DAYS - 1, -1, -1)]
    missing = store.missing_days(recent)
    if store.files and missing:
        problems.append("Transaction Extract Extended missing for: " + ", ".join(fmt(d) for d in missing) +
                        " – keep the daily files (SD is taken from the first snapshot that has the trade)")
    if listings is None:
        listings, p = sources.read_listings(paths.get("listing_folders", []), cache_dir, listing_since, progress)
        problems += p
    if len(listings):                       # trade dates inside the window (and not after the run date)
        listings = listings[(listings["TD"] >= listing_since) & (listings["TD"] <= run_date)]
    if rejections is None:
        rejections, p = sources.read_rejections(paths.get("rejection_folder"), cache_dir, progress)
        problems += p
    if breakdowns is None:
        a, p1 = sources.read_platform_a(paths.get("platform_a_folder"), cache_dir, bd_since, run_date, progress)
        b, p2 = sources.read_platform_b(paths.get("platform_b_folder"), cache_dir, bd_since, run_date, progress)
        breakdowns = pd.concat([x for x in (a, b) if len(x)], ignore_index=True) if len(a) or len(b) else pd.DataFrame()
        problems += p1 + p2
    files["CPF/SRS listings"] = (f"{len(listings)} purchase row(s) from {listings['File'].nunique()} PDF(s), "
                                 f"TD {fmt(listings['TD'].min())} – {fmt(listings['TD'].max())}"
                                 if len(listings) else "none found")
    files["Rejection advices"] = f"{len(rejections)} rejection(s)"
    if len(breakdowns):
        for dealer, g in breakdowns.groupby("Dealer"):
            files[f"{dealer} breakdowns"] = (f"{g['Document'].nunique()} payment day(s) "
                                             f"{fmt(g['Pay Date'].min())} – {fmt(g['Pay Date'].max())}")
    else:
        files["Breakdowns"] = "none found"
    credits = prepare_credits(bank_statement, sd)
    credits = credits[~credits["Collection"]]
    return ExtInputs(sd=sd, run_date=run_date, credits=credits, outstanding=outstanding, outstanding_vd=outstanding_vd,
                     holidays=holidays, funds=funds, tee=store, listings=listings, rejections=rejections,
                     breakdowns=breakdowns, mapping=read_new_mapping(paths.get("new_mapping_file")),
                     files=files, problems=problems, earlier=earlier)


@dataclass
class ExtOutput:
    modules: list = field(default_factory=list)        # [ModuleResult, ...]
    inputs: ExtInputs = None
    platform_c: object = None                           # PlatformCChecks (first-day payments for the colours)


def _items(xs) -> str:
    return "; ".join(f"{'TXN ' + str(t) if t else 'line'} {money(a)} SD {fmt(s) if s else '(not in extract)'}"
                     for t, s, a in xs)


def _credit_colour(p: dict) -> tuple:
    """
    (colour, Recon Status prefix, reason detail) for a payment credit of today.
    Colour by the status of today's trades on it: any trade of today without this ref (Unmatched,
    Name Mismatch …) → white; part left for a later SD → orange; Pending Review → green; all Reconciled → yellow.
    Nothing used today → white (advance payment only, or a late payment for an earlier SD).
    """
    advance = r2(sum(a for _, _, a in p["later"]))
    earlier = r2(sum(a for _, _, a in p["earlier"]))
    statuses = list(p["today_status"]) + [st for _, st in p["unconfirmed"]]
    used_today = bool(statuses)
    colour = S.credit_colour(statuses, advance > 0.005, used_today)
    parts = []
    if p["today"]:
        parts.append(f"used today {money(p['today'])}")
    if p["unconfirmed"]:
        parts.append("not confirmed today: " + "; ".join(f"TXN {t} ({st})" for t, st in p["unconfirmed"]))
    if advance > 0.005:
        parts.append(f"advance payment {money(advance)} left for {_items(p['later'])}")
    if earlier > 0.005:
        parts.append(f"late payment {money(earlier)} for an earlier SD: {_items(p['earlier'])}")
    if colour == "white":
        prefix = ("Not confirmed" if p["unconfirmed"] or any(s not in (S.RECONCILED, S.PENDING_REVIEW)
                                                              for s in p["today_status"])
                  else "Advance payment" if advance > 0.005 else "Late payment" if earlier > 0.005 else "Not matched today")
    else:
        prefix = {"partial": "Partly used", "review": S.PENDING_REVIEW, "matched": S.RECONCILED}[colour]
    return colour, prefix, "; ".join(parts)


def apply_modules(result, X: ExtInputs, platform_c=None) -> ExtOutput:
    """Run the agent bank and breakdown modules on the engine's Subscription result and merge them in."""
    trades = result.trades
    used = {}
    if len(result.groups):
        for _, gr in result.groups.iterrows():
            if gr.get("Status") in (S.RECONCILED, S.PENDING_REVIEW, S.NAME_MISMATCH) and gr.get("Remarks (Net amount)"):
                used[gr["Remarks (Net amount)"]] = gr["Group ID"]
        for _, gr in result.groups.iterrows():         # Name Mismatch: the bank entry kept for it (Remarks blank)
            if gr.get("Status") == S.NAME_MISMATCH and isinstance(gr.get(S.RESERVED_REF), str) and gr.get(S.RESERVED_REF):
                used[gr[S.RESERVED_REF]] = gr["Group ID"]
    X.used_refs = set(used)
    manual = trades[trades["Status"].isin([S.MANUAL_CPF, S.MANUAL_BREAKDOWN])]
    out = ExtOutput(inputs=X, platform_c=platform_c)
    for mod in (agent_bank, breakdown):
        res = mod.run(manual, X)
        X.used_refs |= set(res.payments) | set(res.held)
        out.modules.append(res)
        X.problems += [p for p in res.problems if p not in X.problems]
        for idx, r in res.trades.items():
            for col in SUB_RESULT_COLUMNS:
                if col in r:
                    trades.at[idx, col] = r[col]
    # anything the modules could not take (should not happen): never leave the old Manual statuses
    left = trades["Status"].isin([S.MANUAL_CPF, S.MANUAL_BREAKDOWN])
    for idx in trades.index[left]:
        trades.at[idx, "Status"] = S.UNMATCHED
        trades.at[idx, "Reason"] = S.label(S.AMOUNT_NOT_FOUND, "not handled by the new modules (check the mapping "
                                           "sheets Agent_Payer_Rules / Breakdown_Dealers)")
    # groups
    rows = [g for m in out.modules for g in m.groups]
    if rows:
        add = pd.DataFrame([{k: v for k, v in g.items() if k != "_index"} for g in rows])
        result.groups = pd.concat([result.groups, add], ignore_index=True) if len(result.groups) else add
    # Bank Statement credits sheet (credits of today), colour by status: yellow =
    # Reconciled and used up today, green = Pending Review, orange = part used today and the rest is advance payment,
    # white = Unmatched / Name Mismatch / Manual / not matched / advance payment only; white > orange > green > yellow
    if result.credits is not None and len(result.credits):
        c = result.credits
        manual_label = c["Recon Status"].astype(str).str.startswith(("Manual", "Manual dealer"))
        c.loc[manual_label, "Recon Status"] = "Not matched today"
        c.loc[manual_label, "Reason"] = "Not used for SD trades (often an advance payment for a later SD)"
        for m in out.modules:
            for ref, p in m.payments.items():
                hit = c["Bank Reference"] == ref
                if not hit.any():
                    continue
                name, tns, docs = m.credits.get(ref, ("", [], ""))
                colour, prefix, detail = _credit_colour(p)
                tn_text = ", ".join(dict.fromkeys(p["today_tns"]))
                c.loc[hit, "Recon Status"] = f"{prefix} – {name}"
                c.loc[hit, "Matched Trans Number(s)"] = tn_text or None
                c.loc[hit, "Reason"] = f"{'; '.join(p['docs'])}: {detail}"
                c.loc[hit, "_color"] = colour
            for ref, (name, tns, text) in m.held.items():      # kept for a Name Mismatch → white
                hit = c["Bank Reference"] == ref
                if hit.any():
                    c.loc[hit, "Recon Status"] = f"{S.NAME_MISMATCH} – suggested, please confirm – {name}"
                    c.loc[hit, "Matched Trans Number(s)"] = ", ".join(tns) or None
                    c.loc[hit, "Reason"] = text
                    c.loc[hit, "_color"] = "white"
        if platform_c is not None:
            for ref, (used_today, later) in platform_c.partial.items():
                hit = (c["Bank Reference"] == ref) & c["_color"].isin(["matched", "review"])   # orange > green
                if hit.any():
                    adv = r2(sum(a for _, _, a in later))
                    c.loc[hit, "_color"] = "partial"
                    c.loc[hit, "Reason"] = c.loc[hit, "Reason"].astype(str) + \
                        f" | used today {money(used_today)}, advance payment {money(adv)} left for " + \
                        "; ".join(f"TXN {t} {money(a)} SD {fmt(s)}" for t, s, a in later)
    return out
