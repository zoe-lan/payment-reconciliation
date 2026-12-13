"""
sources.py — readers for the payment documents of the new modules.

  * CPF/SRS listing PDFs (agent banks ALD / BRCH / CDR): text PDFs read with pdfplumber, one row per trade
  * rejection advice PDFs (Failed Trades Report)
  * Platform A breakdown workbooks (one sheet per payment day) and Platform B breakdown files (one .xls per payment day)

Readers never change the files. Every reader returns plain tables plus a list of problems found while reading.

Cache (data/cache): each file is read once; what was read is kept in plain Python form, keyed by the file's path
inside its folder, size and time. Entries for files that are no longer in the folder are removed after each run,
so the cache does not keep growing. Deleting the cache folder is safe (the next run reads the files again).

Listing pages are read tolerantly:
  * header labels first, then the value: extra colons / spaces ("VALUE PAYMENT DATE: : 19/11/ 2026") are removed
  * a value printed on the line below its label (":BRCHSRS" under "BANK  FAX NUMBER") is joined back to the label
  * a page that has the VALUE PAYMENT DATE label but an unreadable date is kept; the date is left empty and the
    trades get Pending Review for that item (pages without the label at all are system raw files and are skipped)
  * trade rows split over two lines (account number first, serial number below) are read
  * the "rows add up to TOTAL" check is done for Purchase pages only
"""
import logging
import pickle
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from ..text_utils import clean_spaces

logging.getLogger("pdfminer").setLevel(logging.ERROR)

SKIP_WORDS = ("not release",)          # file or folder names containing these are ignored
AGENT_CODES = {"ALDOA", "ALDSRS", "BRCHOA", "BRCHSRS", "CDROA", "CDRSRS"}


def _skip(path: Path) -> bool:
    low = str(path).lower()
    return any(w in low for w in SKIP_WORDS) or path.name.startswith("~$") or path.name.startswith(".")


class _Cache:
    """One pickle file of {key: plain data}; keys look like 'sub/folder/file.pdf|size|mtime'."""

    def __init__(self, cache_dir, name):
        self.file = Path(cache_dir) / name if cache_dir else None
        self.data, self.seen, self.changed, self.new, self.hits = {}, set(), False, 0, 0
        if self.file and self.file.exists():
            try:
                self.data = pickle.loads(self.file.read_bytes())
            except Exception:
                self.data = {}

    @staticmethod
    def key(path: Path, root: Path) -> str:
        st = path.stat()
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            rel = path.name
        return f"{rel}|{st.st_size}|{int(st.st_mtime)}"

    def get(self, key, make):
        self.seen.add(key)
        if key not in self.data:
            self.data[key] = make()
            self.changed, self.new = True, self.new + 1
        else:
            self.hits += 1
        return self.data[key]

    def keep(self, key):
        """A file that is still in the folder but not needed this run: keep its entry."""
        self.seen.add(key)

    def save(self):
        stale = [k for k in self.data if k not in self.seen]
        for k in stale:
            del self.data[k]
        if self.file and (self.changed or stale):
            self.file.parent.mkdir(parents=True, exist_ok=True)
            self.file.write_bytes(pickle.dumps(self.data))


def _num(text) -> float:
    return round(float(str(text).replace(",", "").replace(" ", "")), 2)


MONTHS = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV",
                                      "DEC"], 1)}


def find_date(text):
    """
    First date in a header value, read tolerantly: spaces and colons removed, dd/mm/yyyy, dd-mm-yyyy, dd.mm.yyyy
    or dd Mon yyyy. Returns a date or None.
    """
    s = re.sub(r"[\s:]", "", str(text or ""))
    m = re.search(r"(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})", s)
    try:
        if m:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        m = re.search(r"(\d{1,2})([A-Za-z]{3})[A-Za-z]*(\d{4})", s)
        if m and m.group(2).upper() in MONTHS:
            return date(int(m.group(3)), MONTHS[m.group(2).upper()], int(m.group(1)))
    except ValueError:
        return None
    return None


