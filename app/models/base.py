"""Shared column helpers and enumerations used by the models."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import Numeric
from sqlalchemy.orm import Mapped, mapped_column

# Money: exact decimals, never floats (ADR-010)
Money = Numeric(18, 2, asdecimal=True)
ZERO = Decimal("0.00")


def utcnow() -> datetime:
    """Current time in UTC without tzinfo. All timestamps are stored this way;
    the UI converts them to the display time zone."""
    return datetime.now(UTC).replace(tzinfo=None)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class Role(StrEnum):
    MAKER = "maker"
    CHECKER = "checker"
    VIEWER = "viewer"
    ADMIN = "admin"


class Side(StrEnum):
    REDEMPTION = "RED"
    SUBSCRIPTION = "SUB"


class RunStatus(StrEnum):
    DRAFT = "draft"
    PROCESSED = "processed"
    CLOSED = "closed"
    SUBMITTED = "submitted"
    LOCKED = "locked"
    RETURNED = "returned"


class EngineRunKind(StrEnum):
    MATCH = "match"
    CLOSE = "close"


class EngineRunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class FileType(StrEnum):
    PNR = "pnr"
    BANK_STATEMENT = "bank_statement"
    TEE = "tee"
    PLATFORM_A = "platform_a"
    PLATFORM_B = "platform_b"
    CPF_LISTING = "cpf_listing"
    REJECTION = "rejection"
    PREV_OUTSTANDING = "prev_outstanding"
    BROKER_FEE = "broker_fee"
    OUTSTANDING_FINAL = "outstanding_final"
    DEALER_MAPPING = "dealer_mapping"
    FUND_MATRIX = "fund_matrix"
    FUND_HOLIDAY = "fund_holiday"


class MappingKind(StrEnum):
    DEALER_MAPPING = "dealer_mapping"
    FUND_MATRIX = "fund_matrix"
    FUND_HOLIDAY = "fund_holiday"


class MappingStatus(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"


class DecisionSource(StrEnum):
    PROGRAM = "program"
    MAKER = "maker"


class OutstandingKind(StrEnum):
    DRAFT = "draft"
    FINAL = "final"
    OFFICIAL = "official"


def enum_values(enum_cls: type[StrEnum]) -> str:
    """SQL list for CHECK constraints, e.g. "'maker', 'checker'"."""
    return ", ".join(f"'{member.value}'" for member in enum_cls)
