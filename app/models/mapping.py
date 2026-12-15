"""Versions of the reference workbooks: Dealer Mapping, Fund Matrix, Fund Holiday (US-07, ADR-008)."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, CheckConstraint, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import Model, db
from app.models.base import MappingKind, MappingStatus, enum_values, utcnow

if TYPE_CHECKING:
    from app.models.file import InputFile
    from app.models.user import User


class MappingVersion(Model):
    __tablename__ = "mapping_version"
    __table_args__ = (
        UniqueConstraint("kind", "version_no"),
        CheckConstraint(f"kind IN ({enum_values(MappingKind)})", name="kind_valid"),
        CheckConstraint(f"status IN ({enum_values(MappingStatus)})", name="status_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    version_no: Mapped[int]
    input_file_id: Mapped[int] = mapped_column(ForeignKey("input_file.id"))
    status: Mapped[str] = mapped_column(String(16), default=MappingStatus.PENDING.value)
    validation: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    diff_summary: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    uploaded_by_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    uploaded_at: Mapped[datetime] = mapped_column(default=utcnow)
    activated_by_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    activated_at: Mapped[datetime | None]

    input_file: Mapped[InputFile] = relationship("InputFile")
    uploaded_by: Mapped[User | None] = relationship("User", foreign_keys=[uploaded_by_id])
    activated_by: Mapped[User | None] = relationship("User", foreign_keys=[activated_by_id])


class MappingChange(Model):
    """One row changed in the web on a Dealer Mapping sheet (5.5, US-30). Changes not yet submitted form the
    draft; submitting builds a new workbook version from the base version and these changes, which a checker
    then approves (US-31)."""

    __tablename__ = "mapping_change"
    __table_args__ = (
        CheckConstraint(f"kind IN ({enum_values(MappingKind)})", name="kind_valid"),
        CheckConstraint("action IN ('add', 'edit', 'delete')", name="action_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    base_version_id: Mapped[int] = mapped_column(ForeignKey("mapping_version.id"))
    sheet: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(8))
    excel_row: Mapped[int | None]  # row in the base workbook; none for an added row
    before: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    reason: Mapped[str | None] = mapped_column(db.Text)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    version_id: Mapped[int | None] = mapped_column(ForeignKey("mapping_version.id"))  # set when submitted

    created_by: Mapped[User | None] = relationship("User", foreign_keys=[created_by_id])
    updated_by: Mapped[User | None] = relationship("User", foreign_keys=[updated_by_id])
    base_version: Mapped[MappingVersion] = relationship("MappingVersion", foreign_keys=[base_version_id])