def _dmy(text):
    return find_date(text)


# ==================================================================
# CPF / SRS listing PDF
# ==================================================================
# a trade row: line no, account type / NRIC, account number, name …, settlement amount, 7-digit TXN number, rest
LISTING_ROW = re.compile(r"^\s*(\d+)\s+(\S+)\s+([\d-]{6,})\s+(.*?)\s(-?[\d,]+\.\d{2})\s+(\d{7})\b(.*)$")
# the same row printed over two lines, account number first (serial number and NRIC on the line below / above)
ACCOUNT_ROW = re.compile(r"^\s*([\d-]{6,})\s+(.*?)\s(-?[\d,]+\.\d{2})\s+(\d{7})\b(.*)$")
UNITS_ROW = re.compile(r"^\s*[\d,]+\.\d{4}\s+([\d.]+)\s+(-?[\d,]+\.\d{2})\s+(\d{7})\b")
TOTAL_LINE = re.compile(r"^\s*TOTAL\b", re.I)
TOTAL_AMOUNT = re.compile(r"\s(-?[\d,]+\.\d{2})\s*$")
HEADER_LABELS = ["TRANSACTION TYPE", "SCHEME TYPE", "VALUE PAYMENT DATE", "PAYMENT VALUE DATE", "FUND COMPANY",
                 "REPORT DATE", "TRADE DATE", "ISIN", "BANK", "FUND"]
def _spaced(words: str) -> str:
    """Regex for a label whose letters may be spread out ("V a lu e p a ym e nt d a te")."""
    return r"\s*".join(re.escape(ch) for ch in words.replace(" ", ""))


# "VALUE PAYMENT DATE", "PAYMENT VALUE DATE", also with a typo in the first letter ("OAYMENT VALUE DATE")
VPD_LABEL = re.compile(f"(?:{_spaced('VALUE')}\\s*(?:[A-Z]\\s*)?{_spaced('AYMENT')}|(?:[A-Z]\\s*)?{_spaced('AYMENT')}\\s*{_spaced('VALUE')})"
                       f"\\s*{_spaced('DATE')}", re.I)
TD_LABEL = re.compile(f"^\\s*{_spaced('TRADE DATE')}", re.I)


def _label_of(line: str) -> str:
    up = re.sub(r"\s+", "", line.strip().upper())
    for lab in HEADER_LABELS:
        if up.startswith(lab.replace(" ", "")):
            return lab
    return ""


def _join_value_lines(lines: list) -> list:
    """':BRCHSRS' on the line below 'BANK  FAX NUMBER : …' → add a line 'BANK :BRCHSRS'."""
    out = []
    for i, line in enumerate(lines):
        out.append(line)
        if i and line.strip().startswith(":"):
            lab = _label_of(lines[i - 1])
            if lab:
                out.append(f"{lab} {line.strip()}")
    return out


