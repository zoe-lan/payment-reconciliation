"""Exceptions raised by the service layer. Views turn them into messages or HTTP errors."""


class ServiceError(Exception):
    """Base class: a business rule refused the action."""


class PermissionDenied(ServiceError):
    """The user is not allowed to do this (maps to HTTP 403)."""


class ValidationFailed(ServiceError):
    """The input breaks a rule, e.g. a missing reason or a weak password."""


class WorkflowError(ServiceError):
    """The run's current status does not allow this action."""


class ConflictError(ServiceError):
    """Someone else changed or is editing the same record (maps to HTTP 409)."""
