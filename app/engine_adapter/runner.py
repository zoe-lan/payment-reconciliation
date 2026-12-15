"""Runs the rule engine as a separate process, exactly as on the command line (run_recon.py).

A separate process keeps the engine's memory and settings apart from the web application, and a run that
fails or hangs cannot take the web server down with it.
"""

from __future__ import annotations

import configparser
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from app.config import ENGINE_DIR

PATH_SECTIONS = {
    "paths": None,  # every key except the ones below
    "new_modules": None,
    "closing": {"broker_fee_folder"},
}
NOT_PATHS = {"pr_filename", "sheets", "manager_payee", "collection_keyword"}
PR_FILENAME = "Payment and Reconciliation Record - SD {sd}.xlsx"

# Folders of a run's work folder; the same layout as the Sample folder the engine reads on the command line
FOLDERS = {
    "pnr": "Payment and Reconciliation",
    "bank_statement": "Bank Statement",
    "prev_outstanding": "Outstanding Reporting",
    "tee": "Transaction Extract Extended",
    "cpf_listing": "CPF Listing",
    "rejection": "Failed Trades Report",
    "platform_a": "Payment Breakdown/Platform A",
    "platform_b": "Payment Breakdown/Platform B",
    "broker_fee": "Broker Fee Accumulation",
    "reference": "Reference",
}

# Lines the engine prints at each stage, with the progress shown on screen
STAGES = [
    ("Reading P&R", 8, "Reading the P&R record"),
    ("Reading Bank Statement", 15, "Reading Bank Statement"),
    ("Redemption matching", 25, "Matching redemptions"),
    ("Reading Fund Holiday", 35, "Reading the reference files"),
    ("Reading the new modules' inputs", 45, "Reading listings, breakdowns and extracts"),
    ("Subscription matching", 70, "Matching subscriptions"),
    ("Redemption:", 88, "Writing the result file"),
]

ProgressFn = Callable[[int, str], None]


class EngineRunError(RuntimeError):
    """The engine stopped with an error; the message holds the end of its output."""


NamedFile = tuple[Path, str]  # (source path in the store, original file name)


@dataclass
class RunFiles:
    """The files one engine run uses. Files keep their original names in the work folder: the engine reads
    dates from some names, and the result's Summary lists the names of the files used."""

    sd: date
    pnr: Path
    bank_statement: NamedFile
    dealer_mapping: NamedFile
    fund_matrix: NamedFile
    fund_holiday: NamedFile
    earlier_pnr: dict[date, Path] = field(default_factory=dict)
    folders: dict[str, list[NamedFile]] = field(default_factory=dict)  # kind -> files


def sd_text(sd: date) -> str:
    """The date format of the engine's file names, e.g. 24 Nov 2026."""
    return sd.strftime("%d %b %Y")