def _header(lines: list) -> dict:
    """Header fields found on one page (only the ones present)."""
    h = {}
    for i, line in enumerate(lines):
        s = line.strip()
        m = re.match(r"TRANSACTION\s*(?:TYPE)?\s*:+\s*([A-Za-z/ ]+?)\s*(?:TOTAL\s*PAGE.*)?$", s, re.I)
        if m and m.group(1).strip():
            h.setdefault("type", m.group(1).strip())
        m = re.search(r"\bBANK\s*:+\s*([A-Za-z]{3,})", s, re.I)
        if m:
            h.setdefault("bank", m.group(1).upper())
        m = re.search(r"SCHEME\s*TYPE\s*:+\s*(\w+)", s, re.I)
        if m:
            h.setdefault("scheme", m.group(1).upper())
        m = re.match(r"Fund\s*:+\s*(.+)$", s, re.I)
        if m:
            h.setdefault("fund", m.group(1).strip())
        m = re.match(r"ISIN\s*:+\s*(\w+)", s, re.I)
        if m:
            h.setdefault("isin", m.group(1).upper())
        m = VPD_LABEL.search(s)
        if m and "vpd_label" not in h:
            rest = s[m.end():]
            if not re.search(r"\d", rest) and i + 1 < len(lines) and lines[i + 1].strip().startswith(":"):
                rest = lines[i + 1]                    # value printed on the line below the label
            value = re.sub(r"TEL\s*NUMBER.*$", "", rest, flags=re.I)
            if re.search(r"\d", value):              # a blank date = system raw file (skipped like before)
                h["vpd_label"] = True
                d = find_date(value)
                h["vpd"] = d.strftime("%d/%m/%Y") if d else None
        m = TD_LABEL.match(s)
        if m and "td" not in h:
            rest = s[m.end():]
            if not re.search(r"\d", rest) and i + 1 < len(lines) and lines[i + 1].strip().startswith(":"):
                rest = lines[i + 1]
            d = find_date(rest)
            h["td"] = d.strftime("%d/%m/%Y") if d else None
    return h


def parse_listing_pages(pages: list, name: str = "listing") -> tuple:
    """
    pages = text of each page. Returns (rows, blocks, problems). A block = one fund section ending with its TOTAL.
    Header values carry over to pages without a header (a fund running over several pages).
    """
    rows, blocks, problems = [], [], []
    cur, block = {}, []
    for page_no, raw in enumerate(pages, 1):
        text = re.sub(r"\(cid:\d+\)", " ", raw or "")
        lines = _join_value_lines(text.split("\n"))
        if re.search(r"PAGE\s*NO", text, re.I) or re.search(r"TRANSACTION\s*TYPE", text, re.I):
            h = _header(lines)
            if "bank" in h and h["bank"] != cur.get("bank") and "vpd_label" not in h:
                cur.pop("vpd", None), cur.pop("vpd_label", None)       # another bank's section without the date
            if "td" in h and h["td"] != cur.get("td") and "vpd_label" not in h:
                cur.pop("vpd", None), cur.pop("vpd_label", None)
            if "vpd_label" in h and h.get("vpd") is None:
                h["vpd_page"] = page_no
            elif "vpd_label" in h:
                h["vpd_page"] = None
            cur.update(h)
            if "type" not in h and re.search(r"TRANSACTION\s*TYPE", text, re.I):
                problems.append(f"{name} p.{page_no}: TRANSACTION TYPE unreadable – previous page's type used")
        for k, line in enumerate(lines):
            m = UNITS_ROW.match(line)
            if m:                                  # "116.1700 8.537800 1,000.00 2664645", account on a nearby line
                acct = ""
                for near in (lines[k + 1] if k + 1 < len(lines) else "", lines[k - 1] if k else ""):
                    ma = re.match(r"^\s*\d+\s+\S+\s+([\d-]{6,})\s", near)
                    if ma:
                        acct = ma.group(1)
                        break
                block.append({"txn": int(m.group(3)), "amount": _num(m.group(2)), "account": acct,
                              "page": page_no, **cur})
                continue
            m = LISTING_ROW.match(line)
            if m:
                block.append({"txn": int(m.group(6)), "amount": _num(m.group(5)), "account": m.group(3),
                              "page": page_no, **cur})
                continue
            m = ACCOUNT_ROW.match(line)
            if m and not TOTAL_LINE.match(line):
                block.append({"txn": int(m.group(4)), "amount": _num(m.group(3)), "account": m.group(1),
                              "page": page_no, **cur})
                continue
            if TOTAL_LINE.match(line):
                mt = TOTAL_AMOUNT.search(line)
                if not mt and k:                   # amount printed on the line above "TOTAL <fund>"
                    prev = lines[k - 1]
                    if not LISTING_ROW.match(prev) and not ACCOUNT_ROW.match(prev) and not UNITS_ROW.match(prev):
                        mt = re.search(r"(?:^|\s)(-?[\d,]+\.\d{2})\s*$", prev)
                total = _num(mt.group(1)) if mt else None
                added = round(sum(r["amount"] for r in block), 2)
                purchase = str(cur.get("type", "")).upper().startswith("PURCHASE")
                ok = total is not None and abs(total - added) < 0.005
                blocks.append({**cur, "lines": len(block), "total": total, "sum": added, "ok": ok})
                if purchase and not ok:
                    problems.append(f"{name} p.{page_no}: rows read add up to {added:,.2f} but TOTAL is "
                                    f"{'unreadable' if total is None else f'{total:,.2f}'} – check this page")
                rows += block
                block = []
    if block:
        if any(str(r.get("type", "")).upper().startswith("PURCHASE") for r in block):
            problems.append(f"{name}: {len(block)} Purchase row(s) after the last TOTAL line")
        rows += block
    for r in rows:
        if r.get("bank") and r.get("scheme"):
            code = r["bank"] if r["bank"].endswith(("OA", "SRS")) else r["bank"] + r["scheme"]
            if code not in AGENT_CODES:
                problems.append(f"{name} p.{r['page']}: agent code '{code}' not recognised")
                break
    return rows, blocks, problems


