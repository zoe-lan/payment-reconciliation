"""Browser test: a maker changes a Dealer Mapping cell in the grid and submits the draft (5.5, US-30)."""

from __future__ import annotations

import threading

import pytest
from werkzeug.serving import make_server

from app import create_app
from app.config import TestingConfig
from app.extensions import db
from app.models import MappingChange, Role, User
from app.services import mapping
from tests.conftest import PASSWORD

pytestmark = pytest.mark.e2e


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
        db.session.commit()
        for kind, path in demo_reference_files.items():
            mapping.register_used_version(kind, path, user)
        db.session.commit()
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", app
    server.shutdown()


def test_maker_edits_a_cell_and_submits(page, live_server):
    base, app = live_server
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{base}/login")
    page.get_by_label("Username").fill("alex.tan")
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url(f"{base}/")

    page.goto(f"{base}/mapping?kind=dealer_mapping&sheet=Red_Name_Rules")
    page.locator("#edit-mapping").click()
    grid = page.locator("#edit-grid")
    cell = grid.locator(".ag-center-cols-container .ag-row").first.locator(".ag-cell").last
    cell.dblclick()
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.type("NEW PAYEE KEYWORD")
    page.keyboard.press("Enter")
    grid.locator(".ag-row.row-edited").first.wait_for()
    with app.app_context():
        assert db.session.query(MappingChange).count() == 1

    page.get_by_role("link", name="Done").click()
    assert page.get_by_text("NEW PAYEE KEYWORD").first.is_visible()
    page.get_by_role("button", name="Submit for approval").click()
    page.get_by_text("submitted for approval").wait_for()
    assert page.get_by_text("Waiting for approval").is_visible()
    assert not errors
