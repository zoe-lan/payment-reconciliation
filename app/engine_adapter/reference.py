"""Checks on a new version of a reference workbook (US-07): the engine's own readers must
read it, so a version that passes here cannot fail later during a run."""

from __future__ import annotations

import configparser
from pathlib import Path

import pandas as pd
from openpyxl import load_workbook

import app.engine_adapter  # noqa: F401  (makes the engine importable)
from app.models import MappingKind
from recon import readers  # noqa: E402
from recon.ext.mapping import read_new_mapping  # noqa: E402

DEALER_MAPPING_SHEETS = (
    "Dealer_Master",
    "Red_Name_Rules",
    "Sub_Payment_Rules",
    "Sub_Fund_Abbrev",
    "Agent_Payer_Rules",
    "Breakdown_Dealers",
    "Breakdown_Fund_Names",
)


def fund_matrix_sheets(config: Path) -> list[str]:
    """The Fund Matrix sheets named in the engine settings."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(config, encoding="utf-8")
    text = parser.get("fund_matrix", "sheets", fallback="")
    return [s.strip() for s in text.split(",") if s.strip()]


def _sheet_names(path: Path) -> list[str]:
    wb = load_workbook(path, read_only=True)
    try:
        return list(wb.sheetnames)
    finally:
        wb.close()


def _engine_step(problems: list[str], label: str, read) -> None:
    try:
        read()
    except Exception as err:  # noqa: BLE001  (any reader failure means the engine cannot use the file)
        problems.append(f"{label}: the engine cannot read it ({type(err).__name__}).")


def _dealer_mapping(path: Path) -> list[str]:
    sheets = _sheet_names(path)
    missing = [s for s in DEALER_MAPPING_SHEETS if s not in sheets]
    if missing:
        return [f"Missing sheet{'s' if len(missing) > 1 else ''}: {', '.join(missing)}."]
    problems: list[str] = []
    master = pd.read_excel(path, sheet_name="Dealer_Master", dtype=object)
    if "Key" not in master.columns:
        problems.append("Dealer_Master: no Key column.")
    else:
        keys = master["Key"].dropna().astype(str).str.strip()
        duplicated = sorted(set(keys[keys.duplicated()]))
        if duplicated:
            problems.append(f"Dealer_Master: duplicate keys {', '.join(duplicated[:10])}.")
    _engine_step(problems, "Red_Name_Rules", lambda: readers.read_red_rules(path))
    _engine_step(problems, "Sub_Payment_Rules", lambda: readers.read_sub_rules(path))
    _engine_step(problems, "Sub_Fund_Abbrev", lambda: readers.read_fund_abbrev(path))
    _engine_step(problems, "Agent_Payer_Rules / Breakdown sheets", lambda: read_new_mapping(path))
    return problems


def _fund_matrix(path: Path, sheets: list[str]) -> list[str]:
    present = _sheet_names(path)
    missing = [s for s in sheets if s not in present]
    if missing:
        return [f"Missing sheet{'s' if len(missing) > 1 else ''}: {', '.join(missing)}."]
    problems: list[str] = []
    _engine_step(problems, "Settlement cycles", lambda: readers.read_fund_cycles(path, sheets))
    _engine_step(problems, "Fund details", lambda: readers.read_fund_info(path, sheets))
    return problems


def _fund_holiday(path: Path) -> list[str]:
    if "Holiday_List" not in _sheet_names(path):
        return ["Missing sheet: Holiday_List."]
    try:
        holidays = readers.read_fund_holidays([path])
    except Exception as err:  # noqa: BLE001
        return [f"Holiday_List: the engine cannot read it ({type(err).__name__})."]
    return [] if holidays.years else ["Holiday_List has no dates."]


def check(kind: MappingKind, path: Path, fund_matrix_sheets: list[str]) -> list[str]:
    """Problems that stop the version from being used; empty when the engine can read it."""
    path = Path(path)
    if path.suffix.lower() not in {".xlsx", ".xlsm"}:
        return ["Only Excel workbooks (.xlsx) are accepted."]
    try:
        if kind == MappingKind.DEALER_MAPPING:
            return _dealer_mapping(path)
        if kind == MappingKind.FUND_MATRIX:
            return _fund_matrix(path, fund_matrix_sheets)
        return _fund_holiday(path)
    except Exception as err:  # noqa: BLE001  (not a workbook, damaged file)
        return [f"The file cannot be opened ({type(err).__name__})."]
