"""Browser test: the maker edits the Outstanding draft in the grid and saves it as the final report (US-33),
then opens the Reports page (US-34–US-37). The SD is prepared through the web as a maker would."""

from __future__ import annotations

import io
import re
import threading
from datetime import date

import pytest
from playwright.sync_api import expect
from werkzeug.serving import make_server

from app import create_app
from app.config import TestingConfig
from app.extensions import db
from app.models import EditLock, MappingKind, Role, User
from app.services import mapping, outstanding, results
from tests.conftest import PASSWORD
from tests.integration.conftest import FILES
from tests.integration.test_review_flow import SCENARIOS, _story_finals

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
        maker = User(username="alex.tan", display_name="Alex Tan", must_change_password=False)
        maker.set_password(PASSWORD)
        maker.set_roles([Role.MAKER])
        db.session.add(maker)
        db.session.commit()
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
        client.post(f"/runs/{sd}/close", headers={"Accept": "application/json"})
        client.post("/logout")
        db.session.query(EditLock).delete()
        db.session.commit()

    app = create_app(E2EConfig)
    app.config["STORAGE_DIR"] = tmp_path / "storage"
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", sd, app
    server.shutdown()


def test_edit_the_draft_save_it_and_open_the_reports(page, live_server):
    base, sd, app = live_server
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"{base}/login")
    page.get_by_label("Username").fill("alex.tan")
    page.get_by_label("Password").fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url(f"{base}/")

    page.goto(f"{base}/runs/{sd}/outstanding")
    page.get_by_role("link", name="Edit draft").click()
    page.wait_for_url(f"{base}/runs/{sd}/outstanding/edit")
    yellow = page.locator(".ag-cell.cell-yellow")
    yellow.first.wait_for()
    counter = page.locator("#oe-yellow")
    before = int(counter.inner_text().split()[0])  # "N yellow cells to fill"
    yellow.first.dblclick()
    page.keyboard.press("ControlOrMeta+a")
    page.keyboard.type("NWAE")
    page.keyboard.press("Enter")
    expect(counter).to_have_text(re.compile(rf"^{before - 1} yellow cells? to fill"))
    expect(page.locator(".ag-cell.cell-changed")).to_have_count(1)

    page.get_by_role("button", name="Save final").click()
    page.wait_for_url(f"{base}/runs/{sd}/outstanding")
    assert page.get_by_text("Final report saved").is_visible()
    assert page.get_by_text("Saved in the browser").is_visible()
    with app.app_context():
        version = outstanding.latest_final(results.get_run(date.fromisoformat(sd)))
        assert version.validation["source"] == "web"
        assert len(version.validation["to_fill"]) == before - 1
    assert page.get_by_role("link", name="Edit final").is_visible()

    page.get_by_role("link", name="Reports", exact=True).click()
    page.wait_for_url(f"{base}/reports")
    page.get_by_label("SD from").fill("2026-11-01")
    page.get_by_label("SD to").fill("2026-11-30")
    page.get_by_role("button", name="Apply").click()
    page.wait_for_url(re.compile(r"/reports\?from=2026-11-01&to=2026-11-30"))
    for chart in ("#exceptions-chart", "#dealers-chart"):
        expect(page.locator(chart)).to_have_attribute("style", re.compile("box-sizing"))  # drawn by Chart.js
    expect(page.locator("#delays tbody tr")).to_have_count(2)  # the CNR and the DNR of SD 20 Nov
    assert page.get_by_text("Final report · SD 20 Nov 2026").is_visible()
    assert errors == []
