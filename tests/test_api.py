"""Tests for the Schoolbox API client."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import aiohttp
import pytest
from conftest import make_jwt, sb_due_work, sb_event

from custom_components.schoolbox.api import (
    InsecureURLError,
    SchoolboxAPIClient,
    assessment_path,
    looks_like_jwt,
    normalise_url,
    token_claims,
    token_expiry,
)
from custom_components.schoolbox.exceptions import (
    SchoolboxAuthenticationError,
    SchoolboxConnectionError,
    SchoolboxDataError,
    SchoolboxPermissionError,
    SchoolboxRateLimitError,
    SchoolboxTokenExpiredError,
    SchoolboxUnexpectedResponseError,
)

START = datetime(2027, 2, 1, tzinfo=timezone(timedelta(hours=11)))


class FakeResponse:
    """Enough of aiohttp's response for the client."""

    def __init__(self, status=200, body=None, raw=None, text=""):
        self.status = status
        self._body = body
        self._raw = raw
        self._text = text

    async def text(self):
        return self._text

    async def json(self, content_type=None):  # pylint: disable=unused-argument
        if self._raw is not None:
            return json.loads(self._raw)
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None


class FakeSession:
    """Returns queued responses (or raises queued exceptions) and records each request."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None, headers=None, allow_redirects=True):
        self.calls.append({"url": url, "params": params, "headers": headers, "allow_redirects": allow_redirects})
        response = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(response, BaseException):
            raise response
        return response


@pytest.fixture(autouse=True)
def no_sleep():
    """Retries don't really wait."""
    with patch("custom_components.schoolbox.api.asyncio.sleep", new=AsyncMock()) as sleep:
        yield sleep


def _client(session):
    return SchoolboxAPIClient(session, "https://school.example.edu.au/", "  header.payload.signature  ")


# --- Helpers -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("school.example.edu.au", "https://school.example.edu.au"),
        ("  https://School.Example.edu.au/calendar?x=1 ", "https://school.example.edu.au"),
        ("https://school.example.edu.au:8443/", "https://school.example.edu.au:8443"),
        ("ftp://school.example.edu.au", "https://school.example.edu.au"),
    ],
)
def test_normalise_url(value, expected):
    assert normalise_url(value) == expected


@pytest.mark.parametrize("value", ["", "   ", "localhost", "https://"])
def test_normalise_url_rejects(value):
    with pytest.raises(ValueError):
        normalise_url(value)


@pytest.mark.parametrize("value", ["http://school.example.edu.au", " HTTP://school.example.edu.au/calendar "])
def test_normalise_url_rejects_http(value):
    """The token goes with every request, so plain http is refused."""
    with pytest.raises(InsecureURLError):
        normalise_url(value)


def test_token_claims_and_expiry():
    """The expiry comes from the JWT's exp claim; anything unreadable gives nothing."""
    token = make_jwt({"exp": 1798761600, "sub": "4021"})
    assert token_claims(token)["sub"] == "4021"
    assert token_expiry(token) == datetime(2027, 1, 1, tzinfo=timezone.utc)

    assert token_expiry(make_jwt({"sub": "4021"})) is None
    assert token_expiry(make_jwt({"exp": "soon"})) is None
    assert token_expiry(make_jwt({"exp": True})) is None
    assert token_expiry(make_jwt({"exp": 10**20})) is None
    assert token_claims("not-a-jwt") == {}
    assert token_claims("a.!!!.c") == {}
    assert token_claims("a.WzFd.c") == {}  # a JSON list, not claims
    assert token_claims(None) == {}


def test_looks_like_jwt():
    assert looks_like_jwt(" a.b.c ")
    assert not looks_like_jwt("a.b")
    assert not looks_like_jwt("a..c")
    assert not looks_like_jwt("")


