"""Typed Schoolbox data: lessons, due work, school events and the shared due-date buckets.

All of it comes from Schoolbox's calendar endpoint, which returns FullCalendar-style
events: ``title``, ``start``, ``end``, ``allDay`` and ``className`` at the top, and the
details in ``data.meta``.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Any

from homeassistant.util import dt as dt_util

from .const import DUE_WORK_TYPE, TASK_STATUS_COMPLETED, TASK_STATUS_TODO

UNKNOWN_SUBJECT = "Unknown Subject"

_DAY_LABEL = re.compile(r"^day\s+\d+$", re.IGNORECASE)
_TRAILING_CODE = re.compile(r"\s*\(([^()]*)\)\s*$")
_TAGS = re.compile(r"<[^>]+>")


class Bucket(StrEnum):
    """Where a due date falls relative to today."""

    OVERDUE = "overdue"
    THIS_WEEK = "this_week"
    LATER = "later"
    NO_DATE = "no_date"


def bucket(due: date | None, today: date, lookahead_days: float) -> Bucket:
    """Return the bucket for a due date: this week is [today, today + lookahead_days)."""
    if due is None:
        return Bucket.NO_DATE
    if due < today:
        return Bucket.OVERDUE
    if due < today + timedelta(days=lookahead_days):
        return Bucket.THIS_WEEK
    return Bucket.LATER


def parse_time(value: Any) -> datetime | None:
    """Parse a Schoolbox time; a time or date without a timezone is Home Assistant local.

    A bare date (all-day events) gives local midnight. Empty or unreadable values give None.
    """
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=dt_util.get_default_time_zone())
    return parsed


def _dict(value: Any) -> dict[str, Any]:
    """The value if it's a dict, else an empty one (Schoolbox sends [] or null for empty objects)."""
    return value if isinstance(value, dict) else {}


def _meta(event: dict[str, Any]) -> dict[str, Any]:
    return _dict(_dict(event.get("data")).get("meta"))


def _text(value: Any) -> str | None:
    """Plain text from a Schoolbox HTML fragment (tags dropped, entities decoded), or None if empty."""
    if not value:
        return None
    text = html.unescape(_TAGS.sub(" ", str(value)))
    text = "\n".join(" ".join(line.split()) for line in text.splitlines())
    text = re.sub(r"\n{2,}", "\n", text).strip()
    return text or None


def without_code(name: Any) -> str | None:
    """Drop a trailing class code from a class name: "Year 10A English (-EN01-A)" → "Year 10A English"."""
    text = str(name or "").strip()
    return _TRAILING_CODE.sub("", text).strip() or None


def is_due_work(event: dict[str, Any]) -> bool:
    """Whether a calendar event is due work (an assessment task) rather than a school event."""
    meta = _meta(event)
    return meta.get("type") == DUE_WORK_TYPE or bool(meta.get("assessmentType"))


@dataclass(frozen=True, slots=True)
class Lesson:  # pylint: disable=too-many-instance-attributes
    """A timetabled class."""

    start: datetime
    end: datetime
    subject: str | None
    location: str | None
    description: str | None
    period: str | None = None
    day: str | None = None
    code: str | None = None

    @classmethod
    def from_schoolbox(cls, event: dict[str, Any]) -> Lesson:
        """Build a lesson from a timetable event.

        Schoolbox puts the details in the title, e.g.
        "Day 6, Period 1, Year 9 Food Technology (-FT01-B), F12": the day of the
        timetable cycle, the period, the class with its code, and the room.

        Raises:
            ValueError: the event has no readable start or end.
        """
        start = parse_time(event.get("start"))
        end = parse_time(event.get("end"))
        if start is None or end is None:
            raise ValueError(f"lesson without a start or end: {event.get('title')!r}")

        data = _dict(event.get("data"))
        code = _dict(data.get("timetable")).get("code") or None
        parts = [part.strip() for part in str(event.get("title") or "").split(",")]
        details = _title_details(parts, code)
        subject = details["subject"] or (
            without_code(_dict(_dict(data.get("links")).get("category")).get("name"))
            or str(event.get("title") or "").strip()
            or UNKNOWN_SUBJECT
        )
        return cls(
            start=start,
            end=end,
            subject=subject,
            location=_meta(event).get("location") or details["room"],
            description=details["code"],
            period=details["period"],
            day=details["day"],
            code=details["code"],
        )


def _title_details(parts: list[str], code: str | None) -> dict[str, str | None]:
    """Read a timetable title's parts: day, period, subject (without its code), the code and the room."""
    day = parts[0] if parts and _DAY_LABEL.match(parts[0]) else None
    details: dict[str, str | None] = {"day": day, "period": None, "subject": None, "room": None, "code": code}
    class_index = _class_part(parts, code)
    if class_index is None:
        return details
    details["subject"] = without_code(parts[class_index])
    if code is None:
        found = _TRAILING_CODE.search(parts[class_index])
        details["code"] = found.group(1).strip() if found else None
    first_detail = 1 if day else 0
    if class_index > first_detail:
        details["period"] = ", ".join(parts[first_detail:class_index])
    details["room"] = ", ".join(p for p in parts[class_index + 1 :] if p) or None
    return details


def _class_part(parts: list[str], code: str | None) -> int | None:
    """Index of the title part naming the class: the one with its code in brackets."""
    if code:
        for index, part in enumerate(parts):
            if f"({code})" in part:
                return index
    for index, part in enumerate(parts):
        if _TRAILING_CODE.search(part):
            return index
    return None


