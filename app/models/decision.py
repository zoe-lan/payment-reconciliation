"""Human decisions: final status per trade (US-13) and late-payment confirmations (US-14)."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import Model
from app.models.base import DecisionSource, Side, enum_values, utcnow

if TYPE_CHECKING:
    from app.models.user import User


class FinalDecision(Model):
    __tablename__ = "final_decision"
    __table_args__ = (
        UniqueConstraint("run_id", "side", "trans_number"),
        CheckConstraint(f"side IN ({enum_values(Side)})", name="side_valid"),
        CheckConstraint(f"source IN ({enum_values(DecisionSource)})", name="source_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id", ondelete="CASCADE"), index=True)
    side: Mapped[str] = mapped_column(String(3))
    trans_number: Mapped[str] = mapped_column(String(32))
    final_status: Mapped[str] = mapped_column(String(32))
    bank_ref: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(8))
    is_override: Mapped[bool] = mapped_column(default=False)
    program_status_at_decision: Mapped[str | None] = mapped_column(String(32))
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    decided_at: Mapped[datetime] = mapped_column(default=utcnow)
    version: Mapped[int] = mapped_column(default=1)

    __mapper_args__ = {"version_id_col": version}

    decided_by: Mapped[User | None] = relationship("User")


class LatePaymentDecision(Model):
    __tablename__ = "late_payment_decision"
    __table_args__ = (
        UniqueConstraint("run_id", "item_key"),
        CheckConstraint("decision IN ('confirm', 'advance')", name="decision_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id", ondelete="CASCADE"), index=True)
    item_key: Mapped[str] = mapped_column(String(255))
    decision: Mapped[str] = mapped_column(String(16))
    bank_ref: Mapped[str | None] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(Text)
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    decided_at: Mapped[datetime] = mapped_column(default=utcnow)