def parse_listing_pdf(path: Path) -> tuple:
    import pdfplumber
    with pdfplumber.open(path) as pdf:
        pages = [pg.extract_text() or "" for pg in pdf.pages]
    return parse_listing_pages(pages, path.name)


def _weekdays_between(a: date, b: date) -> int:
    n, d = 0, a
    while d < b:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def read_listings(folders: list, cache_dir: Path = None, since: date = None, progress=None) -> tuple:
    """
    Read every listing PDF under the bank folders. Only Purchase sections of pages that carry the
    VALUE PAYMENT DATE label are used (Redemption / Income Distribution pages and system raw files are skipped).
    since: keep only rows with TD on or after this date (the PDFs themselves are read once and cached).
    Returns (DataFrame, problems). Columns: Agent Code, Bank, Scheme, TD, VPD, VPD Problem, Fund, ISIN, TXN, Amount,
    Account, File, Page, Resubmitted.
    """
    cache = _Cache(cache_dir, "listings_v3.pkl")
    recs, problems = [], []
    for folder in folders:
        if folder is None or not Path(folder).exists():
            continue
        root = Path(folder)
        for p in sorted(root.rglob("*.pdf")):
            if _skip(p):
                continue

            def make(p=p):
                try:
                    return parse_listing_pdf(p)
                except Exception as err:                       # unreadable file: report and go on
                    return [], [], [f"{p.name}: cannot read ({err})"]
            rows, _, probs = cache.get(_Cache.key(p, root), make)
            rows_in = [r for r in rows if since is None or (_dmy(r.get("td")) or date.max) >= since]
            if rows_in or since is None:
                problems += probs
            for r in rows_in:
                recs.append({**r, "file": str(p), "mtime": p.stat().st_mtime})
    cache.save()
    if progress:
        progress(f"CPF/SRS listings: {cache.new} PDF(s) newly read, {cache.hits} from cache")
    cols = ["Agent Code", "Bank", "Scheme", "TD", "VPD", "VPD Problem", "Fund", "ISIN", "TXN", "Amount", "Account",
            "File", "Page", "Resubmitted"]
    if not recs:
        return pd.DataFrame(columns=cols), problems
    df = pd.DataFrame(recs)
    for c in ("type", "vpd", "vpd_label", "vpd_page", "fund", "isin", "td", "bank", "scheme"):
        if c not in df.columns:
            df[c] = None
    df = df[df["type"].fillna("").str.upper().str.startswith("PURCHASE")]
    df = df[df["vpd_label"].map(lambda v: v is True)].copy()
    if not len(df):
        return pd.DataFrame(columns=cols), problems
    bank = df["bank"].fillna("").str.upper()
    scheme = df["scheme"].fillna("").str.upper()
    df["Agent Code"] = [b if b.endswith(("OA", "SRS")) else b + s for b, s in zip(bank, scheme)]
    df["Bank"] = df["Agent Code"].str.replace(r"(OA|SRS)$", "", regex=True)
    df["Scheme"] = scheme
    df["TD"] = df["td"].map(_dmy)
    df["VPD"] = df["vpd"].map(_dmy)
    # plausible VPD: on or after the trade date and within 10 working days (otherwise treated as unreadable)
    vpd_problem = []
    for i, r in df.iterrows():
        v, t = r["VPD"], r["TD"]
        if v is None:
            vpd_problem.append(f"Value Payment Date unreadable – see {Path(r['file']).name} page {r['page']}")
        elif t is not None and (v < t or _weekdays_between(t, v) > 10):
            vpd_problem.append(f"Value Payment Date {v:%d/%m/%Y} is not plausible for TD {t:%d/%m/%Y} – see "
                               f"{Path(r['file']).name} page {r['page']}")
            df.at[i, "VPD"] = None
        else:
            vpd_problem.append("")
    df["VPD Problem"] = vpd_problem
    out = pd.DataFrame({"Agent Code": df["Agent Code"], "Bank": df["Bank"], "Scheme": df["Scheme"], "TD": df["TD"],
                        "VPD": df["VPD"], "VPD Problem": df["VPD Problem"], "Fund": df["fund"], "ISIN": df["isin"],
                        "TXN": df["txn"], "Amount": df["amount"], "Account": df["account"], "File": df["file"],
                        "Page": df["page"], "_mtime": df["mtime"]})
    for f, pg in sorted({(Path(r["File"]).name, r["Page"]) for _, r in out[out["VPD Problem"] != ""].iterrows()}):
        problems.append(f"{f} p.{pg}: Value Payment Date unreadable or not plausible – trades on this page get "
                        f"Pending Review for that item")
    # the same TXN with the same content in several files (merged copy, raw copy, resend) counts once;
    # different content = listing resubmitted (e.g. corrected details) → keep the latest file's version
    out["_has_vpd"] = out["VPD"].notna()
    out = out.sort_values(["_has_vpd", "_mtime"])
    sig = out[["TXN", "Agent Code", "TD", "Amount"]].astype(str).agg("|".join, axis=1)
    versions = sig.groupby(out["TXN"]).nunique()
    out["Resubmitted"] = out["TXN"].map(versions).fillna(1) > 1
    out = out.drop_duplicates("TXN", keep="last").drop(columns=["_mtime", "_has_vpd"]).reset_index(drop=True)
    return out, problems


