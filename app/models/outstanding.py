"""Outstanding Report versions (draft from closing, final uploaded by the maker, official copy)
and the differences between draft and final (US-26, US-28, US-29)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import Model
from app.models.base import Money, OutstandingKind, enum_values, utcnow


class OutstandingVersion(Model):
    __tablename__ = "outstanding_version"
    __table_args__ = (CheckConstraint(f"kind IN ({enum_values(OutstandingKind)})", name="kind_valid"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(8))
    input_file_id: Mapped[int | None] = mapped_column(ForeignKey("input_file.id"))
    engine_run_id: Mapped[int | None] = mapped_column(ForeignKey("engine_run.id"))
    sgd_difference: Mapped[Decimal | None] = mapped_column(Money)
    usd_difference: Mapped[Decimal | None] = mapped_column(Money)
    validation: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    diffs: Mapped[list[OutstandingDiff]] = relationship(
        "OutstandingDiff", back_populates="version", cascade="all, delete-orphan"
    )


class OutstandingDiff(Model):
    __tablename__ = "outstanding_diff"
    __table_args__ = (CheckConstraint("change_type IN ('added', 'removed', 'changed')", name="change_type_valid"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    outstanding_version_id: Mapped[int] = mapped_column(
        ForeignKey("outstanding_version.id", ondelete="CASCADE"), index=True
    )
    row_key: Mapped[str] = mapped_column(String(255))
    section: Mapped[str] = mapped_column(String(64))
    change_type: Mapped[str] = mapped_column(String(8))
    draft_value: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    final_value: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    reason: Mapped[str | None] = mapped_column(Text)
    reason_by_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    reason_at: Mapped[datetime | None]

    version: Mapped[OutstandingVersion] = relationship("OutstandingVersion", back_populates="diffs")
