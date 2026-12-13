"""Browser test: a maker sets a trade's final status in the match detail panel (5.3, US-13, US-15)."""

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
        user = User(username="alex.tan", display_name="Alex Tan", must_change_password=False)
        user.set_password(PASSWORD)
        user.set_roles([Role.MAKER])
        db.session.add(user)
        engine_run = results.import_result(demo_result, reference_files=demo_reference_files)
        db.session.commit()
        sd = engine_run.run.sd.isoformat()

    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", sd
    server.shutdown()


def test_maker_finalises_a_trade_in_the_panel(page, live_server):
    base, sd = live_server
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{base}/login")
    page.get_by_label("Username").fill("alex.tan")
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url(f"{base}/")

    page.goto(f"{base}/runs/{sd}/results?side=RED")
    grid = page.locator("#results-grid")
    grid.locator(".ag-row").first.wait_for()
    badge = page.locator("#open-badge")
    before = int(badge.inner_text().split()[0])
    assert before > 0

    page.get_by_label("Not finalised only").check()
    grid.locator(".ag-pinned-left-cols-container .ag-row").first.click()
    panel = page.locator("#detail-panel")
    panel.get_by_label("Final status").select_option("Reconciled")
    panel.get_by_label("Reason").fill("Payee confirmed by the dealer")
    panel.get_by_role("button", name="Save final status").click()
    panel.get_by_role("button", name="Remove decision").wait_for()
    assert panel.get_by_text("Payee confirmed by the dealer").is_visible()
    assert panel.get_by_role("status").inner_text().startswith("Saved. Final status: Reconciled")
    panel.get_by_role("button", name="Close").click()
    panel.wait_for(state="hidden")
    page.get_by_label("Not finalised only").uncheck()
    pinned = grid.locator(".ag-pinned-left-cols-container")
    pinned.get_by_text("Maker").first.wait_for()  # the Final status column shows the decision at once
    assert pinned.get_by_text("Maker").count() == 1
    assert int(badge.inner_text().split()[0]) == before - 1
    assert not errors
