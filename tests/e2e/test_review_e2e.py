"""Browser test of the maker / checker flow (5.4, US-17–US-20): the maker submits, cannot approve their own
SD, and the checker approves and locks it. The SD is prepared through the web as a maker would."""

from __future__ import annotations

import io
import threading
from datetime import date

import pytest
from werkzeug.serving import make_server

from app import create_app
from app.config import TestingConfig
from app.extensions import db
from app.models import EditLock, MappingKind, Role, User
from app.services import mapping, results
from tests.conftest import PASSWORD
from tests.integration.conftest import FILES
from tests.integration.test_review_flow import SCENARIOS, _close_and_upload_final, _story_finals

pytestmark = pytest.mark.e2e


@pytest.fixture
def live_server(tmp_path, demo_reference_files):
    database = f"sqlite:///{tmp_path / 'e2e.db'}"

    class Prepare(TestingConfig):
        SQLALCHEMY_DATABASE_URI = database

    class E2EConfig(TestingConfig):
        SQLALCHEMY_DATABASE_URI = database
        WTF_CSRF_ENABLED = True

    setup = create_app(Prepare)
    setup.config["STORAGE_DIR"] = tmp_path / "storage"
    with setup.app_context():
        db.create_all()
        for username, name, role in (
            ("alex.tan", "Alex Tan", Role.MAKER),
            ("bella.lim", "Bella Lim", Role.CHECKER),
        ):
            user = User(username=username, display_name=name, must_change_password=False)
            user.set_password(PASSWORD)
            user.set_roles([role])
            db.session.add(user)
        db.session.commit()
        maker = db.session.query(User).filter_by(username="alex.tan").one()
        for kind, path in demo_reference_files.items():
            mapping.register_used_version(MappingKind(kind), path, maker)
        db.session.commit()
        client = setup.test_client()
        client.post("/login", data={"username": "alex.tan", "password": PASSWORD})
        sd = SCENARIOS["sd"]
        client.post("/runs/new", data={"sd": sd})
        for path in FILES:
            client.post(
                f"/runs/{sd}/inputs",
                data={"file": (io.BytesIO(path.read_bytes()), path.name)},
                headers={"Accept": "application/json"},
                content_type="multipart/form-data",
            )
        client.post(f"/runs/{sd}/match", headers={"Accept": "application/json"})
        run = results.get_run(date.fromisoformat(sd))
        _story_finals(client, run, SCENARIOS["trades"])
        _close_and_upload_final(client, run)
        client.post("/logout")
        db.session.query(EditLock).delete()
        db.session.commit()

    app = create_app(E2EConfig)
    app.config["STORAGE_DIR"] = tmp_path / "storage"
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", sd
    server.shutdown()


def _sign_in(page, base, username):
    page.goto(f"{base}/login")
    page.get_by_label("Username").fill(username)
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url(f"{base}/")


def test_maker_submits_and_checker_approves(page, live_server):
    base, sd = live_server
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    _sign_in(page, base, "alex.tan")
    page.goto(f"{base}/runs/{sd}/review")
    assert page.locator(".review-conditions .not-done").count() == 0
    assert page.get_by_text("7 of 7 done").is_visible()
    page.get_by_role("button", name="Submit for review").click()
    page.get_by_text("Submitted for review.").wait_for()
    assert page.locator("#approve-run").count() == 0
    page.get_by_role("button", name="Sign out").click()

    _sign_in(page, base, "bella.lim")
    page.goto(f"{base}/runs/{sd}/review")
    assert page.get_by_role("heading", name="Changes by hand").is_visible()
    page.get_by_role("button", name="Approve and lock").click()
    page.get_by_text("Approved and locked.").wait_for()
    assert page.locator(".workspace-header").get_by_text("Locked").is_visible()
    assert page.get_by_role("link", name="Daily Outstanding Report_NWS_VD20112026.xlsx").is_visible()

    page.goto(f"{base}/runs/{sd}/audit")
    assert page.get_by_role("cell", name="Approved and locked").is_visible()
    assert not errors
