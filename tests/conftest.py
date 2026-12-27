"""Test configuration for Schoolbox integration."""

import inspect
import os
import sys
import zoneinfo
from contextlib import ExitStack
from datetime import date, datetime, timedelta
from types import MappingProxyType
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from homeassistant.config_entries import ConfigEntry
from homeassistant.util import dt as dt_util

from custom_components.schoolbox.const import (
    CONF_SCHOOL_NAME,
    CONF_STUDENTS,
    CONF_TASK_LOOKAHEAD_DAYS,
    CONF_TOKEN,
    CONF_URL,
    DEFAULT_TASK_LOOKAHEAD_DAYS,
    DOMAIN,
)
from custom_components.schoolbox.models import Lesson, SchoolboxData, SchoolEvent, StudentData, Task

# A JWT-shaped token (header.payload.signature) with no expiry claim
TEST_TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJl"
TEST_URL = "https://school.example.edu.au"


def make_jwt(claims: dict) -> str:
    """Build an unsigned JWT-shaped token carrying ``claims``."""
    import base64
    import json

    def part(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{part({'alg': 'HS256'})}.{part(claims)}.c2lnbmF0dXJl"


def schoolbox_due(days_from_today: int) -> str:
    """Return a due work start as Schoolbox sends it: 3:15pm local on the due day, with offset."""
    from custom_components.schoolbox.dates import get_offset_time

    day = get_offset_time().date() + timedelta(days=days_from_today)
    when = datetime.combine(
        day, datetime.min.time().replace(hour=15, minute=15), tzinfo=dt_util.get_default_time_zone()
    )
    return when.isoformat()


def sb_lesson(
    start: datetime,
    minutes=60,
    *,
    subject="Year 9 Mathematics",
    code="-MA01-D",
    period="Period 1",
    day="Day 6",
    room="B07",
) -> dict:
    """A timetable event as Schoolbox's calendar endpoint returns it (timetableCalendar=true)."""
    title = ", ".join(part for part in (day, period, f"{subject} ({code})" if code else subject, room) if part)
    return {
        "title": title,
        "start": start.isoformat(),
        "end": (start + timedelta(minutes=minutes)).isoformat(),
        "allDay": False,
        "className": "type1 group2776",
        "data": {
            "meta": {"eventId": 7001, "location": room or "", "eventType": "type1", "type": ""},
            "links": {"category": {"id": 300, "name": f"{subject} ({code})"}},
            "timetable": {"code": code, "staff": []},
        },
    }


def sb_due_work(
    event_id=503,
    *,
    due: str | None = None,
    title="Analytical Essay",
    folder="Year 10A English (-EN01-A)",
    work_type="Summative Assessment Task",
    completed=False,
    author="",
    details: str | None = None,
) -> dict:
    """A due work event as Schoolbox's calendar endpoint returns it; ``details`` is its assessment page link."""
    event = {
        "title": f"{folder}\n{title}",
        "start": due if due is not None else schoolbox_due(2),
        "end": "",
        "allDay": False,
        "className": "source2 type5 personal",
        "data": {
            "meta": {
                "eventId": event_id,
                "title": title,
                "detail": "",
                "location": "",
                "type": "Due Work",
                "author": author,
                "completed": completed,
                "folderName": folder,
                "workType": work_type,
                "assessmentType": "dueWork",
            }
        },
    }
    if details is not None:
        event["data"]["custom"] = {"modifyLink": False, "moreDetailsLink": details}
    return event


def sb_event(
    event_id=501,
    *,
    title="Year 7 Camp",
    start: str = "2027-02-01",
    end: str = "2027-02-02",
    all_day=True,
    category="Camps",
    location="",
    detail="",
    attendee: tuple | None = None,
) -> dict:
    """A school or group event as Schoolbox's calendar endpoint returns it."""
    data: dict = {
        "meta": {"eventId": event_id, "type": category, "location": location, "detail": detail, "completed": False}
    }
    if attendee is not None:
        data["attendance"] = {"hasAttendance": False, "userId": attendee[0], "userName": attendee[1]}
    return {"title": title, "start": start, "end": end, "allDay": all_day, "className": "source1 type7", "data": data}


def create_config_entry_with_version_compat(**kwargs):
    """Create a ConfigEntry with version-compatible parameters.

    Home Assistant versions have different required/optional parameters:
    - 2025.x: requires 'subentries_data', has 'discovery_keys'
    - Older: doesn't have 'subentries_data' or 'discovery_keys'
    """
    # Check if ConfigEntry.__init__ accepts parameters
    sig = inspect.signature(ConfigEntry.__init__)
    params = sig.parameters

    # Handle subentries_data (required in 2025.x, doesn't exist in older)
    if "subentries_data" in params:
        # HA 2025.x and newer - subentries_data is required
        if "subentries_data" not in kwargs:
            kwargs["subentries_data"] = {}
    else:
        # Older HA versions - subentries_data doesn't exist
        kwargs.pop("subentries_data", None)

    # Handle discovery_keys (exists in newer versions, not in older)
    if "discovery_keys" not in params:
        # Older HA versions don't have discovery_keys parameter
        kwargs.pop("discovery_keys", None)

    return ConfigEntry(**kwargs)


# Configure pytest for Home Assistant testing
@pytest_asyncio.fixture
async def hass():
    """Return a Home Assistant instance for testing."""
    import tempfile

    from homeassistant.config_entries import ConfigEntries
    from homeassistant.core import HomeAssistant

    with tempfile.TemporaryDirectory() as temp_dir:
        hass = HomeAssistant(temp_dir)
        # Use proper initialization instead of direct assignment
        hass.config_entries = ConfigEntries(hass, {})

        # Set up required components for config flow testing
        hass.data["components"] = set()
        hass.data["setup_started"] = set()
        hass.data["preload_platforms"] = set()
        hass.data["registries_loaded"] = set()
        hass.data["missing_platforms"] = {}
        hass.data["integrations"] = {}

        # Add network component data to prevent KeyError
        # Mock the network component structure that Home Assistant expects
        from unittest.mock import MagicMock

        network_adapter = MagicMock()
        network_adapter.adapters = []
        hass.data["network"] = network_adapter

        # Add issue registry to prevent KeyError in reauth flows
        # This is required in older HA versions where it's not automatically initialized
        hass.data["issue_registry"] = MagicMock()

        # Mock the integration registry and loader
        mock_integration = AsyncMock()
        mock_integration.domain = "schoolbox"
        mock_integration.name = "Schoolbox"
        mock_integration.dependencies = set()
        mock_integration.requirements = []
        mock_integration.config_flow = True
        mock_integration.single_config_entry = False
        mock_integration.file_path = temp_dir + "/custom_components/schoolbox"

        # Setup required Home Assistant components and register config flow
        # Check if report_usage exists before patching (it doesn't in older HA versions)
        import homeassistant.helpers.frame as frame_module

        frame_patches = []
        if hasattr(frame_module, "report_usage"):
            frame_patches.append(patch("homeassistant.helpers.frame.report_usage"))

        with patch("homeassistant.loader.async_get_integration", return_value=mock_integration):
            with patch("homeassistant.helpers.integration_platform.async_process_integration_platforms"):
                # Apply frame patches only if they exist
                with ExitStack() as stack:
                    for frame_patch in frame_patches:
                        stack.enter_context(frame_patch)

                    # Import and register the config flow handler manually
                    from homeassistant.config_entries import HANDLERS

                    from custom_components.schoolbox.config_flow import SchoolboxConfigFlow

                    HANDLERS["schoolbox"] = SchoolboxConfigFlow

                    await hass.async_start()
                    try:
                        yield hass
                    finally:
                        await hass.async_stop()


@pytest.fixture
def mock_config_entry() -> ConfigEntry:
    """Return a config entry with two students."""
    return create_config_entry_with_version_compat(
        version=1,
        minor_version=1,
        domain=DOMAIN,
        title="Test School",
        data={
            CONF_URL: TEST_URL,
            CONF_TOKEN: TEST_TOKEN,
            CONF_SCHOOL_NAME: "Test School",
            CONF_STUDENTS: [{"id": "test-student-123", "name": "Alex"}, {"id": "test-student-456", "name": ""}],
            CONF_TASK_LOOKAHEAD_DAYS: DEFAULT_TASK_LOOKAHEAD_DAYS,
        },
        options={},
        entry_id="test-entry-id",
        unique_id="school.example.edu.au/test-student-123,test-student-456",
        source="user",
        discovery_keys=MappingProxyType({}),
    )


def mock_http_response(text="", json_data=None, status=200, raise_for_status_exception=None):
    """Create a mock HTTP response."""
    response = AsyncMock()
    response.text = AsyncMock(return_value=text)
    if json_data:
        response.json = AsyncMock(return_value=json_data)
    response.status = status

    if raise_for_status_exception:
        response.raise_for_status = MagicMock(side_effect=raise_for_status_exception)
    else:
        response.raise_for_status = MagicMock()
    return response


@pytest.fixture
def mock_aiohttp_session():
    """Return a mock aiohttp session."""
    session = MagicMock()

    # Store for configuring responses per test
    session._mock_responses = {}

    # Create async context manager mocks that return configured responses
    def create_context_manager_for_get(*_args, **_kwargs):  # pylint: disable=unused-argument
        context_manager = AsyncMock()
        # Use the stored response or create a default one
        response = session._mock_responses.get("get", mock_http_response())
        context_manager.__aenter__.return_value = response
        context_manager.__aexit__.return_value = None
        return context_manager

    def create_context_manager_for_post(*_args, **_kwargs):  # pylint: disable=unused-argument
        context_manager = AsyncMock()
        # Use the stored response or create a default one
        response = session._mock_responses.get("post", mock_http_response())
        context_manager.__aenter__.return_value = response
        context_manager.__aexit__.return_value = None
        return context_manager

    session.get = MagicMock(side_effect=create_context_manager_for_get)
    session.post = MagicMock(side_effect=create_context_manager_for_post)

    return session


@pytest.fixture
def mock_api():
    """Return a mock Schoolbox API client for coordinator tests: one lesson today and one task due in 2 days."""
    from custom_components.schoolbox.dates import get_offset_time

    api = AsyncMock()
    now = get_offset_time()
    api.get_timetable.return_value = [sb_lesson(now.replace(hour=9, minute=0, second=0, microsecond=0))]
    api.get_events.return_value = [
        sb_due_work(1, title="Math Homework", folder="Year 9 Mathematics (-MA01-D)", due=schoolbox_due(2))
    ]
    return api


def _use_time_zone(name: str):
    """Set Home Assistant's default time zone, restoring the previous one afterwards."""
    previous = dt_util.DEFAULT_TIME_ZONE
    dt_util.set_default_time_zone(zoneinfo.ZoneInfo(name))
    try:
        yield
    finally:
        dt_util.set_default_time_zone(previous)


@pytest.fixture
def melbourne():
    """Run the test with Home Assistant set to Australia/Melbourne."""
    yield from _use_time_zone("Australia/Melbourne")


@pytest.fixture
def new_york():
    """Run the test with Home Assistant set to America/New_York."""
    yield from _use_time_zone("America/New_York")


# Python 3.14 on macOS segfaults while tearing down the interpreter after the full
# suite has finished (all tests passed, reports written), which pops a
# "Python quit unexpectedly" dialog and turns the exit code into 139. Skip that
# teardown there by exiting straight after pytest is done. CI (Linux) is unaffected.
_SKIP_INTERPRETER_TEARDOWN = sys.platform == "darwin" and sys.version_info >= (3, 14)
_exit_status = 0


def pytest_sessionfinish(session, exitstatus):  # pylint: disable=unused-argument
    """Remember pytest's exit status for the early exit below."""
    global _exit_status  # pylint: disable=global-statement
    _exit_status = int(exitstatus)


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    """Exit without interpreter teardown on macOS + Python 3.14 (see above)."""
    if not _SKIP_INTERPRETER_TEARDOWN or hasattr(config, "workerinput"):
        return
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(_exit_status)  # pylint: disable=protected-access


_UNSET: Any = object()


def make_task(
    task_id="t1",
    *,
    due=None,
    schoolbox_due=_UNSET,
    title="Task",
    subject="Maths",
    setter="Ms Rivera",
    description="",
    set_at=None,
    completion_status="Todo",
    change=None,
    work_type=None,
) -> Task:
    """Build a Task; Schoolbox's due date defaults to ``due``."""
    return Task(
        id=task_id,
        title=title,
        description=description,
        subject=subject,
        setter=setter,
        set_at=set_at,
        completion_status=completion_status,
        schoolbox_due=due if schoolbox_due is _UNSET else schoolbox_due,
        due=due,
        change=change,
        work_type=work_type,
    )


def make_lesson(  # pylint: disable=too-many-arguments
    start: datetime, minutes=60, subject="Maths", location="R12", description=None, *, period=None, day=None, code=None
) -> Lesson:
    """Build a Lesson starting at ``start`` and lasting ``minutes``."""
    return Lesson(
        start=start,
        end=start + timedelta(minutes=minutes),
        subject=subject,
        location=location,
        description=description,
        period=period,
        day=day,
        code=code,
    )


def make_event(
    title="Camp", *, start, end, all_day=None, category="Camps", location=None, description=None, event_id="e1"
) -> SchoolEvent:
    """Build a SchoolEvent; it's all-day when start is a date."""
    return SchoolEvent(
        id=event_id,
        title=title,
        start=start,
        end=end,
        all_day=(not isinstance(start, datetime)) if all_day is None else all_day,
        category=category,
        location=location,
        description=description,
    )


def make_student(  # pylint: disable=too-many-arguments
    student_id="student-1", *, tasks=(), lessons=(), events=(), today: date, lookahead_days=7, name="Test Student"
) -> StudentData:
    """Build a StudentData; lessons are sorted by start like the coordinator does."""
    return StudentData(
        id=student_id,
        name=name,
        tasks=tuple(tasks),
        lessons=tuple(sorted(lessons, key=lambda lesson: lesson.start)),
        today=today,
        lookahead_days=lookahead_days,
        events=tuple(events),
    )


def make_data(*students: StudentData, last_updated=None, token_expires=None) -> SchoolboxData:
    """Build a SchoolboxData from students."""
    return SchoolboxData(
        students={student.id: student for student in students},
        last_updated=last_updated or datetime(2026, 11, 14, 8, 0, tzinfo=zoneinfo.ZoneInfo("Australia/Melbourne")),
        token_expires=token_expires,
    )


def assessment_page(submissions: tuple[str, ...] = (), *, online: bool = True) -> str:
    """An assessment page as Schoolbox serves it, cut down to the parts hand-ins are read from.

    ``submissions`` are the hand-in times, newest first; ``online=False`` is a task that
    doesn't take online hand-ins.
    """
    accepts = (
        "This assessment no longer accepts submissions."
        if online
        else "This assessment does not accept online submissions."
    )
    history = ""
    if submissions:
        entries = "".join(f"""<li class="actions-small-1"><div class="list-item"><div class="card small-12 ">
            <a href="/search/user/4021" title="View Profile"><img src="/portrait.php?id=4021" alt="Jamie Example" />
            <p>
                Submission by Jamie Example
            </p>
            <p class="meta">{when}</p></a></div></div></li>""" for when in submissions)
        history = f"""<h2 class="subheader">Submission History</h2>
        <section data-submission-history data-test="assessment-submission-history">
        <ul class="information-list threaded">{entries}</ul></section>"""
    return f"""<!DOCTYPE html><html><head><title>Example Portal - Analytical Essay - Jamie Example</title></head>
    <body><ul><li><sbx-icon name="upload"></sbx-icon> {accepts}</li></ul>
    <script src="https://schoolbox-static.cloud/26.2.4-0/js/submissions/jquery.kami-export.js"></script>
    <script>var $history = $('[data-submission-history]');</script>{history}</body></html>"""


def learning_activity_page(verified: bool = False) -> str:
    """A learning activity's page (no hand-ins; the teacher verifies it), cut down."""
    said = "has verified" if verified else "has not verified"
    return f"""<!DOCTYPE html><html><head><title>Example Portal</title></head><body>
    <h1>Weather Report</h1><p>Due Feb 19, 2027</p><p>Learning Activity</p>
    <p>Jamie Example</p><p>Your teacher {said} that you have completed this task.</p></body></html>"""
