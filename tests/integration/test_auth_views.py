"""Sign-in pages, sessions and security headers through the HTTP layer."""

import pytest

from app import create_app
from app.config import TestingConfig
from app.extensions import db
from app.models import Role
from app.services import users as user_service
from tests.conftest import PASSWORD, login


def test_pages_require_sign_in(client):
    response = client.get("/runs")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_sign_in_and_out(client, users):
    response = login(client, "alex.tan")
    assert response.status_code == 302 and response.headers["Location"] == "/"
    page = client.get("/").get_data(as_text=True)
    assert "Alex Tan" in page and "Maker" in page
    assert client.get("/logout").status_code == 405  # sign-out is POST only
    client.post("/logout")
    assert client.get("/").status_code == 302


def test_wrong_password_message(client, users):
    response = login(client, "alex.tan", "wrong")
    assert response.status_code == 200
    assert "Invalid username or password." in response.get_data(as_text=True)


def test_locked_message_after_five_failures(client, users):
    for _ in range(5):
        login(client, "alex.tan", "wrong")
    response = login(client, "alex.tan")
    assert "Account locked. Try again later." in response.get_data(as_text=True)


def test_redirect_after_sign_in_stays_on_this_site(client, users):
    assert login(client, "alex.tan", next_url="/runs").headers["Location"] == "/runs"
    client.post("/logout")
    assert login(client, "alex.tan", next_url="https://example.com/x").headers["Location"] == "/"


@pytest.mark.parametrize(
    ("next_url", "expected"),
    [
        ("//example.com/x", "/"),  # another host without a scheme
        ("/\\example.com/x", "/"),  # browsers read "/\\" as "//"
        ("javascript:alert(1)", "/"),
        ("/no-such-page", "/"),
        ("/static/app.css", "/"),
        ("/runs?view=all&view=mine", "/runs?view=all&view=mine"),  # query kept
        ("/runs?_external=1&_scheme=javascript", "/runs"),  # url_for options dropped
    ],
)
def test_redirect_after_sign_in_only_to_pages_of_this_application(client, users, next_url, expected):
    response = client.post(
        "/login", query_string={"next": next_url}, data={"username": "alex.tan", "password": PASSWORD}
    )
    assert response.status_code == 302 and response.headers["Location"] == expected


def test_first_sign_in_requires_new_password(client, make_user):
    make_user("new.user", [Role.VIEWER], must_change=True)
    login(client, "new.user")
    assert client.get("/runs").headers["Location"] == "/account/password"
    response = client.post(
        "/account/password",
        data={
            "current_password": PASSWORD,
            "new_password": "Brand-new-pw-2026",
            "confirm_password": "Brand-new-pw-2026",
        },
    )
    assert response.headers["Location"] == "/"
    assert client.get("/runs").status_code == 200


def test_password_reset_by_admin_ends_existing_session(client, users):
    login(client, "alex.tan")
    assert client.get("/runs").status_code == 200
    user_service.reset_password(users["admin"], users["maker"])
    assert client.get("/runs").status_code == 302


def test_deactivated_user_is_signed_out(client, users):
    login(client, "alex.tan")
    user_service.set_active(users["admin"], users["maker"], False)
    assert client.get("/runs").status_code == 302


def test_security_headers(client):
    response = client.get("/login")
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "script-src 'self'" in response.headers["Content-Security-Policy"]


class CsrfConfig(TestingConfig):
    WTF_CSRF_ENABLED = True


@pytest.fixture
def csrf_client():
    app = create_app(CsrfConfig)
    with app.app_context():
        db.create_all()
        yield app.test_client()
        db.drop_all()


def test_form_without_csrf_token_is_rejected(csrf_client):
    response = csrf_client.post("/login", data={"username": "a", "password": "b"})
    assert response.status_code == 400
