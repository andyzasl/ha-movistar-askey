"""Modern Home Assistant integration for compatible Movistar Askey routers."""

from __future__ import annotations

import logging

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .const import (
    CONF_CONSIDER_HOME,
    CONF_POLL_METHOD,
    CONF_SCAN_INTERVAL,
    CONF_SSH_KEY_FILE,
    CONF_SSH_PASSWORD,
    CONF_SSH_PORT,
    CONF_SSH_USERNAME,
    DEFAULT_CONSIDER_HOME,
    DEFAULT_POLL_METHOD,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SSH_PORT,
    DEFAULT_SSH_USERNAME,
    DOMAIN,
    ISSUE_ROUTER_UNREACHABLE,
    POLL_METHOD_SSH,
)
from .coordinator import MovistarAskeyCoordinator
from .device import ensure_repeater_device, router_device_info
from .migration import migrate_options_v1, migrate_tracker_unique_id_v1
from .router import NODE_REPEATER, MovistarAskeyClient
from .signal import async_sync_signal_sensors, async_track_tracker_changes
from .ssh import MovistarAskeySSHClient

_LOGGER = logging.getLogger(__name__)

PLATFORMS: tuple[Platform, ...] = (
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.DEVICE_TRACKER,
    Platform.EVENT,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TIME,
)

type MovistarAskeyConfigEntry = ConfigEntry[MovistarAskeyCoordinator]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MovistarAskeyConfigEntry,
) -> bool:
    """Set up a Movistar Askey router from a config entry."""
    poll_method = entry.options.get(
        CONF_POLL_METHOD,
        entry.data.get(CONF_POLL_METHOD, DEFAULT_POLL_METHOD),
    )
    if poll_method == POLL_METHOD_SSH:
        client: MovistarAskeyClient | MovistarAskeySSHClient = MovistarAskeySSHClient(
            host=entry.data[CONF_HOST],
            password=entry.options.get(CONF_SSH_PASSWORD)
            or entry.data.get(CONF_SSH_PASSWORD)
            or entry.data[CONF_PASSWORD],
            username=entry.options.get(
                CONF_SSH_USERNAME,
                entry.data.get(CONF_SSH_USERNAME, DEFAULT_SSH_USERNAME),
            ),
            port=int(
                entry.options.get(
                    CONF_SSH_PORT,
                    entry.data.get(CONF_SSH_PORT, DEFAULT_SSH_PORT),
                )
            ),
            key_file=entry.options.get(
                CONF_SSH_KEY_FILE,
                entry.data.get(CONF_SSH_KEY_FILE),
            ),
        )
    else:
        connector = aiohttp.TCPConnector(force_close=True)
        session = aiohttp.ClientSession(connector=connector)
        client = MovistarAskeyClient(
            session=session,
            host=entry.data[CONF_HOST],
            password=entry.data[CONF_PASSWORD],
        )

    coordinator = MovistarAskeyCoordinator(
        hass=hass,
        config_entry=entry,
        client=client,
        scan_interval=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
        consider_home=entry.options.get(CONF_CONSIDER_HOME, DEFAULT_CONSIDER_HOME),
    )

    try:
        await coordinator.async_config_entry_first_refresh()
    except Exception:
        await client.async_close()
        raise

    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    # Register the parent before platform forwarding. Device trackers are added
    # immediately and Home Assistant requires their via_device to already exist.
    summary = coordinator.status.summary
    registry = dr.async_get(hass)
    router_device = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        **router_device_info(
            entry,
            sw_version=summary.firmware if summary else None,
            hw_version=summary.hardware if summary else None,
        ),
    )
    if any(
        device.node == NODE_REPEATER for device in (coordinator.data or {}).values()
    ):
        ensure_repeater_device(registry, entry, router_device.id)
    _async_remove_obsolete_entities(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if async_sync_signal_sensors(hass, entry):
        entry.async_create_task(hass, hass.config_entries.async_reload(entry.entry_id))
    async_track_tracker_changes(hass, entry)
    return True


async def async_migrate_entry(
    hass: HomeAssistant,
    entry: MovistarAskeyConfigEntry,
) -> bool:
    """Migrate entries created by the version 1 integration."""
    if entry.version > 2:
        return False
    if entry.version == 1:

        @callback
        def _migrate_tracker(
            entity: er.RegistryEntry,
        ) -> dict[str, str] | None:
            if entity.domain != Platform.DEVICE_TRACKER:
                return None
            new_id = migrate_tracker_unique_id_v1(entity.unique_id)
            return {"new_unique_id": new_id} if new_id else None

        await er.async_migrate_entries(hass, entry.entry_id, _migrate_tracker)
        hass.config_entries.async_update_entry(
            entry,
            options=migrate_options_v1(dict(entry.options)),
            version=2,
            minor_version=1,
        )
        _LOGGER.info("Migrated config entry %s to version 2", entry.title)
    return True


async def _async_options_updated(
    hass: HomeAssistant,
    entry: MovistarAskeyConfigEntry,
) -> None:
    """Apply changed options and synchronize entities with a reload."""
    async_sync_signal_sensors(hass, entry)
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(
    hass: HomeAssistant,
    entry: MovistarAskeyConfigEntry,
) -> bool:
    """Unload the integration and close its private HTTP session."""
    coordinator = entry.runtime_data
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        coordinator.async_shutdown()
        await coordinator.client.async_close()
        ir.async_delete_issue(hass, DOMAIN, ISSUE_ROUTER_UNREACHABLE)
    return unloaded


def _async_remove_obsolete_entities(
    hass: HomeAssistant,
    entry: MovistarAskeyConfigEntry,
) -> None:
    """Remove obsolete or deduplicated router entities from the registry."""
    if not entry.unique_id:
        return
    ent_reg = er.async_get(hass)
    obsolete = (
        (Platform.SENSOR, f"{entry.unique_id}_registered_phone_number"),
        (Platform.BINARY_SENSOR, f"{entry.unique_id}_internet_service"),
        (Platform.BINARY_SENSOR, f"{entry.unique_id}_voip_status"),
    )
    for platform, unique_id in obsolete:
        if entity_id := ent_reg.async_get_entity_id(platform, DOMAIN, unique_id):
            ent_reg.async_remove(entity_id)