@dataclass(frozen=True, slots=True)
class Task:  # pylint: disable=too-many-instance-attributes
    """A piece of due work; ``due`` is the date in force and ``schoolbox_due`` is the school's."""

    id: str
    title: str | None
    description: str | None
    subject: str | None
    setter: Any
    set_at: datetime | None
    completion_status: str | None
    schoolbox_due: date | None
    due: date | None
    change: dict[str, Any] | None = None
    work_type: str | None = None
    # The task's assessment page, where hand-ins are recorded
    details_path: str | None = None
    # Schoolbox's time for the latest hand-in, set once the assessment page shows one
    submitted_at: str | None = None
    submitted: bool = False

    @classmethod
    def from_schoolbox(cls, event: dict[str, Any]) -> Task:
        """Build a task from a due work calendar event, with no dashboard change applied.

        Raises:
            ValueError: the event has no ID.
        """
        meta = _meta(event)
        event_id = meta.get("eventId")
        if event_id in (None, ""):
            raise ValueError(f"due work without an ID: {event.get('title')!r}")
        title = (
            meta.get("title") or str(event.get("title") or "").rsplit("\n", maxsplit=1)[-1].strip() or "Untitled Task"
        )
        due_at = parse_time(event.get("start"))
        return cls(
            id=str(event_id),
            title=title,
            description=_text(meta.get("detail")),
            subject=without_code(meta.get("folderName")),
            setter=meta.get("author") or None,
            set_at=None,
            completion_status=TASK_STATUS_COMPLETED if meta.get("completed") else TASK_STATUS_TODO,
            schoolbox_due=dt_util.as_local(due_at).date() if due_at else None,
            due=dt_util.as_local(due_at).date() if due_at else None,
            work_type=meta.get("workType") or None,
            details_path=_dict(_dict(event.get("data")).get("custom")).get("moreDetailsLink") or None,
        )

    @property
    def is_completed(self) -> bool:
        """Whether Schoolbox marks the task completed (a teacher's mark, separate from handing it in)."""
        return (self.completion_status or "").lower() == TASK_STATUS_COMPLETED.lower()

    @property
    def is_done(self) -> bool:
        """Whether the task needs nothing more: handed in, or marked completed."""
        return self.submitted or self.is_completed

    @property
    def _active_change(self) -> dict[str, Any]:
        return (self.change or {}).get("active") or {}

    @property
    def due_date_changed(self) -> bool:
        """Whether a dashboard change moved the due date."""
        return bool(self._active_change.get("new_due_date"))

    @property
    def change_reason(self) -> str | None:
        """The reason given for the active dashboard change, if any."""
        return self._active_change.get("reason")


@dataclass(frozen=True, slots=True)
class SchoolEvent:  # pylint: disable=too-many-instance-attributes
    """A school or group calendar event (camps, excursions, holidays, parent evenings…)."""

    id: str | None
    title: str
    start: datetime | date
    end: datetime | date
    all_day: bool
    category: str | None
    location: str | None
    description: str | None

    @classmethod
    def from_schoolbox(cls, event: dict[str, Any]) -> SchoolEvent:
        """Build a school event from a calendar event.

        All-day events get dates, with an exclusive end as Home Assistant expects.
        Raises:
            ValueError: the event has no readable start.
        """
        start = parse_time(event.get("start"))
        if start is None:
            raise ValueError(f"event without a start: {event.get('title')!r}")
        end = parse_time(event.get("end"))
        meta = _meta(event)
        all_day = bool(event.get("allDay"))
        start_value: datetime | date
        end_value: datetime | date
        if all_day:
            start_value = start.date()
            end_value = end.date() if end is not None and end.date() > start.date() else start.date() + timedelta(1)
        else:
            start_value = start
            end_value = end if end is not None and end > start else start + timedelta(hours=1)
        event_id = meta.get("eventId")
        return cls(
            id=None if event_id in (None, "") else str(event_id),
            title=str(event.get("title") or "").strip() or "School event",
            start=start_value,
            end=end_value,
            all_day=all_day,
            category=meta.get("type") or None,
            location=meta.get("location") or None,
            description=_text(meta.get("detail")),
        )


@dataclass(frozen=True)
class StudentData:  # pylint: disable=too-many-instance-attributes
    """One student's tasks, lessons and school events, bucketed relative to ``today``."""

    id: str
    name: str | None
    tasks: tuple[Task, ...]
    lessons: tuple[Lesson, ...]
    today: date
    lookahead_days: float
    events: tuple[SchoolEvent, ...] = ()

    @property
    def open_tasks(self) -> list[Task]:
        """Tasks not handed in and not marked completed.

        Schoolbox's calendar returns finished due work too, so everything that counts or
        lists work still to do starts from these.
        """
        return [t for t in self.tasks if not t.is_done]

    @property
    def upcoming(self) -> list[Task]:
        """Open tasks due from today up to the lookahead."""
        return [t for t in self.open_tasks if bucket(t.due, self.today, self.lookahead_days) is Bucket.THIS_WEEK]

    @property
    def overdue(self) -> list[Task]:
        """Open tasks due before today."""
        return [t for t in self.open_tasks if bucket(t.due, self.today, self.lookahead_days) is Bucket.OVERDUE]

    @property
    def due_today(self) -> list[Task]:
        """Open tasks due today."""
        return [t for t in self.open_tasks if t.due == self.today]


@dataclass(frozen=True)
class SchoolboxData:
    """Everything the coordinator fetched."""

    students: dict[str, StudentData]
    last_updated: datetime
    token_expires: datetime | None = None

    def student(self, student_id: str) -> StudentData | None:
        """Return a student's data, or None if unknown."""
        return self.students.get(student_id)
