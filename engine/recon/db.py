"""
db.py — saves every run to a SQLite database (data/recon.db), following the design in

This first version uses Python's built-in sqlite3 so it runs with no extra package. The table and column names
follow , so moving to SQLAlchemy + Alembic (and later PostgreSQL) for the Flask system keeps the same schema.
A re-run of the same SD adds a new run and marks the earlier one as superseded (history is kept).

Only what reconciliation needs is stored: no National ID, address or joint-owner fields.
The reason is stored in two columns, reason_code (fixed label) and reason (detail), like the result file.
"""
import hashlib
import json
import sqlite3
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from . import statuses as S

SCHEMA = """
CREATE TABLE IF NOT EXISTS run (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    sd TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'run',
    started_at TEXT NOT NULL, program_version TEXT, superseded_by INTEGER,
    maker TEXT, checker TEXT, submitted_at TEXT, approved_at TEXT, balance_check TEXT, notes TEXT
);
CREATE TABLE IF NOT EXISTS input_file (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES run(run_id),
    file_type TEXT, path TEXT, sha256 TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS trade (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES run(run_id),
    side TEXT, excel_row INTEGER, trans_number INTEGER, dealer_account TEXT, registration_agent_code TEXT,
    account_name TEXT, fund TEXT, currency TEXT, trade_date TEXT, settlement_date TEXT,
    gross_amount REAL, net_amount REAL, module TEXT,
    status TEXT, reason_code TEXT, reason TEXT, remarks TEXT, suggested_ref TEXT, group_id TEXT,
    handling TEXT DEFAULT 'auto'
);
CREATE TABLE IF NOT EXISTS match_group (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES run(run_id),
    side TEXT, group_id TEXT, rule TEXT, group_by TEXT, currency TEXT, n_trades INTEGER,
    group_total REAL, status TEXT, reason_code TEXT, reason TEXT, bank_ref TEXT, bank_statement_amount REAL,
    bank_statement_as_of TEXT
);
CREATE TABLE IF NOT EXISTS check_result (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES run(run_id),
    trans_number INTEGER, module TEXT, item TEXT, result TEXT, expected TEXT, actual TEXT, note TEXT
);
CREATE TABLE IF NOT EXISTS source_line (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES run(run_id),
    source_type TEXT, data TEXT
);
CREATE TABLE IF NOT EXISTS bank_entry (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES run(run_id),
    as_of_date TEXT, currency TEXT, amount REAL, bank_reference TEXT, payer TEXT, recon_status TEXT,
    matched_trans TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, user_name TEXT, action TEXT,
    table_name TEXT, record_id TEXT, before_value TEXT, after_value TEXT
);
CREATE TABLE IF NOT EXISTS final_status (
    id INTEGER PRIMARY KEY AUTOINCREMENT, sd TEXT NOT NULL, side TEXT, trans_number INTEGER,
    pr_status TEXT, remarks TEXT, saved_at TEXT
);
CREATE TABLE IF NOT EXISTS late_receipt (
    id INTEGER PRIMARY KEY AUTOINCREMENT, received_sd TEXT NOT NULL, trans_number INTEGER, original_sd TEXT,
    bank_ref TEXT, amount REAL, result TEXT, confirmed INTEGER, saved_at TEXT
);
CREATE TABLE IF NOT EXISTS outstanding_row (
    id INTEGER PRIMARY KEY AUTOINCREMENT, vd TEXT NOT NULL, currency TEXT, section TEXT, data TEXT, saved_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_final_trans ON final_status(trans_number);
CREATE INDEX IF NOT EXISTS ix_trade_run ON trade(run_id);
CREATE INDEX IF NOT EXISTS ix_trade_trans ON trade(trans_number);
CREATE INDEX IF NOT EXISTS ix_run_sd ON run(sd);
"""
ADDED_COLUMNS = [("trade", "reason_code", "TEXT"), ("match_group", "reason_code", "TEXT")]   # v0.2