# ==================================================================
# Rejection advice PDF
# ==================================================================
def _rejection_text(p: Path) -> str:
    import pdfplumber
    try:
        with pdfplumber.open(p) as pdf:
            return "\n".join(re.sub(r"\(cid:\d+\)", " ", pg.extract_text() or "") for pg in pdf.pages)
    except Exception as err:
        return f"ERROR {err}"


def read_rejections(folder: Path, cache_dir: Path = None, progress=None) -> tuple:
    """Returns (DataFrame [TXN, TD, Gross, Reason, File], problems). Scanned PDFs (no text) are reported."""
    cols = ["TXN", "TD", "Gross", "Reason", "File"]
    if folder is None or not Path(folder).exists():
        return pd.DataFrame(columns=cols), []
    root = Path(folder)
    cache = _Cache(cache_dir, "rejections_v2.pkl")
    recs, problems = [], []
    for p in sorted(root.rglob("*.pdf")):
        if _skip(p):
            continue
        text = cache.get(_Cache.key(p, root), lambda p=p: _rejection_text(p))
        parts = re.split(r"REJECTION\s*ADVICE", text, flags=re.I)[1:]
        if not parts:
            problems.append(f"{p.name}: no readable text (scanned?) – rejections taken from the transaction extract")
        for blk in parts:
            def g(pat):
                m = re.search(pat, blk, re.S)
                return m.group(1).strip() if m else None
            txn = g(r"Transaction\s*Number:\s*(\d+)")
            if not txn:
                continue
            td = pd.to_datetime(g(r"Trade\s*Date:\s*([0-9]{1,2}\s*\w+\s*\d{4})"), errors="coerce")
            gross = g(r"Gross\s*Amount:\s*(-?[\d,]+\.\d{2})")
            recs.append({"TXN": int(txn), "TD": None if pd.isna(td) else td.date(),
                         "Gross": abs(_num(gross)) if gross else None,
                         "Reason": g(r"Rejection\s*Reason:\s*([^\n]+)") or "", "File": str(p)})
    cache.save()
    if progress:
        progress(f"Rejection advices: {cache.new} PDF(s) newly read, {cache.hits} from cache")
    df = pd.DataFrame(recs, columns=cols).drop_duplicates("TXN")
    return df, problems


