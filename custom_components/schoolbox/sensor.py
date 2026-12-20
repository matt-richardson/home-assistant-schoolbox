"""Sensor platform for Schoolbox integration."""

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.util import dt as dt_util

from . import dates
from .const import (
    CONF_SHOW_CLASS_TIMES,
    DEFAULT_SHOW_CLASS_TIMES,
    DOMAIN,
    SENSOR_CURRENT_CLASS,
    SENSOR_NEXT_CLASS,
    SENSOR_OVERDUE_TASKS,
    SENSOR_TASKS_DUE_TODAY,
    SENSOR_TYPES,
    SENSOR_UPCOMING_TASKS,
)
from .coordinator import SchoolboxUpdateCoordinator
from .entity import SchoolboxBaseEntity
from .entry_config import entry_option, student_ids
from .models import UNKNOWN_SUBJECT, Lesson, StudentData, Task


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Schoolbox sensor platform."""
    coordinator: SchoolboxUpdateCoordinator = hass.data[DOMAIN][config_entry.entry_id]

    # Create sensors for each student and each sensor type
    entities: List[SensorEntity] = []

    for student_id in student_ids(config_entry):
        for sensor_type in SENSOR_TYPES:
            entities.append(
                SchoolboxSensor(
                    coordinator=coordinator,
                    config_entry=config_entry,
                    sensor_type=sensor_type,
                    student_id=student_id,
                )
            )

    async_add_entities(entities)


def _change_attributes(task: Task) -> Dict[str, Any]:
    """Return a task's dashboard due date change fields for entity attributes (no history)."""
    return {
        "schoolbox_due_date": task.schoolbox_due.isoformat() if task.schoolbox_due else None,
        "due_date_changed": task.due_date_changed,
        "due_date_change_reason": task.change_reason,
    }


def _description(task: Task) -> str | None:
    """Return a task's description, cut to 100 characters."""
    if task.description and len(task.description) > 100:
        return task.description[:100] + "..."
    return task.description