def _v(x):
    if x is None:
        return None
    if isinstance(x, float) and pd.isna(x):
        return None
    if isinstance(x, (date, datetime, pd.Timestamp)):
        return x.isoformat()[:10] if isinstance(x, date) and not isinstance(x, datetime) else str(x)
    if hasattr(x, "item"):
        return x.item()
    return x


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


class RunStore:
    def __init__(self, db_file: Path):
        db_file.parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(str(db_file))
        self.con.executescript(SCHEMA)
        for table, col, kind in ADDED_COLUMNS:          # databases made by v0.1 get the new columns
            have = [r[1] for r in self.con.execute(f"PRAGMA table_info({table})")]
            if col not in have:
                self.con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")

    def close(self):
        self.con.commit()
        self.con.close()

    def save_run(self, sd: date, version: str, inputs: list, red_trades: pd.DataFrame, red_groups: pd.DataFrame,
                 sub, ext=None, notes: str = "") -> int:
        cur = self.con.cursor()
        cur.execute("INSERT INTO run (sd, started_at, program_version, notes) VALUES (?,?,?,?)",
                    (sd.isoformat(), datetime.now().isoformat(timespec="seconds"), version, notes))
        run_id = cur.lastrowid
        cur.execute("UPDATE run SET superseded_by=? WHERE sd=? AND run_id<>? AND superseded_by IS NULL",
                    (run_id, sd.isoformat(), run_id))
        for name, path in inputs:
            p = Path(str(path))
            cur.execute("INSERT INTO input_file (run_id, file_type, path, sha256) VALUES (?,?,?,?)",
                        (run_id, name, str(path), sha256(p) if p.is_file() else ""))
        if ext is not None:
            for name, detail in ext.inputs.files.items():
                cur.execute("INSERT INTO input_file (run_id, file_type, detail) VALUES (?,?,?)", (run_id, name, detail))
        module_of = {}
        if ext is not None:
            for m in ext.modules:
                for idx in m.trades:
                    module_of[idx] = m.name
        self._trades(cur, run_id, "Redemption", red_trades, {})
        self._groups(cur, run_id, "Redemption", red_groups)
        if sub is not None and sub.result is not None:
            self._trades(cur, run_id, "Subscription", sub.result.trades, module_of)
            self._groups(cur, run_id, "Subscription", sub.result.groups)
            c = sub.result.credits
            if c is not None and len(c):
                for _, r in c.iterrows():
                    cur.execute("INSERT INTO bank_entry (run_id, as_of_date, currency, amount, bank_reference, payer, "
                                "recon_status, matched_trans) VALUES (?,?,?,?,?,?,?,?)",
                                (run_id, _v(r.get("As of Date")), _v(r.get("Currency")), _v(r.get("Amount")),
                                 _v(r.get("Bank Reference")), _v(r.get("Payer")), _v(r.get("Recon Status")),
                                 _v(r.get("Matched Trans Number(s)"))))
        if ext is not None:
            trades = sub.result.trades if sub is not None and sub.result is not None else pd.DataFrame()
            for m in ext.modules:
                for idx, checks in m.checks.items():
                    tn = _v(trades.at[idx, "Trans Number"]) if idx in trades.index else None
                    for k in checks:
                        cur.execute("INSERT INTO check_result (run_id, trans_number, module, item, result, expected, "
                                    "actual, note) VALUES (?,?,?,?,?,?,?,?)",
                                    (run_id, tn, m.name, k.item, k.result, k.expected, k.actual, k.note))
                for row in m.view:
                    cur.execute("INSERT INTO source_line (run_id, source_type, data) VALUES (?,?,?)",
                                (run_id, m.name, json.dumps({k: _v(v) for k, v in row.items()}, default=str)))
        self.con.commit()
        return run_id

    def _trades(self, cur, run_id, side, df, module_of):
        if df is None or not len(df):
            return
        for idx, t in df.iterrows():
            code, detail = S.split_reason(t.get("Status"), t.get("Reason"))
            cur.execute(
                "INSERT INTO trade (run_id, side, excel_row, trans_number, dealer_account, registration_agent_code, "
                "account_name, fund, currency, trade_date, settlement_date, gross_amount, net_amount, module, status, "
                "reason_code, reason, remarks, suggested_ref, group_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, side, _v(t.get("excel_row")), _v(t.get("Trans Number")), _v(t.get("Dealer Account Number")),
                 _v(t.get("Registration Agent Code")), _v(t.get("Account Name")), _v(t.get("Fund")),
                 _v(t.get("Currency")), _v(t.get("Trade Date")), _v(t.get("Settlement Date")),
                 _v(t.get("Gross Amount")), _v(t.get("Net Amount")), module_of.get(idx, "engine"),
                 _v(t.get("Status")), code, detail, _v(t.get("Remarks (Net amount)")),
                 _v(t.get("Suggested Bank Ref")), _v(t.get("Group ID"))))

    def _groups(self, cur, run_id, side, df):
        if df is None or not len(df):
            return
        for _, g in df.iterrows():
            code, detail = S.split_reason(g.get("Status"), g.get("Reason"))
            cur.execute(
                "INSERT INTO match_group (run_id, side, group_id, rule, group_by, currency, n_trades, group_total, "
                "status, reason_code, reason, bank_ref, bank_statement_amount, bank_statement_as_of) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, side, _v(g.get("Group ID")), _v(g.get("Rule")), _v(g.get("Group By")), _v(g.get("Currency")),
                 _v(g.get("No. of Trades")), _v(g.get("Group Net Total")), _v(g.get("Status")), code, detail,
                 _v(g.get("Remarks (Net amount)")), _v(g.get("Bank Statement Amount")), _v(g.get("Bank Statement As of Date"))))