def _place(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    # copy2 keeps the modification time: the engine's cache of parsed files keys on name, size and time
    shutil.copy2(source, target)


class _Settings(configparser.ConfigParser):
    """Engine settings, with key names kept as written (ConfigParser lower-cases them by default)."""

    def optionxform(self, optionstr: str) -> str:
        return optionstr


def _read_template(template: Path) -> configparser.ConfigParser:
    parser = _Settings(interpolation=None)
    if not parser.read(template, encoding="utf-8"):
        raise EngineRunError(f"Engine settings not found: {template.name}")
    return parser


def prepare_work_folder(template: Path, work_dir: Path, files: RunFiles, cache_dir: Path) -> Path:
    """Lay the run's files out like the Sample folder and write the engine settings that point to them.
    Settings that are not file locations (fund matrix sheets, bank texts) come from the template."""
    inputs = work_dir / "inputs"
    folder = {kind: inputs / name for kind, name in FOLDERS.items()}
    for path in folder.values():
        path.mkdir(parents=True, exist_ok=True)

    _place(files.pnr, folder["pnr"] / PR_FILENAME.format(sd=sd_text(files.sd)))
    for earlier_sd, path in files.earlier_pnr.items():
        _place(path, folder["pnr"] / PR_FILENAME.format(sd=sd_text(earlier_sd)))
    bank_statement = folder["bank_statement"] / files.bank_statement[1]
    _place(files.bank_statement[0], bank_statement)
    reference = {
        "mapping": folder["reference"] / "Dealer Mapping" / files.dealer_mapping[1],
        "fund_matrix": folder["reference"] / "Fund Matrix" / files.fund_matrix[1],
        "fund_holiday": folder["reference"] / "Fund Holiday" / files.fund_holiday[1],
    }
    _place(files.dealer_mapping[0], reference["mapping"])
    _place(files.fund_matrix[0], reference["fund_matrix"])
    _place(files.fund_holiday[0], reference["fund_holiday"])
    for kind, entries in files.folders.items():
        for source, name in entries:
            _place(source, folder[kind] / name)

    parser = _read_template(template)
    for section in ("paths", "new_modules", "closing"):
        if not parser.has_section(section):
            parser.add_section(section)
    values: dict[str, dict[str, object]] = {
        "paths": {
            "pr_folder": folder["pnr"],
            "pr_filename": PR_FILENAME,
            "bank_statement_file": bank_statement,
            "mapping_file": reference["mapping"],
            "fund_matrix_file": reference["fund_matrix"],
            "outstanding_folder": folder["prev_outstanding"],
            "fund_holiday_files": reference["fund_holiday"],
            "output_folder": work_dir / "output",
        },
        "new_modules": {
            "tee_folder": folder["tee"],
            "listing_folder": folder["cpf_listing"],
            "rejection_folder": folder["rejection"],
            "platform_a_folder": folder["platform_a"],
            "platform_b_folder": folder["platform_b"],
            "new_mapping_file": reference["mapping"],
            "database": work_dir / ".state" / "recon.db",
            "cache_folder": cache_dir,
        },
        "closing": {"broker_fee_folder": folder["broker_fee"]},
    }
    for section, items in values.items():
        for key, value in items.items():
            parser.set(section, key, str(value))
    target = work_dir / "engine.ini"
    with target.open("w", encoding="utf-8") as handle:
        parser.write(handle)
    return target


def write_config(template: Path, work_dir: Path) -> Path:
    """Copy an engine .ini, with relative paths made absolute (they are relative to the engine folder)
    and the output, database and cache folders moved into work_dir. Used for the demo data folder."""
    parser = _read_template(template)
    for section, only in PATH_SECTIONS.items():
        if not parser.has_section(section):
            continue
        for key, value in parser.items(section):
            if key in NOT_PATHS or (only is not None and key not in only):
                continue
            parts = [p.strip() for p in value.split(",")]
            resolved = [str((ENGINE_DIR / p).resolve()) if p and not Path(p).is_absolute() else p for p in parts]
            parser.set(section, key, ", ".join(resolved))
    parser.set("paths", "output_folder", str(work_dir / "output"))
    if parser.has_section("new_modules"):
        parser.set("new_modules", "database", str(work_dir / ".state" / "recon.db"))
        parser.set("new_modules", "cache_folder", str(work_dir / ".state" / "cache"))
    work_dir.mkdir(parents=True, exist_ok=True)
    target = work_dir / "engine.ini"
    with target.open("w", encoding="utf-8") as handle:
        parser.write(handle)
    return target


def _stopped_reason(output: str) -> str:
    """The engine's own reason when it stops on a data problem ("Stopped: ..."), else the end of the
    output."""
    match = re.search(r"Stopped:\s*(.+)", output, re.S)
    text = match.group(1) if match else output[-1500:]
    return text.strip()[:2000]


CLOSE_STAGES = [
    ("Reading the saved P&R", 8, "Reading the final P&R"),
    ("Reading Bank Statement", 15, "Reading Bank Statement"),
    ("Matching again", 25, "Reading listings, breakdowns and extracts"),
    ("Commission pages", 70, "Commission pages"),
    ("Outstanding Report draft", 80, "Outstanding Report draft"),
    ("Platform A Settlement", 88, "Platform A Settlement and the Closing file"),
]


def _run_engine(
    script: str,
    sd: date,
    config: Path,
    stages: list[tuple[str, int, str]],
    timeout: int,
    progress: ProgressFn | None,
    log: Callable[[str], None] | None,
) -> str:
    """Run one engine script as a separate process; returns its output. Raises EngineRunError on failure."""
    command = [sys.executable, "-u", script, sd.isoformat(), "--config", str(config), "--no-db"]
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
    # The interpreter, the engine script and the arguments are fixed or built here; no shell is used.
    process = subprocess.Popen(  # noqa: S603
        command,
        cwd=ENGINE_DIR,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    lines: queue.Queue[str | None] = queue.Queue()

    def reader() -> None:
        for line in process.stdout or ():
            lines.put(line)
        lines.put(None)

    threading.Thread(target=reader, daemon=True).start()
    output: list[str] = []
    reached = 0
    deadline = time.monotonic() + timeout
    while True:
        try:
            line = lines.get(timeout=1)
        except queue.Empty:
            if time.monotonic() > deadline:
                process.kill()
                raise EngineRunError(f"The engine did not finish within {timeout // 60} minutes.") from None
            continue
        if line is None:
            break
        output.append(line)
        if log is not None:
            log(line.rstrip())
        for marker, percent, message in stages:
            if percent > reached and line.strip().startswith(marker):
                reached = percent
                if progress is not None:
                    progress(percent, message)
    returncode = process.wait()
    text = "".join(output)
    if returncode != 0:
        raise EngineRunError(_stopped_reason(text) or f"The engine stopped with exit code {returncode}.")
    return text


def _output_folder(config: Path) -> Path:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(config, encoding="utf-8")
    return Path(parser.get("paths", "output_folder"))


def run_matching(
    sd: date,
    config: Path,
    timeout: int = 600,
    progress: ProgressFn | None = None,
    log: Callable[[str], None] | None = None,
) -> Path:
    """Run matching for one SD and return the result workbook. progress(percent, message) is called at
    each stage the engine reports; log(line) receives every line the engine prints."""
    _run_engine("run_recon.py", sd, config, STAGES, timeout, progress, log)
    result = _output_folder(config) / f"Recon Result - SD {sd_text(sd)}.xlsx"
    if not result.exists():
        raise EngineRunError(f"The engine finished but {result.name} was not written.")
    return result


def run_close(
    sd: date,
    config: Path,
    timeout: int = 600,
    progress: ProgressFn | None = None,
    log: Callable[[str], None] | None = None,
) -> tuple[Path, Path | None]:
    """Run the close (run_close.py) and return (Closing workbook, Outstanding Report draft). When trades are
    not final the engine writes only the list of them and no draft."""
    _run_engine("run_close.py", sd, config, CLOSE_STAGES, timeout, progress, log)
    folder = _output_folder(config)
    closing = folder / f"Closing - SD {sd_text(sd)}.xlsx"
    if not closing.exists():
        raise EngineRunError(f"The engine finished but {closing.name} was not written.")
    drafts = sorted(folder.glob(f"Daily Outstanding Report_*_VD{sd:%d%m%Y} - DRAFT.xlsx"))
    return closing, (drafts[0] if drafts else None)