class SchoolboxSensor(SchoolboxBaseEntity, SensorEntity):
    """Base Schoolbox sensor."""

    def __init__(
        self,
        coordinator: SchoolboxUpdateCoordinator,
        config_entry: ConfigEntry,
        sensor_type: str,
        student_id: str,
    ) -> None:
        """Initialize the sensor."""
        sensor_config = SENSOR_TYPES[sensor_type]
        base_name = sensor_config["name"]

        super().__init__(coordinator, config_entry, student_id, base_name)

        self._config_entry = config_entry
        self._sensor_type = sensor_type
        self._unsub_boundary: CALLBACK_TYPE | None = None

        # Generate unique entity ID
        self._attr_unique_id = f"{config_entry.entry_id}_{sensor_type}_{student_id}"

        # Set entity properties
        self._attr_icon = sensor_config["icon"]
        self._attr_native_unit_of_measurement = sensor_config["unit"]

        # Only set device_class if it's not None and cast to proper type
        device_class = sensor_config.get("device_class")
        if device_class is not None:
            if isinstance(device_class, str):
                try:
                    self._attr_device_class = SensorDeviceClass(device_class)
                except ValueError:
                    pass
            else:
                self._attr_device_class = device_class

    async def async_added_to_hass(self) -> None:
        """Start following lesson changes, for the class sensors."""
        await super().async_added_to_hass()
        if self._sensor_type in _CLASS_SENSORS:
            self.async_on_remove(self._cancel_boundary)
            self._schedule_boundary()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Write the new state, and re-plan the next lesson change from the new timetable."""
        super()._handle_coordinator_update()
        if self._sensor_type in _CLASS_SENSORS:
            self._schedule_boundary()

    @callback
    def _schedule_boundary(self) -> None:
        """Update the class sensors when the next lesson starts or the current one ends.

        Without this they'd only change on the next poll, up to 15 minutes late.
        """
        self._cancel_boundary()
        student = self._student
        if student is None:
            return
        now = dates.get_offset_time()
        boundary = _next_lesson_boundary(student.lessons, now)
        if boundary is None:
            return
        # The timetable is in "offset" time (see dates.py); the timer runs on real time
        real_point = dt_util.now() + (boundary - now) + timedelta(seconds=1)
        self._unsub_boundary = async_track_point_in_time(self.hass, self._boundary_reached, real_point)

    @callback
    def _boundary_reached(self, _now: datetime) -> None:
        self._unsub_boundary = None
        self.async_write_ha_state()
        self._schedule_boundary()

    @callback
    def _cancel_boundary(self) -> None:
        if self._unsub_boundary is not None:
            self._unsub_boundary()
            self._unsub_boundary = None

    @property
    def native_value(self) -> Optional[str | int]:
        """Return the state of the sensor."""
        student = self._student
        if student is None:
            return None

        return self._calculate_sensor_value(student)

    def _calculate_sensor_value(self, student: StudentData) -> Optional[str | int]:
        """Calculate the sensor value based on sensor type."""
        if self._sensor_type == SENSOR_UPCOMING_TASKS:
            return len(student.upcoming)
        if self._sensor_type == SENSOR_TASKS_DUE_TODAY:
            return len(student.due_today)
        if self._sensor_type == SENSOR_OVERDUE_TASKS:
            return len(student.overdue)
        if self._sensor_type == SENSOR_CURRENT_CLASS:
            return self._get_current_class(student)
        if self._sensor_type == SENSOR_NEXT_CLASS:
            return self._get_next_class(student)
        return None

    @property
    def extra_state_attributes(self) -> Dict[str, Any]:
        """Return additional state attributes."""
        student = self._student
        if student is None:
            # Unavailable, so Home Assistant doesn't show attributes
            return {}

        attributes = {
            "last_updated": self.coordinator.data.last_updated,
            "student_id": self._student_id,
        }

        if self._sensor_type == SENSOR_UPCOMING_TASKS:
            attributes.update(self._get_upcoming_tasks_attributes(student))
        elif self._sensor_type == SENSOR_TASKS_DUE_TODAY:
            attributes.update(self._get_tasks_due_today_attributes(student))
        elif self._sensor_type == SENSOR_OVERDUE_TASKS:
            attributes.update(self._get_overdue_tasks_attributes(student))
        elif self._sensor_type == SENSOR_CURRENT_CLASS:
            attributes.update(self._get_current_class_attributes(student))
        elif self._sensor_type == SENSOR_NEXT_CLASS:
            attributes.update(self._get_next_class_attributes(student))

        return attributes

    def _get_upcoming_tasks_attributes(self, student: StudentData) -> Dict[str, Any]:
        """Get attributes for upcoming tasks sensor."""
        overdue_tasks = student.overdue
        now = dates.get_offset_time()

        return {
            "tasks": [
                {
                    "title": task.title,
                    "subject": UNKNOWN_SUBJECT if task.subject is None else task.subject,
                    **_change_attributes(task),
                    "due_date": dates.local_midnight(task.due).isoformat() if task.due else None,
                    "due_date_formatted": (task.due.strftime("%A, %d %B %Y") if task.due else None),
                    "days_until_due": ((task.due - now.date()).days if task.due else None),
                    "setter": task.setter,
                }
                for task in student.upcoming
            ],
            "overdue_count": len(overdue_tasks),
            "overdue_tasks": [
                {
                    "title": task.title,
                    "subject": UNKNOWN_SUBJECT if task.subject is None else task.subject,
                    **_change_attributes(task),
                    "due_date_formatted": (task.due.strftime("%A, %d %B %Y") if task.due else None),
                    "days_overdue": ((now.date() - task.due).days if task.due else 0),
                }
                for task in overdue_tasks
            ],
        }

    def _get_tasks_due_today_attributes(self, student: StudentData) -> Dict[str, Any]:
        """Get attributes for tasks due today sensor."""
        return {
            "tasks": [
                {
                    "title": task.title,
                    "subject": UNKNOWN_SUBJECT if task.subject is None else task.subject,
                    **_change_attributes(task),
                    "setter": task.setter,
                    "description": _description(task),
                }
                for task in student.due_today
            ],
        }

    def _get_overdue_tasks_attributes(self, student: StudentData) -> Dict[str, Any]:
        """Get attributes for overdue tasks sensor."""
        now = dates.get_offset_time()

        return {
            "tasks": [
                {
                    "title": task.title,
                    "subject": UNKNOWN_SUBJECT if task.subject is None else task.subject,
                    **_change_attributes(task),
                    "due_date": dates.local_midnight(task.due).isoformat() if task.due else None,
                    "due_date_formatted": (task.due.strftime("%A, %d %B %Y") if task.due else None),
                    "days_overdue": ((now.date() - task.due).days if task.due else 0),
                    "setter": task.setter,
                    "description": _description(task),
                }
                for task in student.overdue
            ],
        }

    def _show_class_times(self) -> bool:
        return bool(entry_option(self._config_entry, CONF_SHOW_CLASS_TIMES, DEFAULT_SHOW_CLASS_TIMES))

    def _get_current_class(self, student: StudentData) -> Optional[str]:
        """Get the current class if one is active, otherwise the string "None"."""
        lesson = _current_lesson(student.lessons, dates.get_offset_time())
        if lesson is None:
            return "None"
        return _format_class(lesson, self._show_class_times())

    def _get_next_class(self, student: StudentData) -> Optional[str]:
        """Get the next class; while in class, only a later class on the same day counts."""
        now = dates.get_offset_time()
        lesson = _next_lesson(student.lessons, now)
        if lesson is None:
            return "None"
        if _current_lesson(student.lessons, now) is not None and not _is_same_day(lesson, now):
            return "None"
        return _format_class(lesson, self._show_class_times())

    @staticmethod
    def _get_current_class_attributes(student: StudentData) -> Dict[str, Any]:
        """Get attributes for current class sensor."""
        now = dates.get_offset_time()
        lesson = _current_lesson(student.lessons, now)
        if lesson is None:
            return {"status": "no_current_class", "current_time": now.isoformat()}

        return {
            "status": "in_class",
            "class_name": lesson.subject,
            "location": lesson.location,
            "start_time": lesson.start.isoformat(),
            "end_time": lesson.end.isoformat(),
            "minutes_remaining": round((lesson.end - now).total_seconds() / 60),
            "description": lesson.description,
            "current_time": now.isoformat(),
        }

    @staticmethod
    def _get_next_class_attributes(student: StudentData) -> Dict[str, Any]:
        """Get attributes for next class sensor."""
        now = dates.get_offset_time()
        lesson = _next_lesson(student.lessons, now)
        if lesson is None:
            return {"status": "no_upcoming_class", "current_time": now.isoformat()}

        is_today = _is_same_day(lesson, now)
        if _current_lesson(student.lessons, now) is not None and not is_today:
            return {
                "status": "last_class_of_day",
                "current_time": now.isoformat(),
                "context": "no_more_classes_today",
            }

        return {
            "status": "class_scheduled",
            "class_name": lesson.subject,
            "location": lesson.location,
            "start_time": lesson.start.isoformat(),
            "end_time": lesson.end.isoformat(),
            "minutes_until": round((lesson.start - now).total_seconds() / 60),
            "description": lesson.description,
            "current_time": now.isoformat(),
            "context": "next_class_today" if is_today else "next_class_future_day",
        }


_CLASS_SENSORS = (SENSOR_CURRENT_CLASS, SENSOR_NEXT_CLASS)


def _next_lesson_boundary(lessons: Sequence[Lesson], now: datetime) -> datetime | None:
    """The next time a lesson starts or ends after now, when the class sensors change."""
    times = [t for lesson in lessons for t in (lesson.start, lesson.end) if t > now]
    return min(times, default=None)


def _current_lesson(lessons: Sequence[Lesson], now: datetime) -> Lesson | None:
    """Return the lesson happening now (lessons are sorted by start)."""
    return next((lesson for lesson in lessons if lesson.start <= now <= lesson.end), None)


def _next_lesson(lessons: Sequence[Lesson], now: datetime) -> Lesson | None:
    """Return the first lesson starting after now (lessons are sorted by start)."""
    return next((lesson for lesson in lessons if lesson.start > now), None)


def _is_same_day(lesson: Lesson, now: datetime) -> bool:
    return lesson.start.astimezone(now.tzinfo).date() == now.date()


def _format_class(lesson: Lesson, show_times: bool) -> str | None:
    """Return the subject, prefixed with local times as "H.MM-H.MM: " if show_times."""
    if not show_times:
        return lesson.subject
    start = dt_util.as_local(lesson.start)
    end = dt_util.as_local(lesson.end)
    return f"{start.hour}.{start.minute:02d}-{end.hour}.{end.minute:02d}: {lesson.subject}"
