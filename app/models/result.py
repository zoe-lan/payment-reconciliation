"""Engine output. Trades, match groups and checks are typed columns (queried and joined);
display-only sheets are stored as JSON rows (ADR-006)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import Model
from app.models.base import Money, Side, enum_values


class MatchGroup(Model):
    __tablename__ = "match_group"
    __table_args__ = (CheckConstraint(f"side IN ({enum_values(Side)})", name="side_valid"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    engine_run_id: Mapped[int] = mapped_column(ForeignKey("engine_run.id", ondelete="CASCADE"), index=True)
    side: Mapped[str] = mapped_column(String(3))
    group_key: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(32))
    reason_code: Mapped[str | None] = mapped_column(String(64))
    bank_ref: Mapped[str | None] = mapped_column(String(64))
    total: Mapped[Decimal | None] = mapped_column(Money)

    checks: Mapped[list[CheckResult]] = relationship(
        "CheckResult", back_populates="group", cascade="all, delete-orphan"
    )


class CheckResult(Model):
    __tablename__ = "check_result"
    __table_args__ = (CheckConstraint("result IN ('pass', 'fail', 'skip')", name="result_valid"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    match_group_id: Mapped[int] = mapped_column(ForeignKey("match_group.id", ondelete="CASCADE"), index=True)
    check_name: Mapped[str] = mapped_column(String(64))
    expected: Mapped[str | None] = mapped_column(Text)
    actual: Mapped[str | None] = mapped_column(Text)
    result: Mapped[str] = mapped_column(String(8))

    group: Mapped[MatchGroup] = relationship("MatchGroup", back_populates="checks")


class TradeResult(Model):
    __tablename__ = "trade_result"
    __table_args__ = (
        CheckConstraint(f"side IN ({enum_values(Side)})", name="side_valid"),
        Index("ix_trade_result_engine_run_side", "engine_run_id", "side"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    engine_run_id: Mapped[int] = mapped_column(ForeignKey("engine_run.id", ondelete="CASCADE"))
    side: Mapped[str] = mapped_column(String(3))
    pr_row: Mapped[int | None]
    trans_number: Mapped[str] = mapped_column(String(32), index=True)
    dealer_account: Mapped[str | None] = mapped_column(String(32))
    dealer_name: Mapped[str | None] = mapped_column(String(255))
    fund: Mapped[str | None] = mapped_column(String(32))
    td: Mapped[date | None]
    sd: Mapped[date | None]
    currency: Mapped[str | None] = mapped_column(String(3))
    gross: Mapped[Decimal | None] = mapped_column(Money)
    net: Mapped[Decimal | None] = mapped_column(Money)
    program_status: Mapped[str] = mapped_column(String(32))
    reason_code: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(Text)
    remarks: Mapped[str | None] = mapped_column(String(255))
    suggested_refs: Mapped[list[str] | None] = mapped_column(JSON)
    pr_status: Mapped[str | None] = mapped_column(String(32))
    match_group_id: Mapped[int | None] = mapped_column(ForeignKey("match_group.id", ondelete="SET NULL"))

    group: Mapped[MatchGroup | None] = relationship("MatchGroup")


class ResultRow(Model):
    __tablename__ = "result_row"
    __table_args__ = (Index("ix_result_row_engine_run_sheet", "engine_run_id", "sheet", "row_no"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    engine_run_id: Mapped[int] = mapped_column(ForeignKey("engine_run.id", ondelete="CASCADE"))
    sheet: Mapped[str] = mapped_column(String(64))
    row_no: Mapped[int]
    colour: Mapped[str | None] = mapped_column(String(16))
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
