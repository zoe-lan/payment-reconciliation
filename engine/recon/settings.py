"""
settings.py: reads config.ini and turns its paths into file locations the program can use.

Why a separate file?
    Moving to another machine (e.g. from a Mac to Windows) means changing config.ini only, not the code.
"""
import configparser
from datetime import date
from pathlib import Path

from recon import collection

# The project root = the folder above this file (recon/settings.py)
PROJECT_DIR = Path(__file__).resolve().parent.parent
CONFIG_FILE = PROJECT_DIR / "config.ini"


class Settings:
    """config.ini as one object: values are read as settings.bank_statement_file and so on."""

    def __init__(self, config_file: Path = CONFIG_FILE):
        if not config_file.exists():
            raise FileNotFoundError(f"Config file not found: {config_file}")

        # interpolation=None: a % or similar sign in a path does no harm
        cfg = configparser.ConfigParser(interpolation=None)
        cfg.read(config_file, encoding="utf-8")
        p = cfg["paths"]

        self.pr_folder = self._path(p["pr_folder"])
        self.pr_filename = p["pr_filename"].strip()
        self.bank_statement_file = self._path(p["bank_statement_file"])
        self.mapping_file = self._path(p["mapping_file"])
        self.fund_matrix_file = self._path(p["fund_matrix_file"])
        self.output_folder = self._path(p["output_folder"])
        self.fund_matrix_sheets = [s.strip() for s in cfg["fund_matrix"]["sheets"].split(",")]

        # For subscriptions. An older config.ini without these two lines still works; subscriptions just do not run.
        self.outstanding_folder = self._path(p["outstanding_folder"]) if p.get("outstanding_folder") else None
        self.fund_holiday_files = [self._path(x) for x in p.get("fund_holiday_files", "").split(",") if x.strip()]

        # Site-specific Bank Statement text of the collection-account transfer (see recon/collection.py)
        if cfg.has_section("bank_statement"):
            collection.configure(cfg["bank_statement"].get("collection_keyword", ""))

    @staticmethod
    def _path(text: str) -> Path:
        """A relative path starts from the project folder; a full path is used as is."""
        path = Path(text.strip())
        if not path.is_absolute():
            path = PROJECT_DIR / path
        return path.resolve()

    def pr_file(self, sd: date) -> Path:
        """The full path of the P&R file for a settlement date, e.g. ... - SD 20 Mar 2026.xlsx"""
        return self.pr_folder / self.pr_filename.format(sd=sd_text(sd))

    def output_file(self, sd: date) -> Path:
        return self.output_folder / f"Recon Result - SD {sd_text(sd)}.xlsx"


def sd_text(sd: date) -> str:
    """A date as the reports write it: 20 Mar 2026 (two-digit day, e.g. 01 Apr 2025)"""
    return sd.strftime("%d %b %Y")
