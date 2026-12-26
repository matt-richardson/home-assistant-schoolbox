"""Data update coordinator for the Schoolbox integration."""

from __future__ import annotations

import dataclasses
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import dates
from .api import SchoolboxAPIClient, token_expiry
from .const import (
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TASK_LOOKAHEAD_DAYS,
    DOMAIN,
    EVENTS_DAYS_AHEAD,
    EVENTS_DAYS_BEHIND,
    EVENTS_MAX_DAYS_BEHIND,
    ISSUES_URL,
    NO_ONLINE_SUBMISSION_RECHECK,
    SUBMISSION_RECHECK,
    TIMETABLE_DAYS_AHEAD,
    TOKEN_EXPIRY_WARNING_DAYS,
)
from .exceptions import (
    SchoolboxAuthenticationError,
    SchoolboxConnectionError,
    SchoolboxDataError,
    SchoolboxException,
    SchoolboxPermissionError,
    SchoolboxRateLimitError,
    SchoolboxTokenExpiredError,
    SchoolboxUnexpectedResponseError,
)
from .models import Lesson, SchoolboxData, SchoolEvent, StudentData, Task, is_due_work
from .submissions import HandIn, SubmissionStatus, parse_assessment_page
from .task_changes import TaskChangeStore, apply_changes, earliest_active_change

_LOGGER = logging.getLogger(__name__)

ISSUE_TOKEN_EXPIRING = "token_expiring"
ISSUE_STUDENT_NOT_ACCESSIBLE = "student_not_accessible"
ISSUE_ASSESSMENT_PAGE_UNRECOGNISED = "assessment_page_unrecognised"
# Issues a successful update clears (student issues are cleared per student)
_ISSUES = (
    "connection_error",
    "authentication_error",
    "rate_limit_error",
    "data_error",
    "unexpected_error",
)


def issue_id(key: str, entry_id: str | None, student_id: str | None = None) -> str:
    """An issue's ID: one per config entry (and student), so entries don't clear each other's issues."""
    return "_".join(part for part in (key, entry_id, student_id) if part)


@callback
def async_delete_entry_issues(hass: HomeAssistant, entry_id: str) -> None:
    """Delete every repair issue raised for a config entry."""
    registry = ir.async_get(hass)
    for domain, found_id in list(registry.issues):
        if domain == DOMAIN and (found_id.endswith(f"_{entry_id}") or f"_{entry_id}_" in found_id):
            ir.async_delete_issue(hass, DOMAIN, found_id)


