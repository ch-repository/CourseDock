from __future__ import annotations


class CourseDockError(Exception):
    """Base class for expected, user-facing errors."""


class ConfigError(CourseDockError):
    """Invalid or missing local configuration."""


class DomainError(CourseDockError):
    """Bad input URL or metadata that cannot be resolved."""


class QualityError(CourseDockError):
    """No acceptable video quality is available."""


class VerifyError(CourseDockError):
    """A downloaded file failed local verification."""


class DownloadError(CourseDockError):
    def __init__(self, message: str, retryable: bool = False, permission: bool = False):
        super().__init__(message)
        self.message = message
        self.retryable = retryable
        self.permission = permission


class ApiError(CourseDockError):
    def __init__(self, message: str, status: int | None = None, payload: dict | None = None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.payload = payload or {}