# ==================================================================
# Platform A / Platform B breakdowns
# ==================================================================
def _sheet_date(sheet: str, year: int):
    m = re.match(r"\s*(\d{1,2})\s+([A-Za-z]{3})", sheet)
    if not m:
        return None
    try:
        return datetime.strptime(f"{m.group(1)} {m.group(2).title()} {year}", "%d %b %Y").date()
    except ValueError:
        return None


def _platform_a_book(f: Path, year: int) -> tuple:
    lines, problems = [], []
    book = pd.ExcelFile(f)
    for sheet in book.sheet_names:
        pay = _sheet_date(sheet, year)
        if pay is None:
            continue
        d = pd.read_excel(book, sheet_name=sheet, header=None)
        hdr = d.index[d.iloc[:, 0].astype(str).str.contains("Settlement Date", case=False)]
        if not len(hdr):
            problems.append(f"{f.name} / {sheet}: header row not found")
            continue
        cols = [clean_spaces(c) for c in d.iloc[hdr[0]]]
        body = d.iloc[hdr[0] + 1:].copy()
        body.columns = cols
        total_rows = body[body.iloc[:, 0].astype(str).str.strip().str.lower() == "total"]
        total = pd.to_numeric(total_rows.iloc[0].get("Amount to settle"), errors="coerce") if len(total_rows) else None
        body = body[pd.to_datetime(body.get("Transaction Date"), errors="coerce").notna()]
        for n, (_, r) in enumerate(body.iterrows(), 1):
            bsd = pd.to_datetime(r.get("Settlement Date"), errors="coerce")
            lines.append({
                "Dealer": "Platform A", "Pay Date": pay, "Document": f"{f.name} / {sheet}", "Line": n,
                "TD": pd.to_datetime(r["Transaction Date"]).date(),
                "Breakdown SD": None if pd.isna(bsd) else bsd.date(),
                "Fund Name": clean_spaces(r.get("Fund Name")), "Payment Method": clean_spaces(r.get("Payment Method")),
                "Currency": clean_spaces(r.get("Curr")).upper() or "SGD",
                "Gross": round(float(pd.to_numeric(r.get("Investment Amount"), errors="coerce") or 0), 2),
                "Commission": round(float(pd.to_numeric(r.get("Commission"), errors="coerce") or 0), 2),
                "Net": round(float(pd.to_numeric(r.get("Amount to settle"), errors="coerce") or 0), 2),
                "Total Row": None if total is None or pd.isna(total) else round(float(total), 2)})
    return lines, problems


