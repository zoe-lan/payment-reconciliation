"""Logs: one JSON object per line with the request id; one line per request; the id is echoed back."""

from __future__ import annotations

import json
import logging
import sys

from app.logging_setup import JsonFormatter, RequestIdFilter, one_line


def test_a_record_becomes_one_json_line():
    record = logging.LogRecord("app.services.matching", logging.INFO, __file__, 1, "Run %s done", (7,), None)
    record.request_id, record.sd, record.password = "abc123", "2026-11-20", "secret"
    line = JsonFormatter().format(record)
    entry = json.loads(line)
    assert "\n" not in line
    assert entry["level"] == "INFO" and entry["logger"] == "app.services.matching"
    assert entry["message"] == "Run 7 done" and entry["request_id"] == "abc123"
    assert entry["sd"] == "2026-11-20"
    assert "password" not in entry  # only the listed extra fields are written
    assert entry["time"].endswith("+00:00")


def test_an_error_keeps_its_traceback():
    try:
        raise ValueError("bad file")
    except ValueError:
        record = logging.LogRecord("app", logging.ERROR, __file__, 1, "Failed", (), sys.exc_info())
    entry = json.loads(JsonFormatter().format(record))
    assert "ValueError: bad file" in entry["error"]


def test_records_outside_a_request_have_no_request_id(app):
    record = logging.LogRecord("app", logging.INFO, __file__, 1, "x", (), None)
    assert RequestIdFilter().filter(record) and record.request_id is None


def test_each_request_is_logged_once_with_its_id(client, caplog):
    caplog.set_level(logging.INFO, logger="app.request")
    response = client.get("/login", headers={"X-Request-ID": "trace-42"})
    assert response.headers["X-Request-ID"] == "trace-42"
    [record] = [r for r in caplog.records if r.name == "app.request"]
    assert (record.method, record.path, record.status) == ("GET", "/login", 200)
    assert record.request_id == "trace-42"
    assert record.duration_ms >= 0 and record.user_id is None

    caplog.clear()
    response = client.get("/api/health?token=abc", headers={"X-Request-ID": "not valid!"})
    generated = response.headers["X-Request-ID"]
    assert generated != "not valid!" and len(generated) == 16
    assert not [r for r in caplog.records if r.name == "app.request"]  # the health check is not logged


def test_request_text_cannot_start_a_new_log_line():
    assert one_line("/runs\nINFO fake entry\r") == "/runs\\nINFO fake entry\\r"
    assert one_line("/runs/2026-11-03") == "/runs/2026-11-03"
