"""The Schoolbox integration."""

import logging
from datetime import datetime

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import aiohttp_client
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_change

from .api import SchoolboxAPIClient
from .const import CONF_TASK_LOOKAHEAD_DAYS, CONF_TOKEN, CONF_URL, DEFAULT_TASK_LOOKAHEAD_DAYS, DOMAIN
from .coordinator import SchoolboxUpdateCoordinator, async_delete_entry_issues
from .entry_config import entry_option, student_ids, student_names
from .frontend import async_register_frontend
from .services import async_setup_services, async_unload_services
from .task_changes import TaskChangeStore
from .websocket_api import async_register_websocket_api

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.CALENDAR, Platform.SENSOR, Platform.TODO]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Schoolbox from a config entry."""
    _LOGGER.debug("Setting up Schoolbox integration for %s", entry.title)

    api = SchoolboxAPIClient(
        session=aiohttp_client.async_get_clientsession(hass),
        url=entry.data[CONF_URL],
        token=entry.data[CONF_TOKEN],
    )

    # Due date changes made on the dashboard (kept in Home Assistant, not Schoolbox)
    change_store = TaskChangeStore(hass, entry.entry_id)
    await change_store.async_load()
    configured = student_ids(entry)
    if change_store.forget_students_except(configured):
        change_store.async_save_delayed()
    _remove_entities_of_removed_students(hass, entry, configured)

    coordinator = SchoolboxUpdateCoordinator(
        hass=hass,
        api=api,
        config_entry=entry,
        student_ids=configured,
        student_names=student_names(entry),
        task_lookahead_days=entry_option(entry, CONF_TASK_LOOKAHEAD_DAYS, DEFAULT_TASK_LOOKAHEAD_DAYS),
        change_store=change_store,
        token=entry.data[CONF_TOKEN],
    )

    # The first fetch also checks the token: a rejected token starts reauthentication
    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryAuthFailed, ConfigEntryNotReady:
        raise
    except Exception as err:
        _LOGGER.error("Failed to fetch initial data from Schoolbox: %s", err)
        raise ConfigEntryNotReady(f"Failed to fetch initial data: {err}") from err

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    async_setup_services(hass)
    async_register_websocket_api(hass)
    await async_register_frontend(hass)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    @callback
    def _new_day(_now: datetime) -> None:
        # Overdue, due today and upcoming are relative to today, so re-bucket at midnight
        # rather than waiting for the next poll
        entry.async_create_background_task(hass, coordinator.async_rebuild_from_last_fetch(), "schoolbox new day")

    entry.async_on_unload(async_track_time_change(hass, _new_day, hour=0, minute=0, second=1))

    _LOGGER.info("Schoolbox integration setup completed for %s", entry.title)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    _LOGGER.debug("Unloading Schoolbox integration for %s", entry.title)

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        coordinator = hass.data[DOMAIN].pop(entry.entry_id)

        if coordinator:
            try:
                await coordinator.async_shutdown()
            except Exception as err:  # pylint: disable=broad-except
                _LOGGER.warning("Error shutting down coordinator: %s", err)

        # Then write any pending task change save (and stop saving) before a reload or removal
        if coordinator and getattr(coordinator, "change_store", None) is not None:
            await coordinator.change_store.async_flush()

        if not hass.data[DOMAIN]:
            hass.data.pop(DOMAIN)
            async_unload_services(hass)

        # The entry's issues only matter while it's loaded; a reload raises them again
        async_delete_entry_issues(hass, entry.entry_id)

    _LOGGER.info("Schoolbox integration unloaded for %s", entry.title)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the entry's saved task changes and issues when it's removed."""
    await TaskChangeStore(hass, entry.entry_id).async_remove()
    async_delete_entry_issues(hass, entry.entry_id)


def _remove_entities_of_removed_students(hass: HomeAssistant, entry: ConfigEntry, configured: list[str]) -> None:
    """Remove the entities of students taken out of the entry (by reconfiguring).

    Every entity's unique ID ends in "_<student id>".
    """
    registry = er.async_get(hass)
    keep = set(configured)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.unique_id.rsplit("_", 1)[-1] not in keep:
            _LOGGER.debug("Removing %s: its student is no longer configured", entity.entity_id)
            registry.async_remove(entity.entity_id)
