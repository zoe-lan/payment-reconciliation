"""Account management screen (US-23) and the health endpoint."""

import re

import pytest

from app.extensions import db
from app.models import User
from tests.conftest import login


@pytest.mark.parametrize("username", ["alex.tan", "bella.lim", "chris.wong"])
def test_users_page_is_admin_only(client, users, username):
    login(client, username)
    assert client.get("/users").status_code == 403
    assert client.post("/users/new", data={}).status_code == 403


def test_admin_creates_user_who_must_change_password(client, users):
    login(client, "admin")
    response = client.post(
        "/users/new", data={"username": "dana.ng", "display_name": "Dana Ng", "roles": ["maker", "checker"]}
    )
    page = response.get_data(as_text=True)
    assert response.status_code == 200
    temp = re.search(r'data-testid="temp-password">([^<]+)<', page).group(1)
    user = db.session.query(User).filter_by(username="dana.ng").one()
    assert user.role_names == ["maker", "checker"]

    client.post("/logout")
    login(client, "dana.ng", temp)
    assert client.get("/").headers["Location"] == "/account/password"


def test_admin_deactivates_and_reactivates(client, users):
    login(client, "admin")
    maker_id = users["maker"].id
    client.post(f"/users/{maker_id}/deactivate")
    assert db.session.get(User, maker_id).is_active is False
    client.post(f"/users/{maker_id}/activate")
    assert db.session.get(User, maker_id).is_active is True


def test_admin_cannot_deactivate_self(client, users):
    login(client, "admin")
    response = client.post(f"/users/{users['admin'].id}/deactivate", follow_redirects=True)
    assert "You cannot deactivate your own account." in response.get_data(as_text=True)


def test_health(app, client):
    app.config["STORAGE_DIR"].mkdir(parents=True, exist_ok=True)
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json == {"status": "ok", "database": "ok", "storage": "ok", "queue": "not used"}

    app.config["STORAGE_DIR"] = app.config["STORAGE_DIR"] / "missing"
    response = client.get("/api/health")
    assert response.status_code == 503 and response.json["status"] == "degraded"
    assert response.json["storage"] == "unavailable"
