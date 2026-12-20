"""Test the Schoolbox diagnostics: useful counts, and nothing private."""

import json
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock

import pytest
from conftest import TEST_TOKEN, make_data, make_jwt, make_lesson, make_student, make_task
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
    """Diagnostics give the site, student IDs and counts, with the token and names redacted."""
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

    assert result["entry"]["title"] == "Test School"
    assert result["entry"]["data"] == {
        "url": "https://school.example.edu.au",
        "school_name": "Test School",
        "token": REDACTED,
        "student_ids": ["test-student-123", "test-student-456"],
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
            "test-student-123": {"lessons": 1, "tasks": 2, "overdue": 1, "events": 0},
            "test-student-456": {"lessons": 0, "tasks": 0, "overdue": 0, "events": 0},
        },
    }
    text = json.dumps(result)
    for secret in (TEST_TOKEN, "Alex", "Sam"):
        assert secret not in text


@pytest.mark.asyncio
async def test_diagnostics_before_first_update(hass: HomeAssistant, mock_config_entry):
    coordinator = _coordinator(hass)
    coordinator.data = None
    hass.data[DOMAIN] = {mock_config_entry.entry_id: coordinator}

    result = await async_get_config_entry_diagnostics(hass, mock_config_entry)

    assert result["coordinator"]["token_expires"] is None
    assert result["data_summary"] == {"students_count": 0, "last_updated": None, "students": {}}
