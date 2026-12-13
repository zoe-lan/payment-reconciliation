"""
tee.py — Transaction Extract Extended ("TEE"), the system's own list of trades.

The team exports it every morning (about one month of trade dates). Each file is a snapshot; the file name
carries the export time, e.g. NWSTRNEXTRACTEXTEND20261020042116 = 20 Oct 2026 04:21.

How the modules use it:
  * latest snapshot (on or before the run date) → is the trade still there, fund / TD / amounts, reversal rows
  * earliest snapshot that contains the trade → its SD. After money for a CPF/SRS
    trade arrives early, later snapshots show the arrival date as SD; the first snapshot still shows the real SD.
  * "found in the extract" follows one standard for every module: not reversed and every
    listed field equal (see common.tee_differences)
Files that are not this report (e.g. NWSTBEXTENDED… trial balance) are skipped: the header must have "Trans Number".

Reading:
  * only files whose export time falls inside the date window are opened (the time is in the file name)
  * each file is read once; its rows are kept in data/cache in plain Python form (works with any pandas version),
    keyed by the file's name, size and time; entries for files no longer in the folder are removed after each run
"""
import pickle
import re
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from ..text_utils import clean_spaces

FILE_TS = re.compile(r"(\d{14})")
SUBSCRIPTION_TYPES = ("PURCHASE", "PAC")      # PAC = regular savings plan purchase (RSP / GIRO)
KEEP = ["Trans Number", "Trans Type Desc", "Account #", "Dealer Account Number", "Registration Agent Code",
        "CPF Invt/SRS A/c No", "Account Name", "Fund", "Fund Name", "ISIN", "Currency", "Trade Date",
        "Settlement Date", "Gross Amount", "Net Amount", "Units", "Reversal Code Description",
        # v0.4 closing: reversal date, dealer name, commission check, PAC
        "Transaction Process Date", "Dealer Code", "Dealer Name", "Direct or Wire", "Trans Type",
        "Dealer %", "Dealer $", "Promoter $", "Redemption Fee %", "Redemption Fee Amount"]
CACHE_FILE = "tee_v4.pkl"
KEEP_TYPES = SUBSCRIPTION_TYPES + ("REDEMPTION",)      # v0.4: redemptions too (redemption fee for the commission check)


