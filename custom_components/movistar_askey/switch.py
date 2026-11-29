"""Switches for the Movistar Askey Router integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_ON, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import MovistarAskeyCoordinator
from .device import router_device_info
from .router import MovistarAskeyError


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up router switches."""
    coordinator: MovistarAskeyCoordinator = entry.runtime_data
    async_add_entities(
        [
            GuestWifiSwitch(coordinator),
            ScheduledRebootSwitch(coordinator),
        ]
    )


class GuestWifiSwitch(CoordinatorEntity[MovistarAskeyCoordinator], SwitchEntity):
    """Switch controlling the router's guest Wi-Fi network."""

    _attr_has_entity_name = True
    _attr_translation_key = "guest_wifi"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MovistarAskeyCoordinator) -> None:
        """Initialize the guest Wi-Fi switch."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.unique_id}_guest_wifi"

    @property
    def device_info(self) -> DeviceInfo:
        """Return metadata for the parent router device."""
        return router_device_info(self.coordinator.config_entry)

    @property
    def available(self) -> bool:
        """Return True when guest AP state is available."""
        return super().available and self.coordinator.status.guest_ap is not None

    @property
    def is_on(self) -> bool | None:
        """Return True when guest Wi-Fi is enabled."""
        guest = self.coordinator.status.guest_ap
        return guest.enabled if guest is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Expose non-secret guest network details."""
        guest = self.coordinator.status.guest_ap
        if guest is None:
            return None
        return {"ssid": guest.ssid, "isolated": guest.isolated}

    async def _async_set(self, enabled: bool) -> None:
        try:
            await self.coordinator.async_set_guest_wifi(enabled)
        except MovistarAskeyError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="action_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the guest Wi-Fi network."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the guest Wi-Fi network."""
        await self._async_set(False)


class ScheduledRebootSwitch(
    CoordinatorEntity[MovistarAskeyCoordinator],
    RestoreEntity,
    SwitchEntity,
):
    """Switch enabling or disabling scheduled router reboots."""

    _attr_has_entity_name = True
    _attr_translation_key = "scheduled_reboot"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MovistarAskeyCoordinator) -> None:
        """Initialize the scheduled reboot switch."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.config_entry.unique_id}_scheduled_reboot"

    @property
    def device_info(self) -> DeviceInfo:
        """Return metadata for the parent router device."""
        return router_device_info(self.coordinator.config_entry)

    @property
    def available(self) -> bool:
        """Keep schedule configuration available."""
        return True

    @property
    def is_on(self) -> bool:
        """Return True when scheduled reboot is enabled."""
        return self.coordinator.scheduled_reboot_enabled

    async def async_added_to_hass(self) -> None:
        """Restore the previous enabled state and arm the timer if needed."""
        await super().async_added_to_hass()
        if (last_state := await self.async_get_last_state()) is not None:
            self.coordinator.scheduled_reboot_enabled = last_state.state == STATE_ON
            self.coordinator.reschedule_reboot()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable scheduled router reboots."""
        self.coordinator.scheduled_reboot_enabled = True
        self.coordinator.reschedule_reboot()
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable scheduled router reboots."""
        self.coordinator.scheduled_reboot_enabled = False
        self.coordinator.reschedule_reboot()
        self.async_write_ha_state()
