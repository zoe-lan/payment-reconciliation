"""Browser test for the read-only workspace (5.1): results grid, match detail, sources, mapping."""

from __future__ import annotations

import threading

import pytest
from werkzeug.serving import make_server

from app import create_app
from app.config import TestingConfig
from app.extensions import db
from app.models import Role, User
from app.services import results
from tests.conftest import PASSWORD

pytestmark = pytest.mark.e2e


@pytest.fixture
def live_server(tmp_path, demo_result, demo_reference_files):
    class E2EConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'e2e.db'}"
        WTF_CSRF_ENABLED = True

    app = create_app(E2EConfig)
    app.config["STORAGE_DIR"] = tmp_path / "storage"
    with app.app_context():
        db.create_all()
        user = User(username="chris.wong", display_name="Chris Wong", must_change_password=False)
        user.set_password(PASSWORD)
        user.set_roles([Role.VIEWER])
        db.session.add(user)
        engine_run = results.import_result(demo_result, reference_files=demo_reference_files)
        db.session.commit()
        sd = engine_run.run.sd.isoformat()

    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", sd
    server.shutdown()


def _sign_in(page, base):
    page.goto(f"{base}/login")
    page.get_by_label("Username").fill("chris.wong")
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url(f"{base}/")


def test_results_and_match_detail(page, live_server):
    base, sd = live_server
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    _sign_in(page, base)

    page.get_by_role("link", name="Runs").click()
    page.locator("table a").first.click()
    page.wait_for_url(f"{base}/runs/{sd}/results")
    grid = page.locator("#results-grid")
    grid.locator(".ag-row").first.wait_for()
    assert grid.locator(".ag-center-cols-container .ag-row").count() > 0

    page.get_by_label("Not finalised only").check()
    pinned = grid.locator(".ag-pinned-left-cols-container")
    assert pinned.get_by_text("Reconciled", exact=True).count() == 0

    pinned.get_by_text("Name Mismatch").first.click()
    panel = page.locator("#detail-panel")
    panel.get_by_text("Beneficiary").wait_for()
    assert panel.get_by_role("cell", name="Fail").count() == 1
    assert not errors


def test_sources_and_mapping(page, live_server):
    base, sd = live_server
    _sign_in(page, base)
    page.goto(f"{base}/runs/{sd}/sources")
    page.locator("#sheet-grid .ag-row").first.wait_for()
    assert page.locator(".legend").get_by_text("Collection account").is_visible()
    page.get_by_role("link", name="Mapping").click()
    page.locator("#sheet-grid .ag-row").first.wait_for()
    assert page.get_by_text("Active v1").is_visible()


def test_home_chart_opens_filtered_results(page, live_server):
    base, sd = live_server
    _sign_in(page, base)
    legend = page.locator("#stage-legend")
    legend.get_by_text("Name Mismatch").wait_for()
    page.get_by_role("button", name="Inputs").click()
    assert legend.get_by_text("Redemption").is_visible()
    page.get_by_role("button", name="Matching").click()
    legend.get_by_text("Name Mismatch").click()
    page.wait_for_url(f"{base}/runs/{sd}/results?side=RED&status=Name+Mismatch")
    pinned = page.locator("#results-grid .ag-pinned-left-cols-container")
    pinned.get_by_text("Name Mismatch").first.wait_for()
    assert pinned.get_by_text("Reconciled", exact=True).count() == 0
