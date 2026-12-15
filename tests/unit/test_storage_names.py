"""Stored and temporary file names end in a fixed suffix, never in text from an uploaded file name."""

from __future__ import annotations

import pytest

from app.services.storage import SUFFIXES, safe_suffix


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Bank Statement 03112026.XLSX", ".xlsx"),
        ("report.xlsm", ".xlsm"),
        ("old.xls", ".xls"),
        ("statement.pdf", ".pdf"),
        ("../../etc/passwd.xlsx", ".xlsx"),
        ("script.exe", ""),
        ("notes.xlsx.sh", ""),
        ("no-suffix", ""),
        ("", ""),
    ],
)
def test_safe_suffix(name, expected):
    assert safe_suffix(name) == expected


def test_suffixes_are_lower_case_with_a_dot():
    assert all(s.startswith(".") and s == s.lower() for s in SUFFIXES)
