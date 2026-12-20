"""Diagnostics support for Schoolbox."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_SCHOOL_NAME, CONF_URL, DOMAIN
from .coordinator import SchoolboxUpdateCoordinator
from .entry_config import student_ids

REDACTED = "**REDACTED**"


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    """Return diagnostics for a config entry, without the token or students' names."""
    coordinator: SchoolboxUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    data = coordinator.data

    students_summary = {}
    if data is not None:
        for student_id, student in data.students.items():
            students_summary[student_id] = {
                "lessons": len(student.lessons),
                "tasks": len(student.tasks),
                "overdue": len(student.overdue),
                "events": len(student.events),
            }

    return {
        "entry": {
            "title": entry.title,
            "data": {
                CONF_URL: entry.data.get(CONF_URL),
                CONF_SCHOOL_NAME: entry.data.get(CONF_SCHOOL_NAME),
                "token": REDACTED,
                "student_ids": student_ids(entry),
                "student_names": REDACTED,
            },
            "options": dict(entry.options),
        },
        "coordinator": {
            "last_update_success": coordinator.last_update_success,
            "statistics": coordinator.statistics,
            "token_expires": coordinator.token_expires.isoformat() if coordinator.token_expires else None,
        },
        "data_summary": {
            "students_count": len(data.students) if data is not None else 0,
            "last_updated": data.last_updated.isoformat() if data is not None else None,
            "students": students_summary,
        },
    }