def snapshot_time(path: Path):
    m = FILE_TS.search(path.name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
    except ValueError:
        return None


def read_tee_file(path: Path) -> pd.DataFrame:
    raw = pd.read_excel(path, header=None, nrows=15)
    hdr = next((i for i in range(len(raw)) if "Trans Number" in [clean_spaces(v) for v in raw.iloc[i]]), None)
    if hdr is None:
        return None
    df = pd.read_excel(path, header=hdr)
    df.columns = [clean_spaces(c) for c in df.columns]
    df = df[pd.to_numeric(df["Trans Number"], errors="coerce").notna()].copy()
    for c in KEEP:
        if c not in df.columns:
            df[c] = None
    df = df[KEEP]
    df["Trans Number"] = df["Trans Number"].astype(int)
    for c in ("Trade Date", "Settlement Date", "Transaction Process Date"):
        df[c] = pd.to_datetime(df[c], errors="coerce").dt.date
    for c in ("Gross Amount", "Net Amount", "Units", "Dealer $", "Promoter $", "Redemption Fee Amount"):
        df[c] = pd.to_numeric(df[c], errors="coerce").round(2)
    for c in ("Trans Type Desc", "Dealer Account Number", "Registration Agent Code", "Fund", "Currency", "ISIN",
              "CPF Invt/SRS A/c No", "Account #", "Dealer Code", "Direct or Wire", "Dealer %", "Redemption Fee %"):
        df[c] = df[c].map(lambda v: clean_spaces(v).upper())
    df["Account #"] = df["Account #"].str.replace(r"\.0$", "", regex=True)
    df["Reversal Code Description"] = df["Reversal Code Description"].map(clean_spaces)
    df["Reversed"] = df["Reversal Code Description"] != ""
    return df[df["Trans Type Desc"].isin(KEEP_TYPES)].reset_index(drop=True)   # purchases (+ redemptions since v0.4)


def _to_plain(df):
    """DataFrame → plain dict of lists (a pickle of this reads back under any pandas version)."""
    if df is None:
        return None
    def plain(v):
        if v is None or v is pd.NaT or (isinstance(v, float) and v != v):
            return None
        return v.item() if hasattr(v, "item") else v
    return {c: [plain(v) for v in df[c].tolist()] for c in df.columns}


def _from_plain(d):
    if d is None:
        return None
    return pd.DataFrame(d)


class TeeStore:
    """All snapshots available on the run date (inside the window), with quick look-ups by Trans Number."""

    def __init__(self, snapshots: list, until: date = None, since: date = None):
        """snapshots = [(datetime, DataFrame, file path), ...]"""
        self.files = []
        frames = []
        for ts, df, path in sorted(snapshots, key=lambda x: x[0]):
            if until is not None and ts.date() > until:
                continue
            if since is not None and ts.date() < since:
                continue
            self.files.append((ts, path))
            frames.append(df.assign(_ts=ts))
        self.rows = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=KEEP + ["Reversed", "_ts"])
        for c in KEEP:
            if c not in self.rows.columns:
                self.rows[c] = None
        live = self.rows[~self.rows["Reversed"].astype(bool)] if len(self.rows) else self.rows
        self.latest = live.sort_values("_ts").drop_duplicates("Trans Number", keep="last").set_index("Trans Number") \
            if len(live) else pd.DataFrame()
        self.first = live.sort_values("_ts").drop_duplicates("Trans Number", keep="first").set_index("Trans Number") \
            if len(live) else pd.DataFrame()
        rev = self.rows[self.rows["Reversed"].astype(bool)] if len(self.rows) else self.rows
        self.reversals = rev.drop_duplicates("Trans Number", keep="last").set_index("Trans Number") \
            if len(rev) else pd.DataFrame()

    @property
    def available(self) -> bool:
        return bool(self.files)

    def trade(self, trans) -> dict:
        """Latest row of a trade that is not reversed, plus 'SD (first snapshot)'; None when not found."""
        try:
            trans = int(trans)
        except (TypeError, ValueError):
            return None
        if not len(self.latest) or trans not in self.latest.index:
            return None
        if len(self.reversals) and trans in self.reversals.index:       # reversed = not found
            return None
        row = self.latest.loc[trans].to_dict()
        row["Trans Number"] = trans
        first = self.first.loc[trans]
        row["SD (first snapshot)"] = first["Settlement Date"]
        row["First snapshot"] = first["_ts"]
        return row

    def reversal(self, trans) -> str:
        """Reversal reason ("Insufficient funds" …) or '' when the trade has not been reversed."""
        trans = int(trans)
        if len(self.reversals) and trans in self.reversals.index:
            return self.reversals.loc[trans, "Reversal Code Description"] or "reversed"
        return ""

    def purchases(self, dealer_accounts=None) -> pd.DataFrame:
        """Latest view of purchases that are not reversed (optionally for some dealer accounts)."""
        if not len(self.latest):
            return pd.DataFrame(columns=KEEP + ["SD (first snapshot)"])
        p = self.latest[self.latest["Trans Type Desc"].isin(SUBSCRIPTION_TYPES)].copy()
        p["Trans Number"] = p.index
        p["SD (first snapshot)"] = self.first.loc[p.index, "Settlement Date"].values
        if len(self.reversals):
            p = p[~p.index.isin(self.reversals.index)]
        if dealer_accounts:
            p = p[p["Dealer Account Number"].isin([a.upper() for a in dealer_accounts])]
        return p.reset_index(drop=True)

    def missing_days(self, days: list) -> list:
        """Working days (from the given list) with no snapshot exported that morning."""
        have = {ts.date() for ts, _ in self.files}
        return [d for d in days if d not in have]


def load_snapshots(folder: Path, cache_dir: Path = None, since: date = None, until: date = None,
                   progress=None) -> list:
    """
    Read the TEE files in the folder (and sub-folders) whose export time is inside [since, until].
    Returns [(datetime, DataFrame, path), ...]. Parsed files are cached (see module note).
    """
    if folder is None or not Path(folder).exists():
        return []
    folder = Path(folder)
    cache_file = Path(cache_dir) / CACHE_FILE if cache_dir else None
    cache = {}
    if cache_file and cache_file.exists():
        try:
            cache = pickle.loads(cache_file.read_bytes())
        except Exception:
            cache = {}
    out, keep, changed, new, in_window = [], set(), False, 0, 0
    for p in sorted(folder.rglob("*")):
        if p.suffix.lower() not in (".xls", ".xlsx") or p.name.startswith("~$"):
            continue
        ts = snapshot_time(p)
        if ts is None:
            continue
        st = p.stat()
        key = f"{p.relative_to(folder).as_posix()}|{st.st_size}|{int(st.st_mtime)}"
        keep.add(key)
        if (since is not None and ts.date() < since) or (until is not None and ts.date() > until):
            continue
        in_window += 1
        if key not in cache:
            cache[key] = _to_plain(read_tee_file(p))
            changed, new = True, new + 1
        df = _from_plain(cache[key])
        if df is not None:
            out.append((ts, df, p))
    stale = [k for k in cache if k not in keep]
    for k in stale:                                   # files removed from the folder: drop their cache entries
        del cache[k]
    if cache_file and (changed or stale):
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_bytes(pickle.dumps(cache))
    if progress:
        progress(f"Transaction Extract Extended: {len(out)} file(s) in the date window ({new} newly read, "
                 f"{in_window - new} from cache)")
    return out