def read_platform_a(folder: Path, cache_dir: Path = None, since: date = None, until: date = None, progress=None) -> tuple:
    """
    Platform A: one workbook per month ("Platform A Breakdown - Nov 2026"), one sheet per payment day ("13 Nov" or "13 Nov R").
    Returns (lines DataFrame, problems). Amount = "Amount to settle" (net). Workbooks whose month is outside
    [since, until] are not opened; lines are kept when their payment day is inside the window.
    """
    if folder is None or not Path(folder).exists():
        return pd.DataFrame(), []
    root = Path(folder)
    cache = _Cache(cache_dir, "platform_a_v1.pkl")
    lines, problems = [], []
    for f in sorted(root.rglob("*.xls*")):
        if _skip(f):
            continue
        m = re.search(r"([A-Za-z]{3})\w*\s+(\d{4})", f.stem)
        if not m:
            continue
        year = int(m.group(2))
        key = _Cache.key(f, root)
        month = MONTHS.get(m.group(1).upper())
        if month and since and until:
            first = date(year, month, 1)
            last = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1))
            if last < since or first > until:
                cache.keep(key)
                continue
        got, probs = cache.get(key, lambda f=f, year=year: _platform_a_book(f, year))
        problems += probs
        lines += [x for x in got if (since is None or x["Pay Date"] >= since) and (until is None or x["Pay Date"] <= until)]
    cache.save()
    if progress:
        progress(f"Platform A breakdowns: {cache.new} workbook(s) newly read, {cache.hits} from cache")
    return pd.DataFrame(lines), problems


def _platform_b_file(f: Path, pay: date) -> tuple:
    lines, problems = [], []
    d = pd.read_excel(f, header=None)
    hdr = next((i for i in range(min(10, len(d))) if "TransDate" in [clean_spaces(v) for v in d.iloc[i]]), None)
    if hdr is None:
        return [], [f"{f.name}: header row not found"]
    cols = [clean_spaces(c) for c in d.iloc[hdr]]
    body = d.iloc[hdr + 1:].copy()
    body.columns = cols
    totals = {}
    for _, r in body[body["WH Comm"].astype(str).str.contains("Total", na=False)].iterrows():
        totals[clean_spaces(r["WH Comm"]).replace("Total", "").replace(":", "").strip().upper()] = \
            pd.to_numeric(r["Net Amount"], errors="coerce")
    body = body[pd.to_numeric(body["TransDate"], errors="coerce").notna()]
    for n, (_, r) in enumerate(body.iterrows(), 1):
        ccy = clean_spaces(r.get("FdCcy")).upper() or "SGD"
        tot = totals.get(ccy)
        lines.append({
            "Dealer": "Platform B", "Pay Date": pay, "Document": f.name, "Line": n,
            "TD": datetime.strptime(str(int(r["TransDate"])), "%Y%m%d").date(), "Breakdown SD": None,
            "Fund Name": clean_spaces(r.get("Fund Name")), "Payment Method": "", "Currency": ccy,
            "Gross": round(float(r.get("Gross Amount") or 0), 2), "Commission": round(float(r.get("WH Comm") or 0), 2),
            "Net": round(float(r.get("Net Amount") or 0), 2),
            "Total Row": None if tot is None or pd.isna(tot) else round(float(tot), 2)})
    return lines, problems


def read_platform_b(folder: Path, cache_dir: Path = None, since: date = None, until: date = None, progress=None) -> tuple:
    """Platform B: one .xls per payment day ("Payment to … on VD 20261013"). Amount = "Net Amount"."""
    if folder is None or not Path(folder).exists():
        return pd.DataFrame(), []
    root = Path(folder)
    cache = _Cache(cache_dir, "platform_b_v1.pkl")
    lines, problems = [], []
    for f in sorted(root.rglob("*.xls*")):
        if _skip(f):
            continue
        m = re.search(r"VD\s*(\d{8})", f.name)
        if not m:
            continue
        pay = datetime.strptime(m.group(1), "%Y%m%d").date()
        key = _Cache.key(f, root)
        if (since and pay < since) or (until and pay > until):
            cache.keep(key)
            continue
        got, probs = cache.get(key, lambda f=f, pay=pay: _platform_b_file(f, pay))
        lines += got
        problems += probs
    cache.save()
    if progress:
        progress(f"Platform B breakdowns: {cache.new} file(s) newly read, {cache.hits} from cache")
    return pd.DataFrame(lines), problems
