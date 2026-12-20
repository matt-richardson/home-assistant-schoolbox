"""Tests for the Schoolbox update coordinator."""

from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from conftest import make_jwt, sb_due_work, sb_event, sb_lesson, schoolbox_due
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.schoolbox.coordinator import ISSUE_STUDENT_NOT_ACCESSIBLE, ISSUE_TOKEN_EXPIRING
from custom_components.schoolbox.coordinator import SchoolboxUpdateCoordinator as Coordinator
from custom_components.schoolbox.exceptions import (
    SchoolboxAuthenticationError,
    SchoolboxConnectionError,
    SchoolboxDataError,
    SchoolboxPermissionError,
    SchoolboxRateLimitError,
    SchoolboxTokenExpiredError,
    SchoolboxUnexpectedResponseError,
)

MELB = timezone(timedelta(hours=11))
NOW = datetime(2027, 2, 17, 10, 30, tzinfo=MELB)


@pytest.fixture(autouse=True)
def frozen(melbourne):  # pylint: disable=unused-argument
    """Freeze the integration's clock at NOW (Wednesday 17 Feb 2027, 10:30 Melbourne)."""
    with patch("custom_components.schoolbox.dates.get_offset_time", return_value=NOW):
        yield


@pytest.fixture
def issues():
    """Record repair issues created and deleted."""
    with (
        patch("custom_components.schoolbox.coordinator.ir.async_create_issue") as create,
        patch("custom_components.schoolbox.coordinator.ir.async_delete_issue") as delete,
    ):
        yield create, delete


def _created(create):
    return [call.args[2] for call in create.call_args_list]


def _api(timetable=(), events=()):
    api = AsyncMock()
    api.get_timetable.return_value = list(timetable)
    api.get_events.return_value = list(events)
    return api


def _coordinator(hass, api, student_ids=("4021",), **kwargs):
    return Coordinator(hass=hass, api=api, student_ids=list(student_ids), **kwargs)


@pytest.mark.asyncio
async def test_update_builds_student_data(hass, issues):  # pylint: disable=unused-argument
    """Lessons, due work and school events are sorted out from the calendar."""
    api = _api(
        timetable=[
            sb_lesson(NOW.replace(hour=11, minute=30), subject="Year 9 Geography", code="-GE01-C"),
            sb_lesson(NOW.replace(hour=8, minute=55), subject="Year 9 Food Technology", code="-FT01-B"),
        ],
        events=[
            sb_due_work(505, title="Media Portfolio", due=schoolbox_due(2)),
            sb_event(502, title="Parent Evening", start="2027-02-18T18:00:00+11:00", end="", all_day=False),
            sb_event(501, title="Year 7 Camp", start="2027-02-17", end="2027-02-20"),
        ],
    )
    coordinator = _coordinator(hass, api, student_names={"4021": "Alex"}, task_lookahead_days=7)

    data = await coordinator._async_update_data()

    student = data.student("4021")
    assert student.name == "Alex"
    assert [lesson.subject for lesson in student.lessons] == ["Year 9 Food Technology", "Year 9 Geography"]
    assert [task.title for task in student.upcoming] == ["Media Portfolio"]
    assert [event.title for event in student.events] == ["Year 7 Camp", "Parent Evening"]
    assert student.today == date(2027, 2, 17)
    assert data.last_updated == NOW
    assert coordinator.statistics["successful_updates"] == 1


@pytest.mark.asyncio
async def test_fetch_ranges(hass, issues):  # pylint: disable=unused-argument
    """The timetable is fetched for 70 days from today (across the summer holidays); events from 28 back to 90 ahead."""
    api = _api()
    await _coordinator(hass, api)._async_update_data()

    midnight = NOW.replace(hour=0, minute=0)
    api.get_timetable.assert_awaited_once_with("4021", midnight, midnight + timedelta(days=70))
    api.get_events.assert_awaited_once_with("4021", midnight - timedelta(days=28), midnight + timedelta(days=90))