# --- Requests ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_events_request():
    """Events are fetched with the token, JSON accepted, redirects off and UNIX timestamps."""
    session = FakeSession(FakeResponse(body=[sb_event(1), "junk", sb_due_work(2)]))
    client = _client(session)

    events = await client.get_events("4021", START, START + timedelta(days=7))

    assert [e["data"]["meta"]["eventId"] for e in events] == [1, 2]
    [call] = session.calls
    assert call["url"] == "https://school.example.edu.au/calendar/ajax/full"
    assert call["params"] == {
        "userId": "4021",
        "start": str(int(START.timestamp())),
        "end": str(int((START + timedelta(days=7)).timestamp())),
    }
    assert call["headers"] == {"Authorization": "Bearer header.payload.signature", "Accept": "application/json"}
    assert call["allow_redirects"] is False
    assert client.url == "https://school.example.edu.au"


@pytest.mark.asyncio
async def test_get_timetable_sets_flag():
    session = FakeSession(FakeResponse(body=[]))
    await _client(session).get_timetable("4021", START, START + timedelta(days=1))
    assert session.calls[0]["params"]["timetableCalendar"] == "true"


@pytest.mark.asyncio
async def test_long_range_fetched_in_month_chunks_without_repeats():
    """A 90-day range takes three requests; an event returned by two of them is kept once."""
    spanning = sb_event(5, title="Term", start="2027-02-20", end="2027-03-10")
    session = FakeSession(
        FakeResponse(body=[sb_event(1), spanning]),
        FakeResponse(body=[spanning, sb_event(2, title="Excursion")]),
        FakeResponse(body=[]),
    )

    events = await _client(session).get_events("4021", START, START + timedelta(days=90))

    assert [e["title"] for e in events] == ["Year 7 Camp", "Term", "Excursion"]
    assert len(session.calls) == 3
    bounds = [(int(c["params"]["start"]), int(c["params"]["end"])) for c in session.calls]
    assert bounds[0][1] == bounds[1][0] and bounds[1][1] == bounds[2][0]
    assert bounds[2][1] == int((START + timedelta(days=90)).timestamp())


@pytest.mark.asyncio
async def test_events_without_meta_are_kept():
    """Events missing data or meta still come back (and are told apart by title and start)."""
    session = FakeSession(FakeResponse(body=[{"title": "A", "start": "x"}, {"title": "B", "data": {"meta": None}}]))
    events = await _client(session).get_events("4021", START, START + timedelta(days=1))
    assert [e["title"] for e in events] == ["A", "B"]


# --- Errors --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (FakeResponse(401, {"message": "Could not parse JWT"}), SchoolboxAuthenticationError),
        (FakeResponse(401, {"title": "Token has expired"}), SchoolboxTokenExpiredError),
        (FakeResponse(401, raw="<html>"), SchoolboxAuthenticationError),
        (FakeResponse(302), SchoolboxAuthenticationError),
        (FakeResponse(400, {"message": "You do not have permission to view this page."}), SchoolboxPermissionError),
        (FakeResponse(403, None), SchoolboxPermissionError),
        (FakeResponse(429, None), SchoolboxRateLimitError),
        (FakeResponse(404, {"message": "Not found"}), SchoolboxUnexpectedResponseError),
        (FakeResponse(200, raw="<html>login</html>"), SchoolboxDataError),
        (FakeResponse(200, {"message": "not a list"}), SchoolboxDataError),
    ],
)
@pytest.mark.asyncio
async def test_status_errors(response, error):
    session = FakeSession(response)
    with pytest.raises(error):
        await _client(session).get_events("4021", START, START + timedelta(days=1))
    assert len(session.calls) == 1  # not retried


@pytest.mark.asyncio
async def test_unexpected_status_carries_code():
    with pytest.raises(SchoolboxUnexpectedResponseError) as err:
        await _client(FakeSession(FakeResponse(404, None))).get_events("4021", START, START + timedelta(days=1))
    assert err.value.status_code == 404


