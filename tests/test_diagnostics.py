"""Test the Schoolbox diagnostics: useful counts, and nothing private."""

import json
from datetime import date, datetime, timezone
from types import MappingProxyType
from unittest.mock import AsyncMock

import pytest
from conftest import (
    TEST_TOKEN,
    create_config_entry_with_version_compat,
    make_data,
    make_jwt,
    make_lesson,
    make_student,
    make_task,
)
from homeassistant.core import HomeAssistant

from custom_components.schoolbox.const import DOMAIN
from custom_components.schoolbox.coordinator import SchoolboxUpdateCoordinator
from custom_components.schoolbox.diagnostics import REDACTED, async_get_config_entry_diagnostics

TODAY = date(2027, 2, 17)


def _coordinator(hass, token=TEST_TOKEN):
    coordinator = SchoolboxUpdateCoordinator(
        hass=hass, api=AsyncMock(), student_ids=["test-student-123", "test-student-456"], token=token
    )
    coordinator.last_update_success = True
    coordinator.statistics["total_updates"] = 3
    return coordinator


@pytest.mark.asyncio
async def test_diagnostics(hass: HomeAssistant, mock_config_entry):
    """Diagnostics give counts, with anything identifying the students or their school redacted."""
    coordinator = _coordinator(hass, token=make_jwt({"exp": 1798761600}))
    coordinator.data = make_data(
        make_student(
            "test-student-123",
            name="Alex",
            today=TODAY,
            lessons=[make_lesson(datetime(2027, 2, 17, 9, tzinfo=timezone.utc))],
            tasks=[make_task("1", due=date(2027, 2, 10)), make_task("2", due=date(2027, 2, 20))],
        ),
        make_student("test-student-456", name="Sam", today=TODAY),
        last_updated=datetime(2027, 2, 17, 8, tzinfo=timezone.utc),
    )
    hass.data[DOMAIN] = {mock_config_entry.entry_id: coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert result["entry"]["title"] == REDACTED
    assert result["entry"]["data"] == {
        "url": REDACTED,
        "school_name": REDACTED,
        "token": REDACTED,
        "student_ids": REDACTED,
        "student_names": REDACTED,
    }
    assert result["entry"]["options"] == {}
    assert result["coordinator"]["last_update_success"] is True
    assert result["coordinator"]["statistics"]["total_updates"] == 3
    assert result["coordinator"]["token_expires"] == "2027-01-01T00:00:00+00:00"
    assert result["data_summary"] == {
        "students_count": 2,
        "last_updated": "2027-02-17T08:00:00+00:00",
        "students": {
            "student_1": {"lessons": 1, "tasks": 2, "overdue": 1, "events": 0},
            "student_2": {"lessons": 0, "tasks": 0, "overdue": 0, "events": 0},
        },
    }
    text = json.dumps(result)
    for secret in (TEST_TOKEN, "Alex", "Sam", "test-student-123", "test-student-456", "Test School", "school.example"):
        assert secret not in text


@pytest.mark.asyncio
async def test_diagnostics_title_with_students_names(hass: HomeAssistant, mock_config_entry):
    """A sibling's entry has the students' names in its title, and that is redacted too."""
    entry = create_config_entry_with_version_compat(
        version=1,
        minor_version=1,
        domain=DOMAIN,
        title="Test School (Alex, Sam)",
        data=dict(mock_config_entry.data),
        options={},
        entry_id="sibling-entry-id",
        unique_id="school.example.edu.au/test-student-789",
        source="user",
        discovery_keys=MappingProxyType({}),
    )
    coordinator = _coordinator(hass)
    coordinator.data = None
    hass.data[DOMAIN] = {entry.entry_id: coordinator}

    result = await async_get_config_entry_diagnostics(hass, entry)

    text = json.dumps(result)
    for secret in ("Alex", "Sam", "Test School"):
        assert secret not in text


@pytest.mark.asyncio
async def test_diagnostics_before_first_update(hass: HomeAssistant, mock_config_entry):
    coordinator = _coordinator(hass)
    coordinator.data = None
    hass.data[DOMAIN] = {mock_config_entry.entry_id: coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert result["coordinator"]["token_expires"] is None
    assert result["data_summary"] == {"students_count": 0, "last_updated": None, "students": {}}
