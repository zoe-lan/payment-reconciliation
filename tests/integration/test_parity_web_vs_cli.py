"""Parity check: the same files run through the web give the same result
workbook, Closing workbook and Outstanding Report draft as the command line, cell by cell, including colours.

It uses the company files named in the engine settings (engine/config.ini by default), which never leave
the developer machine, so it runs only on request:  pytest -m parity
Set PARITY_CONFIG to another settings file and PARITY_SD to a settlement date to check another day.
"""

from __future__ import annotations

import configparser
import io
import os
import re
from datetime import date, datetime
from pathlib import Path

import pytest
from openpyxl import load_workbook

from app.config import ENGINE_DIR
from app.engine_adapter import runner
from app.extensions import db
from app.models import MappingKind
from tests.conftest import login

pytestmark = pytest.mark.parity

CONFIG = Path(os.environ.get("PARITY_CONFIG", ENGINE_DIR / "config.ini"))
PR_NAME = re.compile(r"SD (\d{2} \w{3} \d{4})\.xlsx$")
RUN_AT = re.compile(r"Run at: \d{2} \w{3} \d{4} \d{2}:\d{2}")
FOLDER_KEYS = [
    ("paths", "outstanding_folder"),
    ("new_modules", "tee_folder"),
    ("new_modules", "listing_folder"),
    ("new_modules", "rejection_folder"),
    ("new_modules", "platform_a_folder"),
    ("new_modules", "platform_b_folder"),
    ("closing", "broker_fee_folder"),
]


def _settings() -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(CONFIG, encoding="utf-8")
    return parser


def _path(value: str) -> Path:
    path = Path(value.split(",")[0].strip())
    return path if path.is_absolute() else (ENGINE_DIR / path).resolve()


def _sd(settings: configparser.ConfigParser) -> date | None:
    """PARITY_SD, else the latest SD with a P&R record in the settings' P&R folder."""
    if os.environ.get("PARITY_SD"):
        return date.fromisoformat(os.environ["PARITY_SD"])
    folder = _path(settings.get("paths", "pr_folder", fallback=""))
    found = [
        datetime.strptime(m.group(1), "%d %b %Y").date()
        for p in (folder.glob("*.xlsx") if folder.is_dir() else [])
        if (m := PR_NAME.search(p.name))
    ]
    return max(found) if found else None


def _inputs(settings: configparser.ConfigParser, sd: date) -> list[Path]:
    files = [
        _path(settings.get("paths", "pr_folder")) / settings.get("paths", "pr_filename").format(sd=runner.sd_text(sd)),
        _path(settings.get("paths", "bank_statement_file")),
    ]
    for section, key in FOLDER_KEYS:
        value = settings.get(section, key, fallback="")
        folder = _path(value) if value else None
        if folder and folder.is_dir():
            files += sorted(
                p
                for p in folder.rglob("*")
                if p.is_file()
                and p.suffix.lower() in {".xlsx", ".xls", ".xlsm", ".pdf"}
                and not p.name.startswith(("~$", "."))
            )
    return files


def _cells(path: Path) -> dict[tuple[str, str], tuple]:
    """Every non-empty cell: value and fill colour. File locations are compared by file name only, and the
    time of the run is left out."""
    wb = load_workbook(path)
    cells = {}
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                fill = c.fill.fgColor.rgb if c.fill and c.fill.fill_type == "solid" else None
                value = c.value
                if isinstance(value, str) and ("/" in value or "\\" in value) and Path(value).suffix:
                    value = ", ".join(Path(v.strip()).name for v in value.split(","))
                if isinstance(value, str):
                    value = RUN_AT.sub("Run at: (time)", value)
                if value is not None or fill not in (None, "00000000"):
                    cells[(ws.title, c.coordinate)] = (value, fill)
    return cells