@pytest.mark.asyncio
async def test_permission_message_passed_on():
    session = FakeSession(FakeResponse(400, {"message": "You do not have permission to view this page."}))
    with pytest.raises(SchoolboxPermissionError, match="permission"):
        await _client(session).get_events("4021", START, START + timedelta(days=1))


@pytest.mark.parametrize(
    "failure",
    [asyncio.TimeoutError(), aiohttp.ClientConnectionError("refused"), FakeResponse(503, None)],
)
@pytest.mark.asyncio
async def test_connection_problems_retried_then_raised(failure, no_sleep):
    """Timeouts, connection errors and 5xx responses are retried with backoff, then raised."""
    session = FakeSession(failure)
    with pytest.raises(SchoolboxConnectionError):
        await _client(session).get_events("4021", START, START + timedelta(days=1))
    assert len(session.calls) == 3
    assert [call.args[0] for call in no_sleep.await_args_list] == [1, 2]


@pytest.mark.asyncio
async def test_retry_recovers():
    session = FakeSession(aiohttp.ClientConnectionError("blip"), FakeResponse(body=[sb_event(1)]))
    events = await _client(session).get_events("4021", START, START + timedelta(days=1))
    assert len(events) == 1
    assert len(session.calls) == 2


# --- Assessment pages ------------------------------------------------------------

PAGE = "/learning/assessments/1500/4021"


@pytest.mark.asyncio
async def test_assessment_page():
    """The page is fetched from the site with the token, asking for HTML and not following redirects."""
    session = FakeSession(FakeResponse(text="<html>page</html>"))
    assert await _client(session).get_assessment_page(f"{PAGE}?returnUrl=L2xlYXJuaW5n") == "<html>page</html>"
    call = session.calls[0]
    assert call["url"] == f"https://school.example.edu.au{PAGE}"
    assert call["headers"] == {"Authorization": "Bearer header.payload.signature", "Accept": "text/html"}
    assert call["allow_redirects"] is False


@pytest.mark.parametrize(
    "link",
    [
        "https://elsewhere.example.com/learning/assessments/1/2",
        "//elsewhere.example.com/learning/assessments/1/2",
        "/learning/assessments/../../user/token",
        "/calendar/ajax/full",
        "",
        None,
    ],
)
@pytest.mark.asyncio
async def test_assessment_page_only_on_this_site(link):
    """Anything but an assessment page path on this site is refused before a request is made."""
    session = FakeSession(FakeResponse(text="x"))
    with pytest.raises(ValueError):
        await _client(session).get_assessment_page(link)
    assert not session.calls


def test_assessment_path():
    """The query is dropped; other links aren't assessment pages."""
    assert assessment_path(f" {PAGE}?returnUrl=abc ") == PAGE
    assert assessment_path("/learning/due/4021") is None
    assert assessment_path(42) is None


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (302, SchoolboxAuthenticationError),
        (401, SchoolboxAuthenticationError),
        (400, SchoolboxPermissionError),
        (403, SchoolboxPermissionError),
        (429, SchoolboxRateLimitError),
        (404, SchoolboxUnexpectedResponseError),
        (500, SchoolboxUnexpectedResponseError),
    ],
)
@pytest.mark.asyncio
async def test_assessment_page_errors(status, error):
    """Error statuses raise the client's usual errors."""
    with pytest.raises(error):
        await _client(FakeSession(FakeResponse(status=status))).get_assessment_page(PAGE)


@pytest.mark.parametrize("raised", [asyncio.TimeoutError(), aiohttp.ClientError("boom")])
@pytest.mark.asyncio
async def test_assessment_page_connection_errors(raised):
    """Timeouts and connection problems are connection errors (not retried: the next update tries again)."""
    session = FakeSession(raised)
    with pytest.raises(SchoolboxConnectionError):
        await _client(session).get_assessment_page(PAGE)
    assert len(session.calls) == 1
