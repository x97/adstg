from __future__ import annotations


class AppError(Exception):
    """Base class for expected application errors."""


class PermissionDenied(AppError):
    pass


class ValidationError(AppError):
    pass


class NotFound(AppError):
    pass