def _save_close(self, sd, sub, red, late: dict, confirmed: set, os_res) -> None:
    """Closing run: final P&R statuses, late payments received, the Outstanding rows written.
    A re-run of the same SD replaces that SD's closing records."""
    cur = self.con.cursor()
    now = datetime.now().isoformat(timespec="seconds")
    key = sd.isoformat()
    cur.execute("DELETE FROM final_status WHERE sd = ?", (key,))
    cur.execute("DELETE FROM late_receipt WHERE received_sd = ?", (key,))
    cur.execute("DELETE FROM outstanding_row WHERE vd = ?", (key,))
    for side, df in (("Subscription", sub), ("Redemption", red)):
        for _, t in df.iterrows():
            try:
                tn = int(float(t["Trans Number"]))
            except (TypeError, ValueError):
                continue
            cur.execute("INSERT INTO final_status (sd, side, trans_number, pr_status, remarks, saved_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)", (key, side, tn, t["Final Status"], t["Final Remarks"], now))
    for d in (late or {}).get("received", []):
        if d["Result"] == "not matched":
            continue
        for tr in d["trs"]:
            cur.execute("INSERT INTO late_receipt (received_sd, trans_number, original_sd, bank_ref, amount, result, "
                        "confirmed, saved_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (key, int(tr), _v(d["SD"]), d["Bank Reference"], d["Amount"], d["Result"],
                         int(d["Result"] == "matched" or tr in confirmed), now))
    for curr, secs in os_res.rows.items():
        for section, rows in secs.items():
            for r in rows:
                data = {"src": list(r.src) if r.src else None, "kind": r.kind,
                        "vals": [_v(v) for v in r.vals] if isinstance(r.vals, list) else
                        ({k: _v(v) for k, v in r.vals.items()} if isinstance(r.vals, dict) else None)}
                cur.execute("INSERT INTO outstanding_row (vd, currency, section, data, saved_at) VALUES (?, ?, ?, ?, ?)",
                            (key, curr, section, json.dumps(data, default=str), now))
    self.con.commit()


RunStore.save_close = _save_close
