"""Find which student a Schoolbox tasks list (todo entity) belongs to.

Used by the services and the cards' websocket command, which are both given the
student's todo entity.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN

if TYPE_CHECKING:
    from .coordinator import SchoolboxUpdateCoordinator

# Schoolbox todo entities have unique ids "<config entry id>_todo_<student id>"
TODO_UNIQUE_ID_MARKER = "_todo_"


def schoolbox_todo_student(hass: HomeAssistant, entity_id: str) -> tuple[str, str] | None:
    """Return (config_entry_id, student_id) if this is a Schoolbox tasks list, loaded or not."""
    entry = er.async_get(hass).async_get(entity_id)
    if entry is None or entry.platform != DOMAIN or entry.domain != "todo" or entry.config_entry_id is None:
        return None
    unique_id = entry.unique_id or ""
    if TODO_UNIQUE_ID_MARKER not in unique_id:
        return None
    return entry.config_entry_id, unique_id.split(TODO_UNIQUE_ID_MARKER, 1)[1]


def resolve_student(hass: HomeAssistant, entity_id: str) -> tuple[SchoolboxUpdateCoordinator, str] | None:
    """Return (coordinator, student_id) for a loaded Schoolbox tasks list, or None."""
    found = schoolbox_todo_student(hass, entity_id)
    if found is None:
        return None
    entry_id, student_id = found
    coordinator = hass.data.get(DOMAIN, {}).get(entry_id)
    if coordinator is None or getattr(coordinator, "change_store", None) is None:
        return None
    return coordinator, student_id
