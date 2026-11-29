"""Shared Home Assistant device metadata for Movistar Askey routers."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo

from .const import DOMAIN, ROUTER_MANUFACTURER, ROUTER_MODEL, ROUTER_NAME
from .router import NODE_REPEATER


def router_identifier(entry: ConfigEntry) -> tuple[str, str]:
    """Return the stable device-registry identifier for the configured router."""
    return (DOMAIN, entry.unique_id or entry.entry_id)


def client_device_info(
    entry: ConfigEntry,
    mac: str,
    name: str,
    model: str | None = None,
    node: str | None = None,
) -> DeviceInfo:
    """Return metadata for a network client, linked to its upstream node."""
    via = (
        repeater_identifier(entry)
        if node == NODE_REPEATER
        else router_identifier(entry)
    )
    info = DeviceInfo(
        connections={(CONNECTION_NETWORK_MAC, mac)},
        default_name=name,
        via_device=via,
    )
    if model:
        info["default_model"] = model
    return info


def repeater_identifier(entry: ConfigEntry) -> tuple[str, str]:
    """Return the device-registry identifier for the mesh repeater."""
    return (DOMAIN, f"{entry.unique_id or entry.entry_id}_repeater")


def repeater_device_info(entry: ConfigEntry) -> DeviceInfo:
    """Return metadata for the mesh repeater, linked to the router."""
    return DeviceInfo(
        identifiers={repeater_identifier(entry)},
        name="Mesh repeater",
        model="EasyMesh agent",
        via_device=router_identifier(entry),
        translation_key="repeater",
    )


def router_device_info(
    entry: ConfigEntry,
    sw_version: str | None = None,
    hw_version: str | None = None,
) -> DeviceInfo:
    """Return canonical metadata for the configured router device."""
    info = DeviceInfo(
        identifiers={router_identifier(entry)},
        name=ROUTER_NAME,
        manufacturer=ROUTER_MANUFACTURER,
        model=ROUTER_MODEL,
        configuration_url=f"http://{entry.data['host']}",
        translation_key="router",
    )
    if sw_version:
        info["sw_version"] = sw_version
    if hw_version:
        info["hw_version"] = hw_version
    return info


def get_router_device(
    registry: dr.DeviceRegistry,
    entry: ConfigEntry,
) -> dr.DeviceEntry | None:
    """Look up the router device using non-deprecated registry APIs when available."""
    ident = router_identifier(entry)
    if hasattr(dr.DeviceRegistry, "async_get_device_by_identifier"):
        return registry.async_get_device_by_identifier(ident, entry.entry_id)
    return registry.async_get_device(identifiers={ident})


def get_client_device(
    registry: dr.DeviceRegistry,
    entry: ConfigEntry | None,
    mac: str,
) -> dr.DeviceEntry | None:
    """Look up a client device by MAC connection."""
    conn = (CONNECTION_NETWORK_MAC, mac)
    if entry is not None and hasattr(
        dr.DeviceRegistry, "async_get_device_by_connection"
    ):
        return registry.async_get_device_by_connection(conn, entry.entry_id)
    return registry.async_get_device(connections={conn})


def device_belongs_to_entry(device_entry: dr.DeviceEntry, entry_id: str) -> bool:
    """Return True when the device is owned exclusively by this config entry."""
    if hasattr(dr.DeviceEntry, "config_entry_id"):
        return device_entry.config_entry_id == entry_id
    return device_entry.config_entries == {entry_id}


def ensure_repeater_device(
    registry: dr.DeviceRegistry,
    entry: ConfigEntry,
    router_device_id: str,
) -> dr.DeviceEntry:
    """Create or update the mesh repeater device linked via ``via_device_id``."""
    info = dict(repeater_device_info(entry))
    info.pop("via_device", None)
    repeater = registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        **info,
    )
    if repeater.via_device_id != router_device_id:
        updated = registry.async_update_device(
            repeater.id, via_device_id=router_device_id
        )
        if updated is not None:
            return updated
    return repeater
