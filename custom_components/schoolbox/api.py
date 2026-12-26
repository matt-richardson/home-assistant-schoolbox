"""Async client for the Schoolbox calendar API.

Almost everything the integration shows comes from one endpoint, ``/calendar/ajax/full``,
authorised with a personal API token (a JWT the user creates while logged in):

- without ``timetableCalendar``: school and group events, and due work;
- with ``timetableCalendar=true``: the student's timetabled lessons.

The exception is hand-ins, which are only on each task's assessment page (HTML, read with
the same token).

The endpoint takes a student's user ID and a range of UNIX timestamps, and is
documented for ranges of up to a month, so longer ranges are fetched in chunks.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import aiohttp

from .const import (
    ASSESSMENT_PATH_PREFIX,
    CALENDAR_PATH,
    MAX_CALENDAR_RANGE,
    MAX_RETRIES,
    RETRY_DELAY_BASE,
    TIMEOUT_SECONDS,
)
from .exceptions import (
    SchoolboxAuthenticationError,
    SchoolboxConnectionError,
    SchoolboxDataError,
    SchoolboxPermissionError,
    SchoolboxRateLimitError,
    SchoolboxTokenExpiredError,
    SchoolboxUnexpectedResponseError,
)

_LOGGER = logging.getLogger(__name__)


def normalise_url(value: str) -> str:
    """Return the site's base URL (``https://host``) from what the user typed.

    Accepts a bare host name or any page URL on the site. Only https is allowed, since
    the token is sent with every request.

    Raises:
        InsecureURLError: the value is an http:// address.
        ValueError: there's no host name in the value.
    """
    text = (value or "").strip()
    if not text:
        raise ValueError("empty url")
    if "://" not in text:
        text = f"https://{text}"
    parts = urlsplit(text)
    if not parts.hostname or "." not in parts.hostname:
        raise ValueError("no host name")
    if parts.scheme.lower() == "http":
        raise InsecureURLError("http is not allowed")
    port = f":{parts.port}" if parts.port else ""
    return f"https://{parts.hostname.lower()}{port}"


class InsecureURLError(ValueError):
    """The address is plain http, which would send the token unencrypted."""


def token_claims(token: str) -> dict[str, Any]:
    """Return a JWT's payload claims without verifying it (Schoolbox does that).

    Used only to read the expiry, so a token that isn't a readable JWT gives ``{}``.
    """
    parts = (token or "").strip().split(".")
    if len(parts) != 3:
        return {}
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except ValueError, binascii.Error, UnicodeDecodeError:
        return {}
    return claims if isinstance(claims, dict) else {}


def token_expiry(token: str) -> datetime | None:
    """Return when the token expires (its ``exp`` claim, UTC), or None if it doesn't say."""
    exp = token_claims(token).get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(exp, tz=timezone.utc)
    except OverflowError, OSError, ValueError:
        return None


def looks_like_jwt(token: str) -> bool:
    """Whether the value has a JWT's three dot-separated parts (a quick check before calling Schoolbox)."""
    parts = (token or "").strip().split(".")
    return len(parts) == 3 and all(parts)


def _message(body: Any) -> str:
    """Return the message from a Schoolbox problem response, or an empty string."""
    if isinstance(body, dict):
        return str(body.get("message") or body.get("title") or "")
    return ""


