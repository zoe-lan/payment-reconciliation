"""Database rules that protect data quality: exact money, constraints, append-only audit."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError, StatementError

from app.extensions import db
from app.models import AuditLog, AuditLogImmutableError, Run
from app.services import audit


def test_money_is_exact(app):
    run = Run(sd=date(2026, 11, 25), sgd_difference=Decimal("0.10") + Decimal("0.20"))
    db.session.add(run)
    db.session.commit()
    db.session.expire_all()
    assert db.session.get(Run, run.id).sgd_difference == Decimal("0.30")


def test_one_run_per_settlement_date(app):
    db.session.add_all([Run(sd=date(2026, 11, 25)), Run(sd=date(2026, 11, 25))])
    with pytest.raises(IntegrityError):
        db.session.commit()


def test_invalid_status_is_rejected_by_the_database(app):
    db.session.add(Run(sd=date(2026, 11, 26), status="approved"))
    with pytest.raises((IntegrityError, StatementError)):
        db.session.commit()


def test_audit_entries_cannot_be_changed_or_deleted(app):
    entry = audit.record("test", "run", 1)
    db.session.commit()
    entry.reason = "edited"
    with pytest.raises(AuditLogImmutableError):
        db.session.commit()
    db.session.rollback()
    db.session.delete(db.session.get(AuditLog, entry.id))
    with pytest.raises(AuditLogImmutableError):
        db.session.commit()
