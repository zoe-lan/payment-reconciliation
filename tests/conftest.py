"""Shared test fixtures: an app with an empty database, the four demo roles, and a result workbook
produced by the engine from the demo data."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from app import create_app
from app.config import TestingConfig
from app.extensions import db as _db
from app.models import Role, User

PASSWORD = "Passw0rd-for-tests"


DEMO_DIR = Path(__file__).resolve().parent.parent / "demo_data" / "scenarios"


@pytest.fixture
def app(tmp_path):
    flask_app = create_app(TestingConfig)
    flask_app.config["STORAGE_DIR"] = tmp_path / "storage"
    with flask_app.app_context():
        _db.create_all()
        yield flask_app
        _db.session.remove()
        _db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def make_user(app):
    def _make(
        username: str,
        roles: list[Role],
        *,
        password: str = PASSWORD,
        active: bool = True,
        must_change: bool = False,
    ) -> User:
        user = User(
            username=username,
            display_name=username.replace(".", " ").title(),
            is_active=active,
            must_change_password=must_change,
        )
        user.set_password(password)
        user.set_roles(roles)
        _db.session.add(user)
        _db.session.commit()
        return user

    return _make


@pytest.fixture
def users(make_user) -> dict[str, User]:
    return {
        "maker": make_user("alex.tan", [Role.MAKER]),
        "checker": make_user("bella.lim", [Role.CHECKER]),
        "viewer": make_user("chris.wong", [Role.VIEWER]),
        "admin": make_user("admin", [Role.ADMIN]),
    }


def login(client, username: str, password: str = PASSWORD, next_url: str | None = None):
    url = "/login" + (f"?next={next_url}" if next_url else "")
    return client.post(url, data={"username": username, "password": password})


@pytest.fixture(scope="session")
def demo_sd() -> date:
    return date.fromisoformat(json.loads((DEMO_DIR / "scenarios.json").read_text())["sd"])


@pytest.fixture(scope="session")
def demo_result(tmp_path_factory, demo_sd) -> Path:
    """The engine's result workbook for the demo data (run once per test session)."""
    from app.engine_adapter import runner

    work = tmp_path_factory.mktemp("demo-engine")
    config = runner.write_config(DEMO_DIR / "engine.ini", work)
    return runner.run_matching(demo_sd, config)


@pytest.fixture
def demo_reference_files():
    from app.models import MappingKind

    inputs = DEMO_DIR / "inputs"
    return {
        MappingKind.DEALER_MAPPING: inputs / "Dealer Mapping.xlsx",
        MappingKind.FUND_MATRIX: inputs / "Fund Matrix.xlsx",
        MappingKind.FUND_HOLIDAY: inputs / "Fund Holiday 2026.xlsx",
    }


@pytest.fixture
def imported(app, demo_result, demo_reference_files):
    """The demo result saved in the database; returns the engine run."""
    from app.services import results

    engine_run = results.import_result(demo_result, reference_files=demo_reference_files)
    _db.session.commit()
    return engine_run
