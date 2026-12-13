"""User accounts and roles (US-01, US-23)."""

from __future__ import annotations

from datetime import datetime

from flask import current_app
from flask_login import UserMixin
from sqlalchemy import CheckConstraint, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db
from app.models.base import Role, TimestampMixin, enum_values


class User(UserMixin, TimestampMixin, db.Model):
    # "user" is a reserved word in PostgreSQL, hence user_account
    __tablename__ = "user_account"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    display_name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=True)
    must_change_password: Mapped[bool] = mapped_column(default=True)
    failed_attempts: Mapped[int] = mapped_column(default=0)
    locked_until: Mapped[datetime | None]
    last_login_at: Mapped[datetime | None]
    # Bumped on password reset or deactivation so existing sessions stop working
    session_version: Mapped[int] = mapped_column(default=0)

    roles: Mapped[list[UserRole]] = relationship(back_populates="user", cascade="all, delete-orphan", lazy="selectin")

    def __repr__(self) -> str:
        return f"<User {self.username}>"

    # ---- Flask-Login -------------------------------------------------
    def get_id(self) -> str:
        return f"{self.id}.{self.session_version}"

    # ---- Passwords ---------------------------------------------------
    def set_password(self, password: str) -> None:
        method = current_app.config.get("PASSWORD_HASH_METHOD")
        self.password_hash = (
            generate_password_hash(password, method=method) if method else generate_password_hash(password)
        )

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    # ---- Roles -------------------------------------------------------
    @property
    def role_names(self) -> list[str]:
        order = list(Role)
        return sorted((r.role for r in self.roles), key=lambda name: order.index(Role(name)))

    def has_role(self, *roles: Role | str) -> bool:
        wanted = {str(r) for r in roles}
        return any(r.role in wanted for r in self.roles)

    def set_roles(self, roles: list[Role | str]) -> None:
        wanted = {str(r) for r in roles}
        self.roles = [r for r in self.roles if r.role in wanted]
        existing = {r.role for r in self.roles}
        for name in sorted(wanted - existing):
            self.roles.append(UserRole(role=name))


class UserRole(db.Model):
    __tablename__ = "user_role"
    __table_args__ = (
        UniqueConstraint("user_id", "role"),
        CheckConstraint(f"role IN ({enum_values(Role)})", name="role_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user_account.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16))

    user: Mapped[User] = relationship(back_populates="roles")
