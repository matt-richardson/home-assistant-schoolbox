"""Test the Schoolbox calendar platform: the timetable and the school events calendars."""

from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from conftest import make_data, make_event, make_lesson, make_student, make_task

from custom_components.schoolbox.calendar import SchoolboxCalendar, SchoolboxEventsCalendar, async_setup_entry
from custom_components.schoolbox.const import DOMAIN

STUDENT = "test-student-123"
MELB = timezone(timedelta(hours=11))
NOW = datetime(2027, 2, 17, 10, 30, tzinfo=MELB)


def _coordinator(**student):
    coordinator = MagicMock()
    coordinator.last_update_success = True
    coordinator.data = make_data(make_student(STUDENT, today=NOW.date(), name="Alex", **student))
    return coordinator


@pytest.fixture
def now(melbourne):  # pylint: disable=unused-argument
    """Freeze the integration's clock at NOW (Wednesday 17 Feb 2027, 10:30 Melbourne)."""
    with patch("custom_components.schoolbox.dates.get_offset_time", return_value=NOW):
        yield NOW


def _lessons():
    return [
        make_lesson(
            NOW.replace(hour=8, minute=55),
            subject="Year 9 Food Technology",
            location="F12",
            period="Period 1",
            day="Day 3",
            code="-FT01-B",
        ),
        make_lesson(NOW.replace(hour=10, minute=0), subject="Year 9 Science", location="S03", period="Period 2"),
        make_lesson(NOW.replace(hour=11, minute=30), subject="Year 9 Geography", location="G2"),
        make_lesson(NOW.replace(hour=8, minute=55) + timedelta(days=1), subject="Year 9 English", location="B07"),
    ]


@pytest.mark.asyncio
async def test_setup_adds_two_calendars_per_student(mock_config_entry):
    """Each student gets a timetable calendar and a school events calendar."""
    hass = MagicMock()
    hass.data = {DOMAIN: {mock_config_entry.entry_id: _coordinator()}}
    added = []
    await async_setup_entry(hass, mock_config_entry, added.extend)

    assert [type(entity) for entity in added] == [
        SchoolboxCalendar,
        SchoolboxEventsCalendar,
        SchoolboxCalendar,
        SchoolboxEventsCalendar,
    ]
    assert len({entity.unique_id for entity in added}) == 4
    assert added[0].unique_id == "test-entry-id_calendar_test-student-123"
    assert added[1].unique_id == "test-entry-id_events_test-student-123"


def test_timetable_names(mock_config_entry):
    """The timetable calendar is named after the student."""
    calendar = SchoolboxCalendar(_coordinator(), mock_config_entry, STUDENT)
    assert calendar.name == "Schedule (Alex)"
    assert calendar.icon == "mdi:calendar-month"
    assert SchoolboxEventsCalendar(_coordinator(), mock_config_entry, STUDENT).name == "School events (Alex)"


def test_timetable_event_is_current_lesson(mock_config_entry, now):  # pylint: disable=unused-argument
    """During a lesson, the calendar's event is that lesson, described by period, day and class code."""
    calendar = SchoolboxCalendar(_coordinator(lessons=_lessons()), mock_config_entry, STUDENT)
    event = calendar.event
    assert event.summary == "Year 9 Science"
    assert event.location == "S03"
    assert event.description == "Period 2"


def test_timetable_event_is_next_lesson_between_lessons(mock_config_entry, now):
    """Between lessons, the event is the next one."""
    with patch("custom_components.schoolbox.dates.get_offset_time", return_value=now.replace(hour=11, minute=10)):
        event = SchoolboxCalendar(_coordinator(lessons=_lessons()), mock_config_entry, STUDENT).event
    assert event.summary == "Year 9 Geography"
    assert event.description is None


def test_timetable_event_none_after_last_lesson(mock_config_entry, now):
    """After the last lesson, there's no event; with no student data there's none either."""
    with patch("custom_components.schoolbox.dates.get_offset_time", return_value=now + timedelta(days=3)):
        assert SchoolboxCalendar(_coordinator(lessons=_lessons()), mock_config_entry, STUDENT).event is None
    assert SchoolboxCalendar(_coordinator(), mock_config_entry, STUDENT).event is None
    coordinator = _coordinator()
    coordinator.data = None
    assert SchoolboxCalendar(coordinator, mock_config_entry, STUDENT).event is None


def test_timetable_description_has_period_day_and_code(mock_config_entry):
    """A lesson's description gives its period and cycle day, then its class code."""
    lesson = _lessons()[0]
    assert SchoolboxCalendar._build_event_description(lesson) == "Period 1, Day 3\nClass: -FT01-B"