class SchoolboxUpdateCoordinator(DataUpdateCoordinator[SchoolboxData]):  # pylint: disable=too-many-instance-attributes
    """Fetches every student's lessons, due work and school events from Schoolbox."""

    # Declared so type checkers without Home Assistant's types know it (the rebuild assigns it directly)
    data: SchoolboxData

    def __init__(  # pylint: disable=too-many-arguments
        self,
        hass: HomeAssistant,
        api: SchoolboxAPIClient,
        *,
        config_entry: ConfigEntry | None = None,
        student_ids: list[str],
        student_names: dict[str, str] | None = None,
        task_lookahead_days: float = DEFAULT_TASK_LOOKAHEAD_DAYS,
        change_store: TaskChangeStore | None = None,
        token: str | None = None,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(hass, _LOGGER, config_entry=config_entry, name=DOMAIN, update_interval=DEFAULT_SCAN_INTERVAL)
        self._entry_id = config_entry.entry_id if config_entry is not None else None
        self.api = api
        self.student_ids = list(student_ids)
        self.student_names = dict(student_names or {})
        self.task_lookahead_days = task_lookahead_days
        self.change_store = change_store
        self.token_expires = token_expiry(token) if token else None
        # Names Schoolbox gave for each student (from event attendance), used when setup gave none
        self._detected_names: dict[str, str] = {}
        # Raw Schoolbox data from the last successful fetch, per student, so dashboard
        # changes can be re-applied without calling Schoolbox again
        self._last_raw: dict[str, dict[str, Any]] = {}
        # Each open task's hand-in status and when it was read, by (student ID, task ID)
        self._hand_ins: dict[tuple[str, str], tuple[datetime, SubmissionStatus]] = {}
        # Tasks whose assessment page wasn't recognised when last read, with the page
        self._unrecognised: dict[tuple[str, str], str] = {}
        # Students the token couldn't see on the last update (their entities are unavailable)
        self.inaccessible: dict[str, str] = {}

        # Failure tracking for the issue registry
        self.consecutive_failures = 0
        self.consecutive_data_errors = 0

        self.statistics: dict[str, Any] = {
            "total_updates": 0,
            "successful_updates": 0,
            "failed_updates": 0,
            "last_update_time": None,
            "last_success_time": None,
            "last_failure_time": None,
            "error_counts": {},
        }

    async def _async_update_data(self) -> SchoolboxData:  # pylint: disable=too-many-statements
        """Fetch data from Schoolbox."""
        update_time = datetime.now(timezone.utc).isoformat()
        self.statistics["total_updates"] += 1
        self.statistics["last_update_time"] = update_time
        self._check_token_expiry()

        try:
            now = dates.get_offset_time()
            raw_by_student = await self._fetch_all_raw(now)
            # Every student is fetched before any is built, so a failure part way through
            # leaves the stored dashboard changes and the last fetch exactly as they were
            students = {sid: self._build_student_data(sid, raw, now) for sid, raw in raw_by_student.items()}
            self._last_raw = raw_by_student
            self._note_unrecognised_pages()

            _LOGGER.debug(
                "Updated Schoolbox data for %d students: %d lessons, %d tasks, %d events",
                len(students),
                sum(len(s.lessons) for s in students.values()),
                sum(len(s.tasks) for s in students.values()),
                sum(len(s.events) for s in students.values()),
            )
            self._handle_update_success(update_time)
            return SchoolboxData(students=students, last_updated=now, token_expires=self.token_expires)

        except SchoolboxTokenExpiredError as err:
            self._track_failure("SchoolboxTokenExpiredError")
            _LOGGER.warning("The Schoolbox token has expired; a new one is needed")
            self._create_issue("authentication_error", severity=ir.IssueSeverity.ERROR)
            raise ConfigEntryAuthFailed("Token expired") from err
        except SchoolboxAuthenticationError as err:
            self._track_failure("SchoolboxAuthenticationError")
            _LOGGER.error("Schoolbox rejected the token: %s", err)
            self._create_issue("authentication_error", severity=ir.IssueSeverity.ERROR)
            raise ConfigEntryAuthFailed(f"Authentication error: {err}") from err
        except _StudentNotAccessible as err:
            self._track_failure("SchoolboxPermissionError")
            self._note_inaccessible({err.student_id: err})
            raise UpdateFailed(f"No access to student {err.student_id}: {err}") from err
        except SchoolboxConnectionError as err:
            self._track_failure("SchoolboxConnectionError")
            self.consecutive_failures += 1
            _LOGGER.warning(
                "Connection error while updating Schoolbox data: %s (failure %d)", err, self.consecutive_failures
            )
            if self.consecutive_failures >= 3:
                self._create_issue(
                    "connection_error",
                    severity=ir.IssueSeverity.WARNING,
                    translation_placeholders={"consecutive_failures": str(self.consecutive_failures)},
                )
            raise UpdateFailed(f"Connection error: {err}") from err
        except SchoolboxRateLimitError as err:
            self._track_failure("SchoolboxRateLimitError")
            _LOGGER.warning("Rate limit error while updating Schoolbox data: %s", err)
            self._create_issue(
                "rate_limit_error",
                severity=ir.IssueSeverity.WARNING,
                translation_placeholders={"update_interval": str(int(DEFAULT_SCAN_INTERVAL.total_seconds() / 60))},
            )
            raise UpdateFailed("Rate limit exceeded") from err
        except (SchoolboxDataError, SchoolboxUnexpectedResponseError) as err:
            self._track_failure(type(err).__name__)
            self.consecutive_data_errors += 1
            _LOGGER.error("Data processing error: %s (error %d)", err, self.consecutive_data_errors)
            if self.consecutive_data_errors >= 2:
                self._create_issue(
                    "data_error",
                    severity=ir.IssueSeverity.WARNING,
                    translation_placeholders={"error_message": str(err)},
                )
            raise UpdateFailed(f"Data processing error: {err}") from err
        except Exception as err:
            self._track_failure("UnexpectedError")
            self.consecutive_failures += 1
            _LOGGER.exception("Unexpected error updating Schoolbox data (failure %d)", self.consecutive_failures)
            if self.consecutive_failures >= 2:
                self._create_issue(
                    "unexpected_error",
                    severity=ir.IssueSeverity.ERROR,
                    translation_placeholders={"error_message": str(err)},
                )
            raise UpdateFailed(f"Unexpected error: {err}") from err

    async def _fetch_all_raw(self, now: datetime) -> dict[str, dict[str, Any]]:
        """Fetch every student the token can see; students it can't are left out (and get an issue).

        Raises:
            _StudentNotAccessible: the token can't see any of the students.
        """
        raw_by_student = {}
        inaccessible: dict[str, _StudentNotAccessible] = {}
        for student_id in self.student_ids:
            try:
                raw_by_student[student_id] = await self._fetch_student_raw(student_id, now)
            except _StudentNotAccessible as err:
                inaccessible[student_id] = err
        if inaccessible and not raw_by_student:
            raise next(iter(inaccessible.values()))
        self._note_inaccessible(inaccessible)
        return raw_by_student

    def _note_inaccessible(self, inaccessible: dict[str, _StudentNotAccessible]) -> None:
        """Raise an issue for each student the token can't see, and clear it for the rest.

        Logged once when a student becomes inaccessible and once when they're back.
        """
        for student_id in self.student_ids:
            err = inaccessible.get(student_id)
            if err is None:
                if self.inaccessible.pop(student_id, None) is not None:
                    _LOGGER.info("Student %s's calendar can be read again", student_id)
                self._dismiss_issue(ISSUE_STUDENT_NOT_ACCESSIBLE, student_id)
                continue
            if student_id not in self.inaccessible:
                _LOGGER.error("The token can't see student %s's calendar: %s", student_id, err)
            self.inaccessible[student_id] = str(err)
            self._create_issue(
                ISSUE_STUDENT_NOT_ACCESSIBLE,
                severity=ir.IssueSeverity.ERROR,
                translation_placeholders={"student_id": student_id, "error_message": str(err)},
                student_id=student_id,
            )

    async def _fetch_student_raw(self, student_id: str, now: datetime) -> dict[str, Any]:
        """Fetch one student's raw timetable and events."""
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        try:
            timetable = await self.api.get_timetable(
                student_id, today_start, today_start + timedelta(days=TIMETABLE_DAYS_AHEAD)
            )
            events = await self.api.get_events(
                student_id,
                self._events_start(student_id, today_start),
                today_start + timedelta(days=EVENTS_DAYS_AHEAD),
            )
        except SchoolboxPermissionError as err:
            raise _StudentNotAccessible(student_id, str(err)) from err
        return {
            "timetable": timetable,
            "events": events,
            "hand_ins": await self._check_hand_ins(student_id, events, now),
        }

    async def _check_hand_ins(self, student_id: str, events: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
        """Return the open tasks that have been handed in, with Schoolbox's time for each hand-in.

        The calendar only knows whether a teacher marked a task completed, so the hand-in is
        read from each open task's assessment page: a hand-in is remembered once seen, and a
        page is re-read at most every SUBMISSION_RECHECK (daily for tasks without online
        hand-ins). A page that can't be read never fails the update; the task keeps what was
        known about it.
        """
        handed_in: dict[str, Any] = {}
        current: set[tuple[str, str]] = set()
        for event in events:
            if not is_due_work(event):
                continue
            try:
                task = Task.from_schoolbox(event)
            except ValueError, KeyError, TypeError, AttributeError:
                continue
            if task.is_completed or not task.details_path:
                continue
            key = (student_id, task.id)
            current.add(key)
            status = await self._hand_in_status(key, task.details_path, now)
            if status is not None and status.submitted:
                handed_in[task.id] = status.submitted_at
        for key in [k for k in self._hand_ins if k[0] == student_id and k not in current]:
            del self._hand_ins[key]
        for key in [k for k in self._unrecognised if k[0] == student_id and k not in current]:
            del self._unrecognised[key]
        return handed_in

    async def _hand_in_status(self, key: tuple[str, str], path: str, now: datetime) -> SubmissionStatus | None:
        """A task's hand-in status, from the last read while it's recent enough, else from its page."""
        cached = self._hand_ins.get(key)
        if cached is not None:
            read_at, status = cached
            recheck = (
                NO_ONLINE_SUBMISSION_RECHECK if status.state is HandIn.NO_ONLINE_SUBMISSION else SUBMISSION_RECHECK
            )
            if status.submitted or now - read_at < recheck:
                return status
        try:
            page = await self.api.get_assessment_page(path)
        except (SchoolboxException, ValueError) as err:
            _LOGGER.debug("Couldn't read the assessment page for task %s: %s", key[1], err)
            return cached[1] if cached is not None else None
        status = parse_assessment_page(page)
        self._hand_ins[key] = (now, status)
        if status.state is HandIn.UNRECOGNISED:
            if key not in self._unrecognised:
                _LOGGER.warning(
                    "Couldn't tell from task %s's assessment page (%s) whether it was handed in; "
                    "Schoolbox may have changed the page, so it counts as not handed in",
                    key[1],
                    path.split("?", 1)[0],
                )
            self._unrecognised[key] = path.split("?", 1)[0]
        else:
            self._unrecognised.pop(key, None)
        return status

    def _note_unrecognised_pages(self) -> None:
        """Raise an issue while any open task's assessment page wasn't recognised, and clear it after."""
        if not self._unrecognised:
            self._dismiss_issue(ISSUE_ASSESSMENT_PAGE_UNRECOGNISED)
            return
        self._create_issue(
            ISSUE_ASSESSMENT_PAGE_UNRECOGNISED,
            severity=ir.IssueSeverity.WARNING,
            translation_placeholders={
                "count": str(len(self._unrecognised)),
                "page": f"{self.api.url}{next(iter(self._unrecognised.values()))}",
                "issues_url": ISSUES_URL,
            },
        )

    def _events_start(self, student_id: str, today_start: datetime) -> datetime:
        """Where the events fetch starts: the usual window back, or further to keep moved tasks in view.

        A task moved later on the dashboard stays on the cards until its new date, so its
        Schoolbox date is fetched even when that's older than the usual window (up to a limit).
        """
        start = today_start - timedelta(days=EVENTS_DAYS_BEHIND)
        if self.change_store is None:
            return start
        since = (today_start - timedelta(days=EVENTS_DAYS_BEHIND)).date()
        earliest = earliest_active_change(self.change_store.state, student_id, since)
        if earliest is None:
            return start
        limit = today_start - timedelta(days=EVENTS_MAX_DAYS_BEHIND)
        wanted = today_start.replace(year=earliest.year, month=earliest.month, day=earliest.day)
        return max(limit, min(start, wanted))

    def _build_student_data(self, student_id: str, raw: dict[str, Any], now: datetime) -> StudentData:
        """Build a student's data from raw Schoolbox data, applying dashboard due date changes.

        The raw data is left unchanged, so it can be rebuilt from again.
        """
        tasks: list[Task] = []
        events: list[SchoolEvent] = []
        for event in raw["events"]:
            try:
                if is_due_work(event):
                    tasks.append(Task.from_schoolbox(event))
                else:
                    events.append(SchoolEvent.from_schoolbox(event))
            except (ValueError, KeyError, TypeError, AttributeError) as err:
                _LOGGER.warning("Skipping a Schoolbox event that couldn't be read: %s", err)
        self._remember_name(student_id, raw["events"])
        hand_ins = raw.get("hand_ins") or {}
        tasks = [
            dataclasses.replace(t, submitted=True, submitted_at=hand_ins[t.id]) if t.id in hand_ins else t
            for t in tasks
        ]
        return StudentData(
            id=student_id,
            name=self.student_name(student_id),
            tasks=tuple(apply_changes(self.change_store, student_id, _unique_tasks(tasks), now)),
            lessons=self._build_lessons(raw["timetable"]),
            today=now.date(),
            lookahead_days=self.task_lookahead_days,
            events=tuple(sorted(events, key=_event_sort_key)),
        )

    @staticmethod
    def _build_lessons(events: list[dict[str, Any]]) -> tuple[Lesson, ...]:
        """Build lessons from timetable events, skipping all-day markers and unreadable ones, sorted by start."""
        lessons = []
        for event in events:
            if event.get("allDay"):
                continue
            try:
                lessons.append(Lesson.from_schoolbox(event))
            except (ValueError, KeyError, TypeError, AttributeError) as err:
                _LOGGER.warning("Skipping a timetable event that couldn't be read: %s", err)
        return tuple(sorted(lessons, key=lambda lesson: lesson.start))

    def student_name(self, student_id: str) -> str:
        """The name to show for a student: the one given at setup, else Schoolbox's, else the ID."""
        return self.student_names.get(student_id) or self._detected_names.get(student_id) or f"Student {student_id}"

    def _remember_name(self, student_id: str, events: list[dict[str, Any]]) -> None:
        """Note the student's first name from Schoolbox's attendance details on their events."""
        for event in events:
            data = event.get("data")
            attendance = data.get("attendance") if isinstance(data, dict) else None
            if not isinstance(attendance, dict) or str(attendance.get("userId")) != str(student_id):
                continue
            name = str(attendance.get("userName") or "").strip()
            if name:
                self._detected_names[student_id] = name.split()[0]
                return

    async def async_rebuild_from_last_fetch(self) -> None:
        """Re-apply dashboard changes to the last fetched data and push it out, without calling Schoolbox."""
        if not self.data or not self._last_raw:
            return
        now = dates.get_offset_time()
        students = {sid: self._build_student_data(sid, raw, now) for sid, raw in self._last_raw.items()}
        # Update the entities without async_set_updated_data, which would reschedule the next
        # Schoolbox poll (so every save would push it back) and, during an outage, mark the
        # stale data as a successful update
        self.data = dataclasses.replace(self.data, students=students)
        self.async_update_listeners()

    def _check_token_expiry(self) -> None:
        """Raise a repair issue when the token expires within the warning period."""
        if self.token_expires is None:
            return
        remaining = self.token_expires - datetime.now(timezone.utc)
        if remaining <= timedelta(days=TOKEN_EXPIRY_WARNING_DAYS):
            self._create_issue(
                ISSUE_TOKEN_EXPIRING,
                severity=ir.IssueSeverity.WARNING,
                translation_placeholders={
                    "expires": self.token_expires.date().isoformat(),
                    "days": str(max(0, remaining.days)),
                },
            )
        else:
            self._dismiss_issue(ISSUE_TOKEN_EXPIRING)

    def _create_issue(
        self,
        key: str,
        severity: ir.IssueSeverity = ir.IssueSeverity.ERROR,
        translation_placeholders: dict[str, str] | None = None,
        student_id: str | None = None,
    ) -> None:
        """Create or update this entry's issue (``key`` is also its translation key)."""
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id(key, self._entry_id, student_id),
            is_fixable=False,
            severity=severity,
            translation_key=key,
            translation_placeholders=translation_placeholders or {},
        )

    def _dismiss_issue(self, key: str, student_id: str | None = None) -> None:
        """Dismiss this entry's issue."""
        ir.async_delete_issue(self.hass, DOMAIN, issue_id(key, self._entry_id, student_id))

    def _handle_update_success(self, update_time: str) -> None:
        """Reset failure counters and dismiss issues after a successful update."""
        self.consecutive_failures = 0
        self.consecutive_data_errors = 0
        self.statistics["successful_updates"] += 1
        self.statistics["last_success_time"] = update_time
        for issue_id in _ISSUES:
            self._dismiss_issue(issue_id)

    def _track_failure(self, error_type: str) -> None:
        """Track update failure statistics."""
        self.statistics["failed_updates"] += 1
        self.statistics["last_failure_time"] = datetime.now(timezone.utc).isoformat()
        counts = self.statistics["error_counts"]
        counts[error_type] = counts.get(error_type, 0) + 1


class _StudentNotAccessible(Exception):
    """The token can't see a student's calendar."""

    def __init__(self, student_id: str, message: str) -> None:
        super().__init__(message)
        self.student_id = student_id


def _unique_tasks(tasks: list[Task]) -> list[Task]:
    """Drop repeated due work (the same task can appear once per class it was set for)."""
    seen: set[str] = set()
    unique = []
    for task in tasks:
        if task.id not in seen:
            seen.add(task.id)
            unique.append(task)
    return unique


def _event_sort_key(event: SchoolEvent) -> tuple[str, str]:
    start = event.start.isoformat() if isinstance(event.start, datetime) else f"{event.start.isoformat()}T00:00"
    return (start[:16], event.title)
