"""Browser test: sign in, see Home, sign out. Run with: pytest -m e2e"""

from __future__ import annotations

import threading

import pytest
from werkzeug.serving import make_server

from app import create_app
from app.config import TestingConfig
from app.extensions import db
from app.models import Role, User
from tests.conftest import PASSWORD

pytestmark = pytest.mark.e2e


@pytest.fixture
def live_server(tmp_path):
    class E2EConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'e2e.db'}"
        WTF_CSRF_ENABLED = True

    app = create_app(E2EConfig)
    with app.app_context():
        db.create_all()
        user = User(username="alex.tan", display_name="Alex Tan", must_change_password=False)
        user.set_password(PASSWORD)
        user.set_roles([Role.MAKER])
        db.session.add(user)
        db.session.commit()

    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_sign_in_and_out(page, live_server):
    page.goto(f"{live_server}/runs")
    page.get_by_label("Username").fill("alex.tan")
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url(f"{live_server}/runs")
    assert page.get_by_role("heading", name="Runs").is_visible()
    assert page.locator(".app-nav").get_by_text("Alex Tan").is_visible()

    page.get_by_role("button", name="Sign out").click()
    page.wait_for_url(f"{live_server}/login")


def test_wrong_password(page, live_server):
    page.goto(f"{live_server}/login")
    page.get_by_label("Username").fill("alex.tan")
    page.get_by_label("Password").fill("wrong")
    page.get_by_role("button", name="Sign in").click()
    assert page.get_by_text("Invalid username or password.").is_visible()
