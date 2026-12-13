"""Starting a run for a settlement date (US-08)."""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import func, select

import app.engine_adapter  # noqa: F401  (makes the engine importable)
from app.extensions import db
from app.models import MappingKind, Run, RunStatus, User
from app.services import audit, mapping, prerun
from app.services.errors import ValidationFailed
from recon.workdays import is_business_day  # noqa: E402


def public_holidays() -> set[date]:
    holidays = prerun.holidays_of(mapping.active_version(MappingKind.FUND_HOLIDAY))
    return set(holidays.public) if holidays else set()


def suggested_sd(today: date) -> date:
    """The working day after the latest run, or today (or the next working day) when there is none."""
    latest = db.session.scalar(select(func.max(Run.sd)))
    holidays = public_holidays()
    day = latest + timedelta(days=1) if latest else today
    while not is_business_day(day, holidays):
        day += timedelta(days=1)
    return day


def create(sd: date, user: User) -> tuple[Run, bool]:
    """The run for the SD, created when it does not exist yet. Returns (run, created). The caller commits."""
    existing = db.session.scalars(select(Run).where(Run.sd == sd)).first()
    if existing is not None:
        return existing, False
    if sd.weekday() >= 5:
        raise ValidationFailed(f"{sd:%d %b %Y} is a {sd:%A}; the SD must be a working day.")
    if sd in public_holidays():
        raise ValidationFailed(f"{sd:%d %b %Y} is a public holiday; the SD must be a working day.")
    run = Run(sd=sd, status=RunStatus.DRAFT.value, created_by_id=user.id)
    db.session.add(run)
    db.session.flush()
    audit.record("run_created", "run", run.id, run=run, after={"sd": sd.isoformat()}, user=user)
    return run, True
