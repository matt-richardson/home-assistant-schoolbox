"""Test setting up, unloading and removing the Schoolbox integration."""

from contextlib import contextmanager
from types import MappingProxyType
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from conftest import TEST_TOKEN, create_config_entry_with_version_compat
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from custom_components.schoolbox import (
    _remove_entities_of_removed_students,
    async_remove_entry,
    async_setup_entry,
    async_unload_entry,
)
from custom_components.schoolbox.const import DOMAIN


@pytest.fixture(autouse=True)
def mock_register_frontend():
    """Setup tests run without an HTTP server; card serving is covered in test_frontend.py."""
    with patch("custom_components.schoolbox.async_register_frontend", new=AsyncMock()) as register:
        yield register


@contextmanager
def _setup_patches(hass, coordinator=None):
    """Patch the API client, coordinator, store and platform forwarding for setup."""
    with (
        patch("custom_components.schoolbox.SchoolboxAPIClient") as api_class,
        patch("custom_components.schoolbox.SchoolboxUpdateCoordinator") as coordinator_class,
        patch("custom_components.schoolbox.TaskChangeStore") as store_class,
        patch("custom_components.schoolbox.aiohttp_client.async_get_clientsession") as get_session,
        patch.object(hass.config_entries, "async_forward_entry_setups", return_value=True) as forward,
        patch("custom_components.schoolbox._remove_entities_of_removed_students") as remove_entities,
        patch("custom_components.schoolbox.async_track_time_change") as track_time,
    ):
        coordinator_class.return_value = coordinator or AsyncMock()
        store_class.return_value.async_load = AsyncMock()
        yield {
            "api_class": api_class,
            "coordinator_class": coordinator_class,
            "store_class": store_class,
            "session": get_session.return_value,
            "forward": forward,
            "remove_entities": remove_entities,
            "track_time": track_time,
        }


@pytest.mark.asyncio
async def test_setup_entry(hass: HomeAssistant, mock_config_entry: ConfigEntry) -> None:
    """Setup builds the client and coordinator from the entry, fetches, and forwards the platforms."""
    with _setup_patches(hass) as mocks:
        assert await async_setup_entry(hass, mock_config_entry) is True

    mocks["api_class"].assert_called_once_with(
        session=mocks["session"], url="https://school.example.edu.au", token=TEST_TOKEN
    )
    kwargs = mocks["coordinator_class"].call_args.kwargs
    assert kwargs["api"] is mocks["api_class"].return_value
    assert kwargs["student_ids"] == ["test-student-123", "test-student-456"]
    assert kwargs["student_names"] == {"test-student-123": "Alex", "test-student-456": ""}
    assert kwargs["task_lookahead_days"] == 7
    assert kwargs["token"] == TEST_TOKEN
    assert kwargs["change_store"] is mocks["store_class"].return_value
    mocks["store_class"].assert_called_once_with(hass, mock_config_entry.entry_id)
    mocks["store_class"].return_value.async_load.assert_awaited_once()
    mocks["coordinator_class"].return_value.async_config_entry_first_refresh.assert_awaited_once()
    assert hass.data[DOMAIN][mock_config_entry.entry_id] is mocks["coordinator_class"].return_value
    mocks["forward"].assert_awaited_once()


@pytest.mark.asyncio
async def test_setup_uses_lookahead_option(hass: HomeAssistant, mock_config_entry: ConfigEntry) -> None:
    """The lookahead set in the options wins over the one saved at setup."""
    entry = create_config_entry_with_version_compat(
        version=1,
        minor_version=1,
        domain=DOMAIN,
        title=mock_config_entry.title,
        data=dict(mock_config_entry.data),
        options={"task_lookahead_days": 14},
        entry_id="with-options",
        unique_id="with-options",
        source="user",
        discovery_keys=MappingProxyType({}),
    )
    with _setup_patches(hass) as mocks:
        await async_setup_entry(hass, entry)
    assert mocks["coordinator_class"].call_args.kwargs["task_lookahead_days"] == 14


