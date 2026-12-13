"""Browser test for 5.2: start a run, upload the day's files, run matching and open the results."""

from __future__ import annotations

import threading

import pytest
from werkzeug.serving import make_server

from app import create_app
from app.config import TestingConfig
from app.extensions import db
from app.models import Role, User
from app.services import mapping
from tests.conftest import DEMO_DIR, PASSWORD

pytestmark = pytest.mark.e2e

INPUTS = DEMO_DIR / "inputs"
FILES = [
    INPUTS / "Payment and Reconciliation" / "Payment and Reconciliation Record - SD 20 Nov 2026.xlsx",
    INPUTS / "Bank Statement" / "Bank Statement Report.xlsx",
    INPUTS / "Outstanding Reporting" / "Daily Outstanding Report_NWS_VD19112026.xlsx",
]


@pytest.fixture
def live_server(tmp_path, demo_reference_files):
    class E2EConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'e2e.db'}"
        WTF_CSRF_ENABLED = True

    app = create_app(E2EConfig)
    app.config["STORAGE_DIR"] = tmp_path / "storage"
    with app.app_context():
        db.create_all()
        user = User(username="alex.tan", display_name="Alex Tan", must_change_password=False)
        user.set_password(PASSWORD)
        user.set_roles([Role.MAKER])
        db.session.add(user)
        db.session.flush()
        for kind, path in demo_reference_files.items():
            mapping.register_used_version(kind, path, user)
        db.session.commit()

    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_new_run_upload_and_match(page, live_server):
    base = live_server
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{base}/login")
    page.get_by_label("Username").fill("alex.tan")
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url(f"{base}/")

    page.get_by_role("link", name="Runs").click()
    page.get_by_role("link", name="New run").click()
    page.get_by_label("Settlement date").fill("2026-11-20")
    page.get_by_role("button", name="Continue").click()
    page.wait_for_url(f"{base}/runs/2026-11-20/inputs")
    assert page.get_by_text("Cannot run yet").is_visible()
    assert page.get_by_role("button", name="Run matching").is_disabled()

    page.locator("#inputs-card .card-header input[data-upload]").set_input_files([str(f) for f in FILES])
    page.get_by_text("Ready to run").wait_for()
    assert page.locator(".upload-added").inner_text() == "3 files added."
    assert page.locator('tr[data-row="pnr"] .input-status').inner_text() == "Ready"

    page.get_by_role("button", name="Run matching").click()
    page.wait_for_url(f"{base}/runs/2026-11-20/results?open=1", timeout=60_000)  # the next step opens
    grid = page.locator("#results-grid")
    grid.locator(".ag-row").first.wait_for()
    assert grid.locator(".ag-center-cols-container .ag-row").count() > 0

    page.get_by_role("link", name="Inputs", exact=True).click()
    assert page.get_by_text("finished").is_visible()
    assert not errors
