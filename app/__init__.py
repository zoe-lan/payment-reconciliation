"""Application factory."""

from __future__ import annotations

from zoneinfo import ZoneInfo

from flask import Flask, render_template, session
from flask_login import current_user

from app.config import BaseConfig, get_config
from app.extensions import csrf, db, login_manager, migrate


def create_app(config: str | type[BaseConfig] | None = None) -> Flask:
    app = Flask(__name__)
    config_class = config if isinstance(config, type) else get_config(config)
    app.config.from_object(config_class)
    if app.config.get("REQUIRE_SECRET_KEY") and app.config["SECRET_KEY"] in ("", "change-me"):
        raise RuntimeError("SECRET_KEY is not set. Copy .env.example to .env and set a random value.")

    _configure_logging(app)
    _init_extensions(app)
    _register_blueprints(app)
    _register_hooks(app)
    _register_error_pages(app)
    _register_template_helpers(app)

    from app.cli import register_cli
    from app.tasks import celery_init_app

    register_cli(app)
    celery_init_app(app)
    if not app.testing:
        app.config["STORAGE_DIR"].mkdir(parents=True, exist_ok=True)
    return app


def _configure_logging(app: Flask) -> None:
    from app import logging_setup

    logging_setup.configure(app)


def _init_extensions(app: Flask) -> None:
    from app import models  # noqa: F401  (registers tables)

    db.init_app(app)
    migrate.init_app(app, db, render_as_batch=True, compare_type=True)
    csrf.init_app(app)

    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = None
    login_manager.session_protection = "basic"

    @login_manager.unauthorized_handler
    def unauthorized():
        from flask import jsonify, redirect, request
        from flask_login import login_url

        if request.blueprint == "api":
            return jsonify(error="Sign in required."), 401
        return redirect(login_url(login_manager.login_view, next_url=request.url))

    @login_manager.user_loader
    def load_user(user_id: str):
        from app.models import User

        try:
            raw_id, raw_version = user_id.split(".", 1)
            user = db.session.get(User, int(raw_id))
        except (ValueError, TypeError):
            return None
        if user is None or not user.is_active or str(user.session_version) != raw_version:
            return None
        return user


def _register_blueprints(app: Flask) -> None:
    from app.blueprints import SettlementDateConverter
    from app.blueprints.api import bp as api_bp
    from app.blueprints.auth import bp as auth_bp
    from app.blueprints.home import bp as home_bp
    from app.blueprints.mapping import bp as mapping_bp
    from app.blueprints.reports import bp as reports_bp
    from app.blueprints.runs import bp as runs_bp
    from app.blueprints.users import bp as users_bp
    from app.blueprints.workspace import bp as workspace_bp

    app.url_map.converters["sd"] = SettlementDateConverter
    app.register_blueprint(auth_bp)
    app.register_blueprint(home_bp)
    app.register_blueprint(runs_bp)
    app.register_blueprint(workspace_bp)
    app.register_blueprint(mapping_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(users_bp)
    app.register_blueprint(api_bp)


def _register_hooks(app: Flask) -> None:
    @app.before_request
    def keep_session_alive():
        session.permanent = True  # idle timeout = PERMANENT_SESSION_LIFETIME

    @app.before_request
    def force_password_change():
        from flask import redirect, request, url_for

        allowed = {"auth.change_password", "auth.logout", "static", "api.health"}
        if current_user.is_authenticated and current_user.must_change_password and request.endpoint not in allowed:
            return redirect(url_for("auth.change_password"))
        return None

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; font-src 'self' data:; frame-ancestors 'none'; form-action 'self'",
        )
        if response.mimetype == "text/html":
            response.headers.setdefault("Cache-Control", "no-store")
        return response


def _register_error_pages(app: Flask) -> None:
    from app.services.errors import ConflictError, PermissionDenied

    def render(code: int, title: str):
        return render_template("errors/error.html", code=code, title=title), code

    app.register_error_handler(403, lambda e: render(403, "Access denied"))
    app.register_error_handler(404, lambda e: render(404, "Page not found"))
    app.register_error_handler(409, lambda e: render(409, "Changed by someone else"))
    app.register_error_handler(413, lambda e: render(413, "File too large"))
    app.register_error_handler(500, lambda e: render(500, "Something went wrong"))
    app.register_error_handler(PermissionDenied, lambda e: render(403, "Access denied"))
    app.register_error_handler(ConflictError, lambda e: render(409, "Changed by someone else"))


def _register_template_helpers(app: Flask) -> None:
    zone = ZoneInfo(app.config["DISPLAY_TIMEZONE"])

    @app.template_filter("local_dt")
    def local_dt(value, fmt: str = "%d %b %Y %H:%M"):
        if value is None:
            return ""
        from datetime import UTC

        return value.replace(tzinfo=UTC).astimezone(zone).strftime(fmt)

    @app.template_filter("sd")
    def sd_format(value):
        return value.strftime("%d %b %Y") if value else ""

    @app.template_filter("screen_fill")
    def screen_fill(value):
        from app import ui_colours

        return ui_colours.fill(value)

    @app.template_filter("iso_date")
    def iso_date(value):
        from datetime import date

        try:
            return date.fromisoformat(str(value)[:10]).strftime("%d %b %Y")
        except ValueError:
            return value

    @app.template_filter("json_text")
    def json_text(value):
        """A stored value as readable JSON (characters such as · kept); autoescaped on the page."""
        import json

        return json.dumps(value, ensure_ascii=False, default=str)

    @app.template_filter("money")
    def money(value):
        return "" if value is None else f"{value:,.2f}"

    @app.template_filter("money_text")
    def money_text(value):
        """A stored amount (number or text) shown with two decimals; — when there is none."""
        from decimal import Decimal, InvalidOperation

        if value is None or value == "":
            return "—"
        try:
            return f"{Decimal(str(value)):,.2f}"
        except InvalidOperation:
            return str(value)

    @app.context_processor
    def inject_globals():
        from app.models import utcnow

        return {"app_name": app.config["APP_NAME"], "now_utc": utcnow()}
