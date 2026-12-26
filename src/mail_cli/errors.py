"""Custom exception hierarchy for mail-cli."""

from __future__ import annotations


class MailCLIError(Exception):
    """Base error for mail-cli operations."""

    code: str = "MAIL_CLI_ERROR"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code


class ConfigError(MailCLIError):
    """Configuration or credential storage error."""

    code = "CONFIG_ERROR"


class AuthError(MailCLIError):
    """Authentication or token refresh error."""

    code = "AUTH_ERROR"


class ProviderError(MailCLIError):
    """Remote mail provider communication or protocol error."""

    code = "PROVIDER_ERROR"


class NotFoundError(MailCLIError):
    """Requested account, folder, or message does not exist."""

    code = "NOT_FOUND"