class SchoolboxAPIClient:
    """Calls the Schoolbox calendar API with a personal API token."""

    def __init__(self, session: aiohttp.ClientSession, url: str, token: str) -> None:
        """Create a client for one Schoolbox site and token."""
        self._session = session
        self._url = url.rstrip("/")
        self._token = token.strip()

    @property
    def url(self) -> str:
        """The site's base URL."""
        return self._url

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}

    async def get_events(self, user_id: str, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """Return a student's school events and due work between start and end."""
        return await self._get_range(user_id, start, end, timetable=False)

    async def get_timetable(self, user_id: str, start: datetime, end: datetime) -> list[dict[str, Any]]:
        """Return a student's timetabled lessons between start and end."""
        return await self._get_range(user_id, start, end, timetable=True)

    async def get_assessment_page(self, path: str) -> str:
        """Return the HTML of a task's assessment page (a calendar event's ``moreDetailsLink``).

        Only paths under the site's assessment pages are fetched, so the token is never sent
        anywhere else, whatever the calendar data says.

        Raises:
            ValueError: the path isn't an assessment page on this site.
            SchoolboxAuthenticationError, SchoolboxPermissionError, SchoolboxRateLimitError,
            SchoolboxUnexpectedResponseError, SchoolboxConnectionError: as for the calendar.
        """
        page = assessment_path(path)
        if page is None:
            raise ValueError(f"not an assessment page: {path!r}")
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "text/html"}
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS):
                async with self._session.get(f"{self._url}{page}", headers=headers, allow_redirects=False) as response:
                    status = response.status
                    if 300 <= status < 400:
                        raise SchoolboxAuthenticationError("Schoolbox redirected to its login page")
                    if status == 401:
                        raise SchoolboxAuthenticationError("Schoolbox rejected the token")
                    if status in (400, 403):
                        raise SchoolboxPermissionError("No permission to view this assessment")
                    if status == 429:
                        raise SchoolboxRateLimitError("Rate limit exceeded")
                    if status != 200:
                        raise SchoolboxUnexpectedResponseError(f"Schoolbox returned HTTP {status}", status)
                    return await response.text()
        except asyncio.TimeoutError as err:
            raise SchoolboxConnectionError("Timeout fetching an assessment page") from err
        except aiohttp.ClientError as err:
            raise SchoolboxConnectionError(f"Error fetching an assessment page: {err}") from err

    async def _get_range(
        self, user_id: str, start: datetime, end: datetime, *, timetable: bool
    ) -> list[dict[str, Any]]:
        """Fetch a range in chunks of at most a month, dropping events repeated across chunks."""
        events: list[dict[str, Any]] = []
        seen: set[tuple[Any, ...]] = set()
        chunk_start = start
        while chunk_start < end:
            chunk_end = min(chunk_start + MAX_CALENDAR_RANGE, end)
            for event in await self._get_calendar(user_id, chunk_start, chunk_end, timetable=timetable):
                key = _event_key(event)
                if key not in seen:
                    seen.add(key)
                    events.append(event)
            chunk_start = chunk_end
        return events

    async def _get_calendar(
        self, user_id: str, start: datetime, end: datetime, *, timetable: bool
    ) -> list[dict[str, Any]]:
        """Call the calendar endpoint once, retrying connection problems with backoff."""
        params = {"userId": str(user_id), "start": str(int(start.timestamp())), "end": str(int(end.timestamp()))}
        if timetable:
            params["timetableCalendar"] = "true"
        url = f"{self._url}{CALENDAR_PATH}"

        for attempt in range(MAX_RETRIES):
            try:
                async with asyncio.timeout(TIMEOUT_SECONDS):
                    async with self._session.get(
                        url, params=params, headers=self._headers(), allow_redirects=False
                    ) as response:
                        return await self._read_calendar(response)
            except asyncio.TimeoutError as err:
                if attempt == MAX_RETRIES - 1:
                    raise SchoolboxConnectionError("Timeout fetching the Schoolbox calendar") from err
            except aiohttp.ClientError as err:
                if attempt == MAX_RETRIES - 1:
                    raise SchoolboxConnectionError(f"Error fetching the Schoolbox calendar: {err}") from err
            except _ServerError as err:
                if attempt == MAX_RETRIES - 1:
                    raise SchoolboxConnectionError(f"Schoolbox returned HTTP {err.status}") from err
            await asyncio.sleep(RETRY_DELAY_BASE**attempt)
        raise SchoolboxConnectionError("Failed to fetch the Schoolbox calendar")  # pragma: no cover

    @staticmethod
    async def _read_calendar(response: aiohttp.ClientResponse) -> list[dict[str, Any]]:
        """Check the response status and return its events."""
        status = response.status
        if status >= 500:
            raise _ServerError(status)
        if 300 <= status < 400:
            # Schoolbox sends requests it can't authorise to the login page
            raise SchoolboxAuthenticationError("Schoolbox redirected to its login page")
        try:
            body = await response.json(content_type=None)
        except (aiohttp.ContentTypeError, json.JSONDecodeError, ValueError) as err:
            if status == 200:
                raise SchoolboxDataError("Schoolbox didn't return JSON") from err
            body = None
        message = _message(body)
        if status == 401:
            if "expired" in message.lower():
                raise SchoolboxTokenExpiredError(message or "Token expired")
            raise SchoolboxAuthenticationError(message or "Schoolbox rejected the token")
        if status in (400, 403):
            raise SchoolboxPermissionError(message or "No permission to view this calendar")
        if status == 429:
            raise SchoolboxRateLimitError("Rate limit exceeded")
        if status != 200:
            raise SchoolboxUnexpectedResponseError(f"Schoolbox returned HTTP {status}", status)
        if not isinstance(body, list):
            raise SchoolboxDataError("Schoolbox returned calendar data that isn't a list")
        return [event for event in body if isinstance(event, dict)]


def assessment_path(link: Any) -> str | None:
    """The path of an assessment page link without its query, or None if it isn't one on this site."""
    if not isinstance(link, str):
        return None
    parts = urlsplit(link.strip())
    if parts.scheme or parts.netloc or not parts.path.startswith(ASSESSMENT_PATH_PREFIX) or ".." in parts.path:
        return None
    return parts.path


class _ServerError(Exception):
    """A 5xx response, retried like a connection problem."""

    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status


def _event_key(event: dict[str, Any]) -> tuple[Any, ...]:
    """Identify an event across overlapping chunks: its ID, type and start."""
    data = event.get("data")
    meta = data.get("meta") if isinstance(data, dict) else None
    if not isinstance(meta, dict):
        meta = {}
    return (meta.get("eventId"), event.get("className"), event.get("start"), event.get("title"))
