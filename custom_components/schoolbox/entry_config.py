"""Read a config entry's students and settings."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry

from .const import CONF_STUDENTS


def students(entry: ConfigEntry) -> list[dict[str, str]]:
    """Return the entry's students as {"id", "name"} dicts, in setup order."""
    return [
        {"id": str(student["id"]), "name": str(student.get("name") or "")}
        for student in entry.data.get(CONF_STUDENTS) or []
        if isinstance(student, dict) and student.get("id") not in (None, "")
    ]


def student_ids(entry: ConfigEntry) -> list[str]:
    """Return the Schoolbox user IDs of the entry's students."""
    return [student["id"] for student in students(entry)]


def student_names(entry: ConfigEntry) -> dict[str, str]:
    """Return each student's display name by ID (empty when none was given)."""
    return {student["id"]: student["name"] for student in students(entry)}


def entry_option(entry: ConfigEntry, key: str, default: Any) -> Any:
    """Return a setting from the entry's options, falling back to its setup data, then the default."""
    return entry.options.get(key, entry.data.get(key, default))
