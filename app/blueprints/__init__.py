"""URL groups (blueprints). Views stay thin: read the request, call a service, render the answer."""

from __future__ import annotations

from datetime import date

from werkzeug.routing import BaseConverter, ValidationError


class SettlementDateConverter(BaseConverter):
    """SD in URLs as an ISO date (2026-11-24): sorts well and cannot swap day and month."""

    regex = r"\d{4}-\d{2}-\d{2}"

    def to_python(self, value: str) -> date:
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ValidationError() from exc

    def to_url(self, value: date) -> str:
        return value.isoformat()
