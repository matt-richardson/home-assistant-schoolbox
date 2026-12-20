"""Tests for finding which student a Schoolbox tasks list belongs to."""

from unittest.mock import MagicMock, patch

import pytest

from custom_components.schoolbox.const import DOMAIN
from custom_components.schoolbox.student_lookup import resolve_student, schoolbox_todo_student

ENTITY = "todo.example_school_tasks_alex"
CHILD = "student-guid-1"
ENTRY = "entry-1"


@pytest.fixture
def fake_hass():
    """A hass whose entity registry knows a few entities, with the Schoolbox entry loaded."""
    entries = {
        ENTITY: MagicMock(platform=DOMAIN, domain="todo", config_entry_id=ENTRY, unique_id=f"{ENTRY}_todo_{CHILD}"),
        "sensor.other": MagicMock(platform="other", domain="sensor", config_entry_id="x", unique_id="y"),
        "todo.weird": MagicMock(platform=DOMAIN, domain="todo", config_entry_id=ENTRY, unique_id="no-marker"),
        "todo.no_entry": MagicMock(platform=DOMAIN, domain="todo", config_entry_id=None, unique_id=f"x_todo_{CHILD}"),
    }
    registry = MagicMock()
    registry.async_get.side_effect = entries.get
    hass = MagicMock()
    hass.data = {DOMAIN: {ENTRY: MagicMock(change_store=MagicMock())}}
    with patch("custom_components.schoolbox.student_lookup.er.async_get", return_value=registry):
        yield hass


def test_schoolbox_todo_student(fake_hass):
    """A Schoolbox tasks list maps to its config entry and student, whether or not the entry is loaded."""
    assert schoolbox_todo_student(fake_hass, ENTITY) == (ENTRY, CHILD)
    fake_hass.data[DOMAIN].clear()
    assert schoolbox_todo_student(fake_hass, ENTITY) == (ENTRY, CHILD)


@pytest.mark.parametrize("entity_id", ["todo.missing", "sensor.other", "todo.weird", "todo.no_entry"])
def test_schoolbox_todo_student_rejects_other_entities(fake_hass, entity_id):
    """Anything that isn't a Schoolbox tasks list isn't matched."""
    assert schoolbox_todo_student(fake_hass, entity_id) is None


def test_resolve_student(fake_hass):
    """A loaded Schoolbox tasks list resolves to its coordinator and student."""
    coordinator = fake_hass.data[DOMAIN][ENTRY]
    assert resolve_student(fake_hass, ENTITY) == (coordinator, CHILD)
    assert resolve_student(fake_hass, "sensor.other") is None


def test_resolve_student_needs_loaded_entry(fake_hass):
    """Before the entry is loaded (or without a change store) there's nothing to resolve to."""
    fake_hass.data[DOMAIN][ENTRY].change_store = None
    assert resolve_student(fake_hass, ENTITY) is None
    fake_hass.data[DOMAIN].clear()
    assert resolve_student(fake_hass, ENTITY) is None
