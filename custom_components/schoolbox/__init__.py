"""The Schoolbox integration."""

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import aiohttp_client

from .api import SchoolboxAPIClient
from .const import CONF_TASK_LOOKAHEAD_DAYS, CONF_TOKEN, CONF_URL, DEFAULT_TASK_LOOKAHEAD_DAYS, DOMAIN
from .coordinator import SchoolboxUpdateCoordinator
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

    coordinator = SchoolboxUpdateCoordinator(
        hass=hass,
        api=api,
        student_ids=student_ids(entry),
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
    entry.async_on_unload(entry.add_update_listener(async_update_options))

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

    _LOGGER.info("Schoolbox integration unloaded for %s", entry.title)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the entry's saved task changes when it's removed."""
    await TaskChangeStore(hass, entry.entry_id).async_remove()


async def async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload when the options change."""
    _LOGGER.debug("Updating options for Schoolbox integration %s", entry.title)
    await hass.config_entries.async_reload(entry.entry_id)
