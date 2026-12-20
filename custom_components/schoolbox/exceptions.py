"""Custom exceptions for the Schoolbox integration."""

from homeassistant.exceptions import HomeAssistantError


class SchoolboxException(HomeAssistantError):
    """Base exception for the Schoolbox integration."""


class SchoolboxAuthenticationError(SchoolboxException):
    """Schoolbox rejected the token (invalid, revoked or expired)."""


class SchoolboxTokenExpiredError(SchoolboxAuthenticationError):
    """The token has expired."""


class SchoolboxPermissionError(SchoolboxException):
    """The token is valid but can't see this student's calendar (wrong ID or missing scope)."""


class SchoolboxConnectionError(SchoolboxException):
    """Connection to Schoolbox failed."""


class SchoolboxRateLimitError(SchoolboxException):
    """Rate limit exceeded."""


class SchoolboxUnexpectedResponseError(SchoolboxException):
    """Schoolbox returned an unexpected HTTP status."""

    def __init__(self, message: str, status_code: int) -> None:
        """Initialise with the HTTP status code Schoolbox returned."""
        super().__init__(message)
        self.status_code = status_code


class SchoolboxDataError(SchoolboxException):
    """Invalid or malformed data received from the API."""
