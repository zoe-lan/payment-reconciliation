"""A run is one settlement date (SD); an engine run is one execution of matching or closing."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import Model, db
from app.models.base import (
    EngineRunKind,
    EngineRunStatus,
    Money,
    RunStatus,
    TimestampMixin,
    enum_values,
    utcnow,
)

if TYPE_CHECKING:
    from app.models.file import RunInput
    from app.models.user import User


class Run(TimestampMixin, Model):
    __tablename__ = "run"
    __table_args__ = (CheckConstraint(f"status IN ({enum_values(RunStatus)})", name="status_valid"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    sd: Mapped[date] = mapped_column(unique=True)
    status: Mapped[str] = mapped_column(String(16), default=RunStatus.DRAFT.value, index=True)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    maker_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    checker_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    # Set when a final decision changes after closing: the close must be run again
    close_stale: Mapped[bool] = mapped_column(default=False)
    sgd_difference: Mapped[Decimal | None] = mapped_column(Money)
    usd_difference: Mapped[Decimal | None] = mapped_column(Money)
    submitted_at: Mapped[datetime | None]
    locked_at: Mapped[datetime | None]
    locked_by_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    return_comment: Mapped[str | None] = mapped_column(Text)
    # Optimistic locking: two requests cannot silently overwrite each other
    version: Mapped[int] = mapped_column(default=1)

    __mapper_args__ = {"version_id_col": version}

    maker: Mapped[User | None] = relationship("User", foreign_keys=[maker_id])
    checker: Mapped[User | None] = relationship("User", foreign_keys=[checker_id])
    inputs: Mapped[list[RunInput]] = relationship("RunInput", back_populates="run", cascade="all, delete-orphan")
    engine_runs: Mapped[list[EngineRun]] = relationship(
        "EngineRun", back_populates="run", cascade="all, delete-orphan", order_by="EngineRun.id"
    )

    @property
    def status_enum(self) -> RunStatus:
        return RunStatus(self.status)

    def current_engine_run(self, kind: EngineRunKind) -> EngineRun | None:
        """Latest successful, non-superseded execution of the given kind."""
        stmt = (
            select(EngineRun)
            .where(
                EngineRun.run_id == self.id,
                EngineRun.kind == kind.value,
                EngineRun.status == EngineRunStatus.SUCCEEDED.value,
                EngineRun.superseded.is_(False),
            )
            .order_by(EngineRun.id.desc())
            .limit(1)
        )
        return db.session.scalars(stmt).first()


class EngineRun(Model):
    __tablename__ = "engine_run"
    __table_args__ = (
        CheckConstraint(f"kind IN ({enum_values(EngineRunKind)})", name="kind_valid"),
        CheckConstraint(f"status IN ({enum_values(EngineRunStatus)})", name="status_valid"),
        CheckConstraint("progress BETWEEN 0 AND 100", name="progress_range"),
        Index("ix_engine_run_run_kind", "run_id", "kind"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(16), default=EngineRunStatus.QUEUED.value)
    progress: Mapped[int] = mapped_column(default=0)
    message: Mapped[str | None] = mapped_column(String(255))
    # Reference files used by this execution (US-07: every run records the versions)
    dealer_mapping_version_id: Mapped[int | None] = mapped_column(ForeignKey("mapping_version.id"))
    fund_matrix_version_id: Mapped[int | None] = mapped_column(ForeignKey("mapping_version.id"))
    fund_holiday_version_id: Mapped[int | None] = mapped_column(ForeignKey("mapping_version.id"))
    requested_by_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    task_id: Mapped[str | None] = mapped_column(String(64))
    queued_at: Mapped[datetime] = mapped_column(default=utcnow)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    error: Mapped[str | None] = mapped_column(Text)
    superseded: Mapped[bool] = mapped_column(default=False)

    run: Mapped[Run] = relationship("Run", back_populates="engine_runs")
