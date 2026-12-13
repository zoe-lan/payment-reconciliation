"""
earlier.py — was a trade of an earlier SD reconciled? Used for the line status on the Platform A / Platform B Breakdown
and CPF Listing sheets.

Order:
  1. the database (data/recon.db): latest run of that SD that is not superseded → status Reconciled = done
  2. the database says something else, or has no run for that SD → that day's P&R: Remarks with a bank ref
     (or "Rejection") = done. The database only knows the program's result, not refs filled in by hand later.
  3. otherwise "Earlier SD – not reconciled"
"""
import re
import sqlite3
from pathlib import Path

from .. import statuses as S
from ..text_utils import clean_spaces, is_blank
from .common import fmt

BANK_REF = re.compile(r"^\d{7}D[0-9A-Z]{4}$")


class EarlierResults:
    def __init__(self, db_path=None, pr_file_of=None, pr_tables: dict = None):
        """
        db_path     database file (None = do not use the database)
        pr_file_of  function SD → path of that day's P&R workbook
        pr_tables   {SD: P&R Subscription trades} already read (backtest)
        """
        self.db_path = Path(db_path) if db_path else None
        self.pr_file_of = pr_file_of
        self.pr_tables = dict(pr_tables or {})
        self.notes = {}                 # {SD: what was used} – shown on the Summary page
        self._db_error = ""

    # -- database -------------------------------------------------------
    def _db(self, trans, sd):
        if self.db_path is None or not self.db_path.exists() or self._db_error:
            return None
        try:
            con = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
            row = con.execute(
                "SELECT t.status, t.remarks, r.run_id FROM trade t JOIN run r ON t.run_id = r.run_id "
                "WHERE r.sd = ? AND r.superseded_by IS NULL AND t.side = 'Subscription' AND t.trans_number = ? "
                "ORDER BY r.run_id DESC LIMIT 1", (sd.isoformat(), int(trans))).fetchone()
            con.close()
            return row
        except sqlite3.Error as err:
            self._db_error = str(err)
            return None

    # -- P&R ------------------------------------------------------------
    def _pr(self, sd):
        if sd in self.pr_tables:
            return self.pr_tables[sd]
        table = None
        if self.pr_file_of is not None:
            path = self.pr_file_of(sd)
            if path is not None and Path(path).exists():
                from ..readers import read_pr_sheets
                try:
                    table = read_pr_sheets(Path(path), ["Subscription"])["Subscription"].trades
                    self.notes[sd] = f"P&R used: {Path(path).name}"
                except Exception as err:               # unreadable file: report and go on
                    self.notes[sd] = f"P&R for SD {fmt(sd)} could not be read ({err})"
            else:
                self.notes[sd] = f"P&R for SD {fmt(sd)} not found ({Path(path).name if path else 'no folder'})"
        self.pr_tables[sd] = table
        return table

    def _closing(self, trans, sd):
        """Final P&R status saved by the closing run, or a late payment received later."""
        if self.db_path is None or not self.db_path.exists() or self._db_error:
            return None
        try:
            con = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
            have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            out = None
            if "late_receipt" in have:
                r = con.execute("SELECT bank_ref, received_sd FROM late_receipt WHERE trans_number = ? AND confirmed = 1 "
                                "ORDER BY id DESC LIMIT 1", (int(trans),)).fetchone()
                if r:
                    out = ("late", r)
            if out is None and "final_status" in have:
                r = con.execute("SELECT pr_status, remarks FROM final_status WHERE sd = ? AND trans_number = ? "
                                "ORDER BY id DESC LIMIT 1", (sd.isoformat(), int(trans))).fetchone()
                if r:
                    out = ("final", r)
            con.close()
            return out
        except sqlite3.Error:
            return None

    def status(self, trans, sd) -> tuple:
        """(line status, detail) for a trade whose SD is before today."""
        c = self._closing(trans, sd)
        if c is not None:
            kind, r = c
            if kind == "late":
                return S.ROW_RECONCILED_EARLIER, f"SD {fmt(sd)}: received later ({r[1]}, {r[0]})"
            if r[0] in (S.RECONCILED, S.REJECTED):
                return S.ROW_RECONCILED_EARLIER, f"SD {fmt(sd)}: final P&R {r[0]} ({r[1] or ''})"
        row = self._db(trans, sd)
        db_text = ""
        if row is not None:
            status, remarks, run_id = row
            if status in (S.RECONCILED, S.REJECTED):
                return S.ROW_RECONCILED_EARLIER, f"SD {fmt(sd)}: database run {run_id} – Reconciled ({remarks or ''})"
            db_text = f"database run {run_id}: {status}"
        table = self._pr(sd)
        if table is not None and len(table):
            hit = table[table["Trans Number"].astype(str).str.replace(r"\.0$", "", regex=True) == str(int(trans))]
            if len(hit):
                remark = hit.iloc[0].get("Remarks (Net amount)")
                text = "" if is_blank(remark) else clean_spaces(remark)
                if BANK_REF.match(text.upper()) or text.upper() in ("REJECTION", "REJECTED"):
                    return S.ROW_RECONCILED_EARLIER, f"SD {fmt(sd)}: P&R Remarks {text}" + \
                        (f" ({db_text})" if db_text else "")
                pr_text = f"P&R Remarks {'empty' if not text else repr(text)}"
            else:
                pr_text = "trade not in that day's P&R"
        else:
            pr_text = self.notes.get(sd, f"P&R for SD {fmt(sd)} not available")
        return S.ROW_EARLIER_NOT_RECONCILED, f"SD {fmt(sd)}: " + "; ".join(x for x in (db_text, pr_text) if x)