def test_web_result_equals_command_line(app, client, users, tmp_path):
    if not CONFIG.is_file():
        pytest.skip("engine settings with company files not present")
    settings = _settings()
    sd = _sd(settings)
    if sd is None:
        pytest.skip("no P&R record in the settings' folder")
    app.config["ENGINE_CONFIG"] = CONFIG

    cli = runner.run_matching(sd, runner.write_config(CONFIG, tmp_path / "cli"))

    from app.services import mapping

    for kind, key in [
        (MappingKind.DEALER_MAPPING, "mapping_file"),
        (MappingKind.FUND_MATRIX, "fund_matrix_file"),
        (MappingKind.FUND_HOLIDAY, "fund_holiday_files"),
    ]:
        mapping.register_used_version(kind, _path(settings.get("paths", key)), users["maker"])
    db.session.commit()

    login(client, "alex.tan")
    assert client.post("/runs/new", data={"sd": sd.isoformat()}).status_code == 302
    outcomes = {}
    for path in _inputs(settings, sd):
        response = client.post(
            f"/runs/{sd.isoformat()}/inputs",
            data={"file": (io.BytesIO(path.read_bytes()), path.name)},
            headers={"Accept": "application/json"},
            content_type="multipart/form-data",
        )
        assert response.status_code == 200, response.data
        outcomes[path.name] = response.json["result"]
    response = client.post(f"/runs/{sd.isoformat()}/match", headers={"Accept": "application/json"})
    assert response.json["status"] == "succeeded", response.json

    from app.services import results, storage

    engine_run = results.current_match(results.get_run(sd))
    web = next(p for p in storage.outputs(sd, engine_run.id) if p.name.startswith("Recon Result"))
    a, b = _cells(cli), _cells(web)
    rejected = {name: r["message"] for name, r in outcomes.items() if r["outcome"] == "rejected"}
    sheets = len({k[0] for k in a})
    print(f"compared {len(a)} cells in {sheets} sheets; {len(outcomes)} files sent; rejected: {rejected}")
    assert len(a) > 100
    differences = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
    assert not differences, [(k, a.get(k), b.get(k)) for k in differences[:20]]

    # the close: the command line reads the P&R as it is; the web writes the system's finals into it
    import subprocess
    import sys

    cli_config = tmp_path / "cli" / "engine.ini"
    done = subprocess.run(
        [sys.executable, "run_close.py", sd.isoformat(), "--config", str(cli_config), "--no-db"],
        cwd=ENGINE_DIR,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert done.returncode == 0, done.stdout[-2000:]
    response = client.post(f"/runs/{sd.isoformat()}/close", headers={"Accept": "application/json"})
    assert response.json["status"] == "succeeded", response.json
    close_run = results.current_close(results.get_run(sd))
    web_files = {p.name: p for p in storage.outputs(sd, close_run.id)}
    cli_output = tmp_path / "cli" / "output"
    for name in ("Closing - SD", "- DRAFT.xlsx"):
        cli_file = next(p for p in cli_output.iterdir() if name in p.name)
        web_file = next(p for n, p in web_files.items() if name in n)
        a, b = _cells(cli_file), _cells(web_file)
        differences = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
        print(f"{cli_file.name}: compared {len(a)} cells")
        assert len(a) > 50
        assert not differences, [(k, a.get(k), b.get(k)) for k in differences[:20]]

    # 5.3: the same close with every final status taken in the web (maker decisions written into the P&R
    # copy instead of read from the file), then the draft uploaded as the final Outstanding Report
    from app.services import finals, outstanding

    run = results.get_run(sd)
    match = results.current_match(run)
    detail = finals.details(run, match)
    trades = {t.id: t for side in ("RED", "SUB") for t in results.trades(match, side)}
    for tid, d in detail.items():
        t = trades[tid]
        response = client.post(
            f"/runs/{sd.isoformat()}/trades/{t.side}/{t.trans_number}/final",
            json={"status": d.final.status, "bank_ref": d.final.remarks, "reason": "Parity check"},
            headers={"Accept": "application/json"},
        )
        assert response.status_code == 200, response.json
    assert all(d.final.source == "maker" for d in finals.details(run, match).values())
    response = client.post(f"/runs/{sd.isoformat()}/close", headers={"Accept": "application/json"})
    assert response.json["status"] == "succeeded", response.json
    close_run = results.current_close(results.get_run(sd))
    web_files = {p.name: p for p in storage.outputs(sd, close_run.id)}
    for name in ("Closing - SD", "- DRAFT.xlsx"):
        cli_file = next(p for p in cli_output.iterdir() if name in p.name)
        web_file = next(p for n, p in web_files.items() if name in n)
        a, b = _cells(cli_file), _cells(web_file)
        differences = sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))
        print(f"{cli_file.name} with web finals: compared {len(a)} cells")
        assert not differences, [(k, a.get(k), b.get(k)) for k in differences[:20]]

    draft = next(p for p in cli_output.iterdir() if "- DRAFT.xlsx" in p.name)
    response = client.post(
        f"/runs/{sd.isoformat()}/outstanding",
        data={"file": (io.BytesIO(draft.read_bytes()), draft.name.replace(" - DRAFT", ""))},
        content_type="multipart/form-data",
    )
    assert response.status_code == 302
    version = outstanding.latest_final(results.get_run(sd))
    print(
        f"final Outstanding: {len(version.diffs)} differences, SGD {version.sgd_difference}, "
        f"USD {version.usd_difference}"
    )
    assert len(version.diffs) == 0
    assert version.sgd_difference == 0 and version.usd_difference == 0
