"""Calendar platform for the Schoolbox integration.

Each student gets two calendars: their timetable ("Schedule"), and school events
with due work ("School events"), so the timetable's many lessons don't crowd out
camps, excursions, holidays and deadlines.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import dates
from .const import DOMAIN
from .coordinator import SchoolboxUpdateCoordinator
from .entity import SchoolboxBaseEntity
from .entry_config import student_ids
from .models import Lesson, SchoolEvent, Task


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Schoolbox calendars."""
    coordinator: SchoolboxUpdateCoordinator = hass.data[DOMAIN][config_entry.entry_id]
    entities: list[CalendarEntity] = []
    for student_id in student_ids(config_entry):
        entities.append(SchoolboxCalendar(coordinator, config_entry, student_id))
        entities.append(SchoolboxEventsCalendar(coordinator, config_entry, student_id))
    async_add_entities(entities)


class SchoolboxCalendar(SchoolboxBaseEntity, CalendarEntity):  # pylint: disable=abstract-method  # read-only
    """A student's timetable."""

    def __init__(
        self,
        coordinator: SchoolboxUpdateCoordinator,
        config_entry: ConfigEntry,
        student_id: str,
    ) -> None:
        """Initialize the calendar."""
        super().__init__(coordinator, config_entry, student_id, "Schedule")
        self._config_entry = config_entry
        self._attr_unique_id = f"{config_entry.entry_id}_calendar_{student_id}"
        self._attr_icon = "mdi:calendar-month"
        self._attr_should_poll = False

    @property
    def event(self) -> CalendarEvent | None:
        """Return the current or next lesson."""
        student = self._student
        if student is None or not student.lessons:
            return None
        now = dates.get_offset_time()
        for lesson in student.lessons:
            if lesson.start <= now <= lesson.end:
                return self._convert_to_calendar_event(lesson)
        # Lessons are sorted by start time, so the first later one is next
        for lesson in student.lessons:
            if lesson.start > now:
                return self._convert_to_calendar_event(lesson)
        return None

    async def async_get_events(
        self,
        hass: HomeAssistant,  # pylint: disable=unused-argument
        start_date: datetime,
        end_date: datetime,
    ) -> list[CalendarEvent]:
        """Return the lessons that overlap a range."""
        student = self._student
        if student is None:
            return []
        return [
            self._convert_to_calendar_event(lesson)
            for lesson in student.lessons
            if lesson.end >= start_date and lesson.start <= end_date
        ]

    def _convert_to_calendar_event(self, lesson: Lesson) -> CalendarEvent:
        """Convert a lesson to a CalendarEvent."""
        return CalendarEvent(
            start=lesson.start,
            end=lesson.end,
            summary=lesson.subject or "Class",
            description=self._build_event_description(lesson),
            location=lesson.location,
        )

    @staticmethod
    def _build_event_description(lesson: Lesson) -> str | None:
        """Describe a lesson: its period and day of the cycle, then its class code."""
        when = ", ".join(part for part in (lesson.period, lesson.day) if part)
        parts = [when] if when else []
        if lesson.code:
            parts.append(f"Class: {lesson.code}")
        return "\n".join(parts) if parts else None


class SchoolboxEventsCalendar(SchoolboxBaseEntity, CalendarEntity):  # pylint: disable=abstract-method  # read-only
    """A student's school events, with due work as all-day items on its due date."""

    def __init__(
        self,
        coordinator: SchoolboxUpdateCoordinator,
        config_entry: ConfigEntry,
        student_id: str,
    ) -> None:
        """Initialize the calendar."""
        super().__init__(coordinator, config_entry, student_id, "School events")
        self._config_entry = config_entry
        self._attr_unique_id = f"{config_entry.entry_id}_events_{student_id}"
        self._attr_icon = "mdi:calendar-star"
        self._attr_should_poll = False

    def _all_events(self) -> list[CalendarEvent]:
        student = self._student
        if student is None:
            return []
        items = [_school_event(event) for event in student.events]
        items += [_due_work_event(task) for task in student.tasks if task.due is not None]
        return sorted(items, key=lambda item: _as_datetime(item.start))

    @property
    def event(self) -> CalendarEvent | None:
        """Return the event happening now, or the next one."""
        now = dates.get_offset_time()
        upcoming = [item for item in self._all_events() if _as_datetime(item.end) > now]
        return upcoming[0] if upcoming else None

    async def async_get_events(
        self,
        hass: HomeAssistant,  # pylint: disable=unused-argument
        start_date: datetime,
        end_date: datetime,
    ) -> list[CalendarEvent]:
        """Return the events that overlap a range."""
        return [
            item
            for item in self._all_events()
            if _as_datetime(item.end) > start_date and _as_datetime(item.start) < end_date
        ]


def _school_event(event: SchoolEvent) -> CalendarEvent:
    description = "\n".join(part for part in (event.category, event.description) if part) or None
    return CalendarEvent(
        start=event.start,
        end=event.end,
        summary=event.title,
        description=description,
        location=event.location,
        uid=f"event-{event.id}" if event.id else None,
    )


def _due_work_event(task: Task) -> CalendarEvent:
    assert task.due is not None
    details = [part for part in (task.subject, task.work_type) if part]
    if task.due_date_changed and task.schoolbox_due:
        details.append(f"Moved on the dashboard from {task.schoolbox_due.isoformat()}")
    if task.submitted:
        details.append(f"Handed in {task.submitted_at}" if task.submitted_at else "Handed in")
    if task.is_completed:
        details.append("Completed")
    return CalendarEvent(
        start=task.due,
        end=task.due + timedelta(days=1),
        summary=f"Due: {task.title}",
        description="\n".join(details) or None,
        uid=f"due-{task.id}",
    )


def _as_datetime(value: date | datetime) -> datetime:
    """A calendar time as an aware datetime; a date is local midnight (all-day ends are already exclusive)."""
    if isinstance(value, datetime):
        return value
    return dt_util.start_of_local_day(value)
