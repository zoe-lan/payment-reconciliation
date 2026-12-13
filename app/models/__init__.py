"""Database models. Importing this package registers every table with SQLAlchemy."""

from app.models.audit import AuditLog, AuditLogImmutableError, EditLock
from app.models.base import (
    DecisionSource,
    EngineRunKind,
    EngineRunStatus,
    FileType,
    MappingKind,
    MappingStatus,
    OutstandingKind,
    Role,
    RunStatus,
    Side,
    utcnow,
)
from app.models.decision import FinalDecision, LatePaymentDecision
from app.models.file import InputFile, RunInput
from app.models.mapping import MappingChange, MappingVersion
from app.models.outstanding import OutstandingDiff, OutstandingVersion
from app.models.result import CheckResult, MatchGroup, ResultRow, TradeResult
from app.models.run import EngineRun, Run
from app.models.user import User, UserRole

__all__ = [
    "AuditLog",
    "AuditLogImmutableError",
    "CheckResult",
    "DecisionSource",
    "EditLock",
    "EngineRun",
    "EngineRunKind",
    "EngineRunStatus",
    "FileType",
    "FinalDecision",
    "InputFile",
    "LatePaymentDecision",
    "MappingKind",
    "MappingStatus",
    "MappingChange",
    "MappingVersion",
    "MatchGroup",
    "OutstandingDiff",
    "OutstandingKind",
    "OutstandingVersion",
    "ResultRow",
    "Role",
    "Run",
    "RunInput",
    "RunStatus",
    "Side",
    "TradeResult",
    "User",
    "UserRole",
    "utcnow",
]