@pytest.mark.asyncio
async def test_timetable_events_in_range(mock_config_entry, now):
    """Lessons overlapping the requested range are returned; a lesson without a subject is "Class"."""
    lessons = _lessons() + [make_lesson(now.replace(hour=14), subject=None)]
    calendar = SchoolboxCalendar(_coordinator(lessons=lessons), mock_config_entry, STUDENT)

    today = await calendar.async_get_events(MagicMock(), now.replace(hour=0), now.replace(hour=23, minute=59))
    assert [event.summary for event in today] == [
        "Year 9 Food Technology",
        "Year 9 Science",
        "Year 9 Geography",
        "Class",
    ]
    coordinator = _coordinator()
    coordinator.data = None
    assert (
        await SchoolboxCalendar(coordinator, mock_config_entry, STUDENT).async_get_events(MagicMock(), now, now) == []
    )


def _school_events():
    return [
        make_event(
            "Year 7 Camp",
            start=date(2027, 2, 17),
            end=date(2027, 2, 20),
            category="Camps",
            description="Bring a sleeping bag",
            event_id="501",
        ),
        make_event(
            "Parent Information Evening",
            start=NOW.replace(hour=18, minute=0),
            end=NOW.replace(hour=19, minute=0),
            category="Community",
            location="Theatre",
            event_id="502",
        ),
        make_event(
            "Swimming Carnival",
            start=date(2027, 2, 10),
            end=date(2027, 2, 11),
            category="Extra-curricular",
            event_id=None,
        ),
    ]


def _due_work():
    return [
        make_task("505", title="Media Portfolio", due=date(2027, 2, 19), subject="Year 9 Creative Writing"),
        make_task(
            "506",
            title="Paragraph Draft",
            due=date(2027, 2, 22),
            schoolbox_due=date(2027, 2, 19),
            subject="Year 10A English",
            work_type="Formative Assessment Task",
            change={"active": {"new_due_date": "2027-02-22", "reason": "Extension"}},
            completion_status="Completed",
        ),
        make_task("9", title="No date", due=None),
    ]


@pytest.mark.asyncio
async def test_events_calendar_lists_events_and_due_work(mock_config_entry, now):
    """School events and due work (as all-day items on the date in force) come back in start order."""
    calendar = SchoolboxEventsCalendar(
        _coordinator(events=_school_events(), tasks=_due_work()), mock_config_entry, STUDENT
    )
    events = await calendar.async_get_events(
        MagicMock(), datetime(2027, 2, 16, tzinfo=MELB), datetime(2027, 3, 1, tzinfo=MELB)
    )

    assert [(event.summary, event.start) for event in events] == [
        ("Year 7 Camp", date(2027, 2, 17)),
        ("Parent Information Evening", now.replace(hour=18, minute=0)),
        ("Due: Media Portfolio", date(2027, 2, 19)),
        ("Due: Paragraph Draft", date(2027, 2, 22)),
    ]
    camp, evening, folio, paragraph = events
    assert camp.end == date(2027, 2, 20)
    assert camp.description == "Camps\nBring a sleeping bag"
    assert camp.uid == "event-501"
    assert evening.location == "Theatre"
    assert folio.end == date(2027, 2, 20)
    assert folio.uid == "due-505"
    assert folio.description == "Year 9 Creative Writing"
    assert paragraph.description == (
        "Year 10A English\nFormative Assessment Task\nMoved on the dashboard from 2027-02-19\nCompleted"
    )


@pytest.mark.asyncio
async def test_events_calendar_range_excludes_past_events(mock_config_entry, now):  # pylint: disable=unused-argument
    """An event that ended before the range isn't returned; one without an ID has no uid."""
    calendar = SchoolboxEventsCalendar(_coordinator(events=_school_events()), mock_config_entry, STUDENT)
    events = await calendar.async_get_events(
        MagicMock(), datetime(2027, 2, 1, tzinfo=MELB), datetime(2027, 2, 12, tzinfo=MELB)
    )
    assert [(event.summary, event.uid) for event in events] == [("Swimming Carnival", None)]


def test_events_calendar_current_event(mock_config_entry, now):  # pylint: disable=unused-argument
    """The event is the first one not yet over: the camp that's on today."""
    calendar = SchoolboxEventsCalendar(
        _coordinator(events=_school_events(), tasks=_due_work()), mock_config_entry, STUDENT
    )
    assert calendar.event.summary == "Year 7 Camp"


def test_events_calendar_no_event(mock_config_entry, now):  # pylint: disable=unused-argument
    """With nothing coming up, or no data, there's no event."""
    assert SchoolboxEventsCalendar(_coordinator(), mock_config_entry, STUDENT).event is None
    coordinator = _coordinator()
    coordinator.data = None
    assert SchoolboxEventsCalendar(coordinator, mock_config_entry, STUDENT).event is None


def test_due_work_shows_hand_in():
    """A handed-in task's calendar item says when it was handed in."""
    from dataclasses import replace

    from custom_components.schoolbox.calendar import _due_work_event

    task = make_task("505", title="Media Portfolio", due=date(2027, 2, 19), subject="Year 9 Creative Writing")
    assert _due_work_event(replace(task, submitted=True, submitted_at="Feb 12, 2027 3:06pm")).description == (
        "Year 9 Creative Writing\nHanded in Feb 12, 2027 3:06pm"
    )
    assert _due_work_event(replace(task, submitted=True)).description == "Year 9 Creative Writing\nHanded in"