@pytest.mark.parametrize("error", [ConfigEntryAuthFailed("token"), ConfigEntryNotReady("later")])
@pytest.mark.asyncio
async def test_setup_passes_on_auth_and_not_ready(hass: HomeAssistant, mock_config_entry: ConfigEntry, error) -> None:
    """A rejected token starts reauthentication; a fetch that should be retried retries."""
    coordinator = AsyncMock()
    coordinator.async_config_entry_first_refresh.side_effect = error
    with _setup_patches(hass, coordinator), pytest.raises(type(error)):
        await async_setup_entry(hass, mock_config_entry)
    assert mock_config_entry.entry_id not in hass.data.get(DOMAIN, {})


@pytest.mark.asyncio
async def test_setup_other_errors_retry(hass: HomeAssistant, mock_config_entry: ConfigEntry) -> None:
    coordinator = AsyncMock()
    coordinator.async_config_entry_first_refresh.side_effect = RuntimeError("boom")
    with _setup_patches(hass, coordinator), pytest.raises(ConfigEntryNotReady, match="boom"):
        await async_setup_entry(hass, mock_config_entry)


@pytest.mark.asyncio
async def test_setup_registers_services_and_last_unload_removes_them(
    hass: HomeAssistant, mock_config_entry: ConfigEntry
) -> None:
    """The due date services exist while an entry is loaded and go when the last one unloads."""
    with _setup_patches(hass):
        await async_setup_entry(hass, mock_config_entry)

    assert hass.services.has_service(DOMAIN, "set_task_due_date")
    assert hass.services.has_service(DOMAIN, "clear_task_due_date")

    with patch.object(hass.config_entries, "async_unload_platforms", return_value=True):
        assert await async_unload_entry(hass, mock_config_entry) is True

    assert not hass.services.has_service(DOMAIN, "set_task_due_date")
    assert DOMAIN not in hass.data


@pytest.mark.asyncio
async def test_setup_registers_frontend(
    hass: HomeAssistant, mock_config_entry: ConfigEntry, mock_register_frontend: AsyncMock
) -> None:
    with _setup_patches(hass):
        await async_setup_entry(hass, mock_config_entry)
    mock_register_frontend.assert_awaited_once_with(hass)


@pytest.mark.asyncio
async def test_unload_failure_keeps_coordinator(hass: HomeAssistant, mock_config_entry: ConfigEntry) -> None:
    coordinator = AsyncMock()
    hass.data.setdefault(DOMAIN, {})[mock_config_entry.entry_id] = coordinator
    with patch.object(hass.config_entries, "async_unload_platforms", return_value=False):
        assert await async_unload_entry(hass, mock_config_entry) is False
    assert hass.data[DOMAIN][mock_config_entry.entry_id] is coordinator
    coordinator.async_shutdown.assert_not_awaited()


@pytest.mark.asyncio
async def test_unload_keeps_services_while_other_entries_loaded(
    hass: HomeAssistant, mock_config_entry: ConfigEntry
) -> None:
    hass.data.setdefault(DOMAIN, {})[mock_config_entry.entry_id] = AsyncMock()
    hass.data[DOMAIN]["other"] = AsyncMock()
    with (
        patch.object(hass.config_entries, "async_unload_platforms", return_value=True),
        patch("custom_components.schoolbox.async_unload_services") as unload_services,
    ):
        await async_unload_entry(hass, mock_config_entry)
    unload_services.assert_not_called()
    assert list(hass.data[DOMAIN]) == ["other"]


@pytest.mark.asyncio
async def test_unload_survives_shutdown_error(hass: HomeAssistant, mock_config_entry: ConfigEntry) -> None:
    coordinator = AsyncMock()
    coordinator.async_shutdown.side_effect = RuntimeError("stuck")
    hass.data.setdefault(DOMAIN, {})[mock_config_entry.entry_id] = coordinator
    with patch.object(hass.config_entries, "async_unload_platforms", return_value=True):
        assert await async_unload_entry(hass, mock_config_entry) is True
    coordinator.change_store.async_flush.assert_awaited_once()