@pytest.mark.asyncio
async def test_every_student_fetched(hass, issues):  # pylint: disable=unused-argument
    api = _api()
    data = await _coordinator(hass, api, student_ids=("4021", "1002"))._async_update_data()
    assert list(data.students) == ["4021", "1002"]
    assert [call.args[0] for call in api.get_events.await_args_list] == ["4021", "1002"]


@pytest.mark.asyncio
async def test_unreadable_items_skipped(hass, issues):  # pylint: disable=unused-argument
    """All-day timetable markers and events that can't be read are skipped; repeated due work is kept once."""
    no_end = sb_lesson(NOW.replace(hour=9))
    no_end["end"] = ""
    day_marker = sb_lesson(NOW.replace(hour=0))
    day_marker["allDay"] = True
    no_id = sb_due_work(None)
    no_start = sb_event(start="")
    api = _api(
        timetable=[no_end, day_marker, sb_lesson(NOW.replace(hour=10))],
        events=[no_id, no_start, sb_due_work(7, due=schoolbox_due(1)), sb_due_work(7, due=schoolbox_due(1))],
    )

    student = (await _coordinator(hass, api)._async_update_data()).student("4021")

    assert len(student.lessons) == 1
    assert [task.id for task in student.tasks] == ["7"]
    assert student.events == ()


@pytest.mark.asyncio
async def test_name_from_schoolbox_when_not_given(hass, issues):  # pylint: disable=unused-argument
    """Without a name from setup, the first name on the student's own attendance details is used."""
    api = _api(
        events=[
            sb_event(1, attendee=(1002, "Sam Other")),
            sb_event(2, attendee=(4021, "  ")),
            sb_event(3, attendee=(4021, "Alex Example")),
        ]
    )
    coordinator = _coordinator(hass, api, student_names={"4021": ""})
    data = await coordinator._async_update_data()
    assert data.student("4021").name == "Alex"


@pytest.mark.asyncio
async def test_name_falls_back_to_id(hass, issues):  # pylint: disable=unused-argument
    coordinator = _coordinator(hass, _api(events=[{"title": "x", "start": "2027-02-17", "data": []}]))
    assert (await coordinator._async_update_data()).student("4021").name == "Student 4021"
    assert coordinator.student_name("unknown") == "Student unknown"


@pytest.mark.asyncio
async def test_success_dismisses_issues(hass, issues):
    _create, delete = issues
    await _coordinator(hass, _api())._async_update_data()
    dismissed = {call.args[2] for call in delete.call_args_list}
    assert {"connection_error", "authentication_error", "data_error", ISSUE_STUDENT_NOT_ACCESSIBLE} <= dismissed


@pytest.mark.parametrize(
    ("error", "raised"),
    [
        (SchoolboxTokenExpiredError("expired"), ConfigEntryAuthFailed),
        (SchoolboxAuthenticationError("bad"), ConfigEntryAuthFailed),
    ],
)
@pytest.mark.asyncio
async def test_auth_errors_start_reauth(hass, issues, error, raised):
    create, _delete = issues
    api = _api()
    api.get_timetable.side_effect = error
    coordinator = _coordinator(hass, api)
    with pytest.raises(raised):
        await coordinator._async_update_data()
    assert _created(create) == ["authentication_error"]
    assert coordinator.statistics["failed_updates"] == 1


@pytest.mark.asyncio
async def test_student_not_accessible(hass, issues):
    """A student the token can't see raises an issue naming them."""
    create, _delete = issues
    api = _api()
    api.get_events.side_effect = SchoolboxPermissionError("You do not have permission to view this page.")
    with pytest.raises(UpdateFailed, match="4021"):
        await _coordinator(hass, api)._async_update_data()
    assert _created(create) == [ISSUE_STUDENT_NOT_ACCESSIBLE]
    assert create.call_args.kwargs["translation_placeholders"]["student_id"] == "4021"


