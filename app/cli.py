"""Command-line tasks: accounts (create, demo, reset password), worker check, import result, demo run."""

from __future__ import annotations

import os
from pathlib import Path

import click
from flask import Flask
from sqlalchemy import func, select

from app.extensions import db
from app.models import Role, User
from app.services import audit
from app.services.auth import validate_password

DEMO_USERS = [
    ("alex.tan", "Alex Tan", [Role.MAKER]),
    ("bella.lim", "Bella Lim", [Role.CHECKER]),
    ("chris.wong", "Chris Wong", [Role.VIEWER]),
    ("admin", "System Admin", [Role.ADMIN]),
]


def _create(username: str, display_name: str, roles: list[Role], password: str, force_change: bool) -> User:
    user = User(username=username, display_name=display_name, must_change_password=force_change)
    user.set_password(password)
    user.set_roles(list(roles))
    db.session.add(user)
    db.session.flush()
    audit.record("user_created", "user", user.id, after={"username": username, "roles": [r.value for r in roles]})
    return user


def register_cli(app: Flask) -> None:
    @app.cli.command("create-user")
    @click.option("--username", required=True)
    @click.option("--display-name", required=True)
    @click.option("--role", "roles", multiple=True, required=True, type=click.Choice([r.value for r in Role]))
    @click.password_option()
    def create_user(username: str, display_name: str, roles: tuple[str, ...], password: str) -> None:
        """Create an account (first admin, or scripted setup)."""
        if db.session.scalars(select(User).where(func.lower(User.username) == username.lower())).first():
            raise click.ClickException("Username already exists.")
        validate_password(password, username)
        _create(username, display_name, [Role(r) for r in roles], password, force_change=False)
        db.session.commit()
        click.echo(f"Created {username}.")

    @app.cli.command("seed-demo-users")
    @click.option("--if-empty", is_flag=True, help="Do nothing when any account exists.")
    @click.option("--force-change/--no-force-change", default=True, help="Require a new password at first sign-in.")
    def seed_demo_users(if_empty: bool, force_change: bool) -> None:
        """Create the demo accounts. Password from DEMO_PASSWORD."""
        if if_empty and db.session.scalar(select(func.count(User.id))):
            click.echo("Accounts already exist; nothing to do.")
            return
        password = os.environ.get("DEMO_PASSWORD", "")
        validate_password(password)
        created = []
        for username, display_name, roles in DEMO_USERS:
            exists = db.session.scalars(select(User).where(User.username == username)).first()
            if exists is None:
                _create(username, display_name, roles, password, force_change)
                created.append(username)
        db.session.commit()
        click.echo("Created: " + (", ".join(created) if created else "none"))

    @app.cli.command("reset-password")
    @click.option("--username", required=True)
    def reset_password(username: str) -> None:
        """Give an account a temporary password and unlock it (for a forgotten password or a lockout).
        A new password is required at the next sign-in."""
        from app.services.users import generate_temporary_password

        user = db.session.scalars(select(User).where(func.lower(User.username) == username.lower())).first()
        if user is None:
            raise click.ClickException(f"No account '{username}'.")
        temporary = generate_temporary_password()
        user.set_password(temporary)
        user.must_change_password = True
        user.failed_attempts = 0
        user.locked_until = None
        user.session_version += 1
        audit.record("password_reset", "user", user.id, after={"via": "command line"})
        db.session.commit()
        click.echo(f"Temporary password for {user.username}: {temporary}")
        click.echo("Sign in with it; a new password is required at the next sign-in.")

    @app.cli.command("worker-check")
    def worker_check() -> None:
        """Send a ping task through the queue (the worker log shows it arriving)."""
        from app.tasks.jobs import ping

        if app.config["CELERY"]["task_always_eager"]:
            click.echo("Eager mode: " + ping.apply().get())
        else:
            result = ping.delay()
            click.echo(f"Queued ping task {result.id}; see the worker log.")

    @app.cli.command("import-result")
    @click.argument("result_file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option("--sd", type=click.DateTime(formats=["%Y-%m-%d"]), help="Expected SD (checked against the file).")
    @click.option("--mapping", "dealer_mapping", type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option("--fund-matrix", type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option("--fund-holiday", type=click.Path(exists=True, dir_okay=False, path_type=Path))
    @click.option("--user", "username", help="Account recorded as having done the import.")
    def import_result(result_file, sd, dealer_mapping, fund_matrix, fund_holiday, username) -> None:
        """Save a result workbook produced by the command-line engine (run_recon.py)."""
        from app.models import MappingKind
        from app.services import results
        from app.services.errors import ServiceError

        user = None
        if username:
            user = db.session.scalars(select(User).where(User.username == username)).first()
            if user is None:
                raise click.ClickException(f"No account '{username}'.")
        files = {
            MappingKind.DEALER_MAPPING: dealer_mapping,
            MappingKind.FUND_MATRIX: fund_matrix,
            MappingKind.FUND_HOLIDAY: fund_holiday,
        }
        try:
            engine_run = results.import_result(
                result_file,
                sd=sd.date() if sd else None,
                user=user,
                reference_files={k: v for k, v in files.items() if v is not None},
            )
        except (ServiceError, ValueError) as exc:
            db.session.rollback()
            raise click.ClickException(str(exc)) from exc
        db.session.commit()
        click.echo(f"Imported SD {engine_run.run.sd:%d %b %Y} (engine run {engine_run.id}).")

    @app.cli.command("load-demo")
    @click.option("--if-empty", is_flag=True, help="Do nothing when any run exists.")
    @click.option("--days", type=click.IntRange(min=1), help="Only the first N working days of the month.")
    def load_demo(if_empty: bool, days: int | None) -> None:
        """Take the system through the demo month (demo_data/month/): every SD matched, closed and locked.
        SDs already loaded are skipped, so the command can be run again after an interruption."""
        from app.models import Run
        from app.services import demo

        if if_empty and db.session.scalar(select(func.count(Run.id))):
            click.echo("Runs already exist; nothing to do.")
            return
        try:
            done = demo.load_month(days=days, log=click.echo)
        except demo.DemoLoadError as err:
            db.session.rollback()
            raise click.ClickException(str(err)) from err
        click.echo(f"{len(done)} SDs loaded and locked.")