@pytest.mark.asyncio
async def test_unload_stops_coordinator_before_flushing(hass: HomeAssistant, mock_config_entry: ConfigEntry) -> None:
    """The coordinator is shut down before the final save, so no poll can save after it."""
    calls = []
    coordinator = AsyncMock()
    coordinator.async_shutdown = AsyncMock(side_effect=lambda: calls.append("shutdown"))
    coordinator.change_store.async_flush = AsyncMock(side_effect=lambda: calls.append("flush"))
    hass.data.setdefault(DOMAIN, {})[mock_config_entry.entry_id] = coordinator

    with patch.object(hass.config_entries, "async_unload_platforms", return_value=True):
        await async_unload_entry(hass, mock_config_entry)

    assert calls == ["shutdown", "flush"]


@pytest.mark.asyncio
async def test_remove_entry_removes_store(hass: HomeAssistant, mock_config_entry: ConfigEntry) -> None:
    """Removing the config entry deletes its saved task changes."""
    with patch("custom_components.schoolbox.TaskChangeStore") as store_class:
        store_class.return_value.async_remove = AsyncMock()
        await async_remove_entry(hass, mock_config_entry)

    store_class.assert_called_once_with(hass, mock_config_entry.entry_id)
    store_class.return_value.async_remove.assert_awaited_once()


@pytest.mark.asyncio
async def test_remove_entry_deletes_issues(hass: HomeAssistant, mock_config_entry: ConfigEntry) -> None:
    with (
        patch("custom_components.schoolbox.TaskChangeStore") as store_class,
        patch("custom_components.schoolbox.async_delete_entry_issues") as delete_issues,
    ):
        store_class.return_value.async_remove = AsyncMock()
        await async_remove_entry(hass, mock_config_entry)
    delete_issues.assert_called_once_with(hass, mock_config_entry.entry_id)


@pytest.mark.asyncio
async def test_setup_cleans_up_removed_students_and_tracks_midnight(
    hass: HomeAssistant, mock_config_entry: ConfigEntry
) -> None:
    """Setup drops removed students' saved changes and entities, and re-buckets tasks at midnight.

    Options changes reload through the options flow, so there's no update listener (which
    would reload a second time after reauth and reconfigure).
    """
    coordinator = AsyncMock()
    with _setup_patches(hass, coordinator) as mocks:
        store = mocks["store_class"].return_value
        store.forget_students_except.return_value = True
        assert await async_setup_entry(hass, mock_config_entry) is True

    configured = ["test-student-123", "test-student-456"]
    store.forget_students_except.assert_called_once_with(configured)
    store.async_save_delayed.assert_called_once()
    mocks["remove_entities"].assert_called_once_with(hass, mock_config_entry, configured)
    assert not mock_config_entry.update_listeners
    assert mocks["coordinator_class"].call_args.kwargs["config_entry"] is mock_config_entry

    track = mocks["track_time"]
    assert track.call_args.kwargs == {"hour": 0, "minute": 0, "second": 1}
    new_day = track.call_args.args[1]
    with patch.object(mock_config_entry, "async_create_background_task") as background:
        new_day(None)
    background.assert_called_once()
    background.call_args.args[1].close()
    coordinator.async_rebuild_from_last_fetch.assert_called_once()


def test_remove_entities_of_removed_students(hass: HomeAssistant, mock_config_entry: ConfigEntry) -> None:
    """Entities whose unique ID ends in a student no longer configured are removed."""
    entries = [
        MagicMock(entity_id="sensor.a", unique_id="test-entry-id_upcoming_tasks_4021"),
        MagicMock(entity_id="calendar.b", unique_id="test-entry-id_calendar_1002"),
        MagicMock(entity_id="todo.c", unique_id="test-entry-id_todo_1002"),
    ]
    registry = MagicMock()
    with (
        patch("custom_components.schoolbox.er.async_get", return_value=registry),
        patch("custom_components.schoolbox.er.async_entries_for_config_entry", return_value=entries),
    ):
        _remove_entities_of_removed_students(hass, mock_config_entry, ["1002"])
    registry.async_remove.assert_called_once_with("sensor.a")