@pytest.mark.asyncio
async def test_connection_errors_raise_issue_after_three(hass, issues):
    create, _delete = issues
    api = _api()
    api.get_timetable.side_effect = SchoolboxConnectionError("down")
    coordinator = _coordinator(hass, api)
    for _ in range(2):
        with pytest.raises(UpdateFailed):
            await coordinator._async_update_data()
    assert _created(create) == []
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    assert _created(create) == ["connection_error"]

    api.get_timetable.side_effect = None
    await coordinator._async_update_data()
    assert coordinator.consecutive_failures == 0


@pytest.mark.asyncio
async def test_rate_limit_raises_issue(hass, issues):
    create, _delete = issues
    api = _api()
    api.get_timetable.side_effect = SchoolboxRateLimitError("slow down")
    with pytest.raises(UpdateFailed):
        await _coordinator(hass, api)._async_update_data()
    assert _created(create) == ["rate_limit_error"]


@pytest.mark.parametrize("error", [SchoolboxDataError("bad"), SchoolboxUnexpectedResponseError("teapot", 418)])
@pytest.mark.asyncio
async def test_data_errors_raise_issue_after_two(hass, issues, error):
    create, _delete = issues
    api = _api()
    api.get_events.side_effect = error
    coordinator = _coordinator(hass, api)
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    assert _created(create) == []
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    assert _created(create) == ["data_error"]
    assert coordinator.statistics["error_counts"] == {type(error).__name__: 2}


@pytest.mark.asyncio
async def test_unexpected_errors_raise_issue_after_two(hass, issues):
    create, _delete = issues
    api = _api()
    api.get_events.side_effect = RuntimeError("boom")
    coordinator = _coordinator(hass, api)
    for _ in range(2):
        with pytest.raises(UpdateFailed):
            await coordinator._async_update_data()
    assert _created(create) == ["unexpected_error"]


@pytest.mark.asyncio
async def test_token_expiring_soon_raises_issue(hass, issues):
    """A token expiring within 30 days raises a warning; later, a new token clears it."""
    create, delete = issues
    soon = datetime.now(timezone.utc) + timedelta(days=10)
    coordinator = _coordinator(hass, _api(), token=make_jwt({"exp": int(soon.timestamp())}))
    data = await coordinator._async_update_data()

    assert data.token_expires == coordinator.token_expires
    assert ISSUE_TOKEN_EXPIRING in _created(create)
    placeholders = create.call_args_list[0].kwargs["translation_placeholders"]
    assert placeholders["expires"] == soon.date().isoformat()
    assert placeholders["days"] in ("9", "10")

    later = datetime.now(timezone.utc) + timedelta(days=200)
    coordinator = _coordinator(hass, _api(), token=make_jwt({"exp": int(later.timestamp())}))
    create.reset_mock()
    await coordinator._async_update_data()
    assert ISSUE_TOKEN_EXPIRING not in _created(create)
    assert ISSUE_TOKEN_EXPIRING in {call.args[2] for call in delete.call_args_list}


@pytest.mark.asyncio
async def test_expired_token_shows_zero_days(hass, issues):
    create, _delete = issues
    past = datetime.now(timezone.utc) - timedelta(days=3)
    await _coordinator(hass, _api(), token=make_jwt({"exp": int(past.timestamp())}))._async_update_data()
    assert create.call_args_list[0].kwargs["translation_placeholders"]["days"] == "0"


@pytest.mark.asyncio
async def test_token_without_expiry(hass, issues):
    create, _delete = issues
    coordinator = _coordinator(hass, _api(), token=make_jwt({"sub": "4021"}))
    await coordinator._async_update_data()
    assert coordinator.token_expires is None
    assert ISSUE_TOKEN_EXPIRING not in _created(create)


def test_event_sort_key_orders_dates_and_times():
    """All-day events sort at the start of their day, before timed events that day."""
    from custom_components.schoolbox.coordinator import _event_sort_key
    from custom_components.schoolbox.models import SchoolEvent

    def event(title, start):
        return SchoolEvent(None, title, start, start, isinstance(start, date), None, None, None)

    timed = event("Evening", NOW.replace(hour=18))
    all_day = event("Camp", date(2027, 2, 17))
    assert sorted([timed, all_day], key=_event_sort_key) == [all_day, timed]
