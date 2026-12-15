"""Application logs: one line per event, as JSON (for a log platform) or text (for a terminal).

LOG_FORMAT=json writes each record as one JSON object with the time in UTC, the level, the logger, the
message and the request id, so the lines of one request can be found together. LOG_FORMAT=text keeps the
plain format. Each request (except static files and the health check) adds one "request" line with the
method, path, status, duration and user id. Query strings and request bodies are never logged.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
import uuid
from datetime import UTC, datetime

from flask import Flask, g, has_request_context, request
from flask_login import current_user

REQUEST_ID_HEADER = "X-Request-ID"
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
# Fields a log call may pass with extra={...}; anything else stays out of the JSON line.
EXTRA_FIELDS = ("method", "path", "status", "duration_ms", "user_id", "sd", "engine_run_id")
SKIPPED_ENDPOINTS = {"static", "api.health"}

request_logger = logging.getLogger("app.request")


def one_line(text: str) -> str:
    """Text from the request, made safe for a log line: a line break in it (an encoded %0A in the path)
    would otherwise start a fake log line in the text format."""
    return text.replace("\r", "\\r").replace("\n", "\\n")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = getattr(record, "request_id", None)
        if request_id:
            entry["request_id"] = request_id
        for field in EXTRA_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                entry[field] = value
        if record.exc_info:
            entry["error"] = self.formatException(record.exc_info)
        return json.dumps(entry, default=str)


class RequestIdFilter(logging.Filter):
    """Adds the id of the current request (if any) to every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "request_id"):
            record.request_id = g.get("request_id") if has_request_context() else None
        return True


def configure(app: Flask) -> None:
    _configure_handler(app)
    if app.config.get("LOG_REQUESTS"):
        _register_request_log(app)


def _configure_handler(app: Flask) -> None:
    if app.testing or app.debug:
        return  # pytest captures logs; the development server prints its own
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(RequestIdFilter())
    if app.config.get("LOG_FORMAT") == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s [%(request_id)s]: %(message)s"))
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(app.config.get("LOG_LEVEL", "INFO"))


def _register_request_log(app: Flask) -> None:
    @app.before_request
    def start_request_log():
        incoming = request.headers.get(REQUEST_ID_HEADER, "")
        g.request_id = incoming if _VALID_REQUEST_ID.match(incoming) else uuid.uuid4().hex[:16]
        g.request_started = time.perf_counter()

    @app.after_request
    def write_request_log(response):
        request_id = g.get("request_id")
        if request_id:
            response.headers.setdefault(REQUEST_ID_HEADER, request_id)
        if request.endpoint in SKIPPED_ENDPOINTS or "request_started" not in g:
            return response
        method, path = one_line(request.method), one_line(request.path)
        request_logger.info(
            "%s %s %s",
            method,
            path,
            response.status_code,
            extra={
                "request_id": request_id,
                "method": method,
                "path": path,
                "status": response.status_code,
                "duration_ms": round((time.perf_counter() - g.request_started) * 1000, 1),
                "user_id": current_user.id if current_user.is_authenticated else None,
            },
        )
        return response
