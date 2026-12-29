"""Diagnostics support for Schoolbox."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .coordinator import SchoolboxUpdateCoordinator

REDACTED = "**REDACTED**"


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    """Return diagnostics for a config entry, with nothing that identifies the students or their school.

    Diagnostics files get attached to public issues, so the title (which can hold the students' names), the site,
    the school's name, the token and the students' IDs and names are all redacted, and the per-student summary is
    keyed student_1, student_2 and so on rather than by Schoolbox user ID.
    """
    coordinator: SchoolboxUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    data = coordinator.data

    students_summary = {}
    if data is not None:
        for number, student in enumerate(data.students.values(), start=1):
            students_summary[f"student_{number}"] = {
                "lessons": len(student.lessons),
                "tasks": len(student.tasks),
                "overdue": len(student.overdue),
                "events": len(student.events),
            }

    return {
        "entry": {
            "title": REDACTED,
            "data": {
                "url": REDACTED,
                "school_name": REDACTED,
                "token": REDACTED,
                "student_ids": REDACTED,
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
