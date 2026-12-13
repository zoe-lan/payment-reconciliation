"""One maker edits an SD at a time (US-22).

A maker who opens or changes an SD that is open for changes holds its edit lock; the lock lapses after a
quiet period, so a forgotten browser tab does not block the team. Another maker sees who is editing, and
changes they send are refused until the lock lapses.
"""

from __future__ import annotations

from datetime import timedelta

from app.extensions import db
from app.models import EditLock, Role, Run, RunStatus, User, utcnow
from app.services.errors import ConflictError

LOCK_MINUTES = 60
EDITABLE = {s.value for s in (RunStatus.DRAFT, RunStatus.PROCESSED, RunStatus.CLOSED, RunStatus.RETURNED)}


def holder(run: Run) -> EditLock | None:
    """The lock of another session that has not lapsed, or the user's own."""
    lock = db.session.get(EditLock, run.id)
    return lock if lock is not None and lock.expires_at > utcnow() else None


def held_by_other(run: Run, user: User) -> EditLock | None:
    lock = holder(run)
    return lock if lock is not None and lock.user_id != user.id else None


def touch(run: Run, user: User) -> EditLock:
    """Take or refresh the lock for the user; refused while another maker holds it. The caller commits."""
    other = held_by_other(run, user)
    if other is not None:
        name = other.user.display_name if other.user else "Another maker"
        raise ConflictError(f"{name} is editing this SD; try again later.")
    now = utcnow()
    lock = db.session.get(EditLock, run.id)
    if lock is None:
        lock = EditLock(run_id=run.id, user_id=user.id, acquired_at=now, heartbeat_at=now, expires_at=now)
        db.session.add(lock)
    elif lock.user_id != user.id or lock.expires_at <= now:
        lock.user_id = user.id
        lock.acquired_at = now
    lock.heartbeat_at = now
    lock.expires_at = now + timedelta(minutes=LOCK_MINUTES)
    return lock


def touch_on_view(run: Run, user: User) -> EditLock | None:
    """A maker opening an SD open for changes takes the lock when it is free. Returns another maker's lock
    to show, or None."""
    if not user.has_role(Role.MAKER) or run.status not in EDITABLE:
        return held_by_other(run, user)
    other = held_by_other(run, user)
    if other is not None:
        return other
    touch(run, user)
    db.session.commit()
    return None


def release(run: Run) -> None:
    lock = db.session.get(EditLock, run.id)
    if lock is not None:
        db.session.delete(lock)
