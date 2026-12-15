"""Uploaded files (content-addressed by SHA-256) and the files each run uses."""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, BigInteger, CheckConstraint, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import Model
from app.models.base import FileType, enum_values, utcnow

if TYPE_CHECKING:
    from app.models.run import Run
    from app.models.user import User


class InputFile(Model):
    __tablename__ = "input_file"
    __table_args__ = (CheckConstraint(f"file_type IN ({enum_values(FileType)})", name="file_type_valid"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    file_type: Mapped[str] = mapped_column(String(32), index=True)
    business_date: Mapped[date | None] = mapped_column(index=True)
    original_name: Mapped[str] = mapped_column(String(255))
    stored_path: Mapped[str] = mapped_column(String(500))
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    parse_info: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    uploaded_by_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    uploaded_at: Mapped[datetime] = mapped_column(default=utcnow)

    uploaded_by: Mapped[User | None] = relationship("User")


class RunInput(Model):
    __tablename__ = "run_input"
    __table_args__ = (UniqueConstraint("run_id", "slot", "input_file_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id", ondelete="CASCADE"), index=True)
    input_file_id: Mapped[int] = mapped_column(ForeignKey("input_file.id"))
    slot: Mapped[str] = mapped_column(String(32))
    added_by_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    added_at: Mapped[datetime] = mapped_column(default=utcnow)

    run: Mapped[Run] = relationship("Run", back_populates="inputs")
    input_file: Mapped[InputFile] = relationship("InputFile")
