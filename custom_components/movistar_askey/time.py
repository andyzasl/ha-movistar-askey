"""Time entities for the Movistar Askey Router integration."""

from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import MovistarAskeyCoordinator
from .device import router_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up router time entities."""
    coordinator: MovistarAskeyCoordinator = entry.runtime_data
    async_add_entities([ScheduledRebootTimeEntity(coordinator)])


class ScheduledRebootTimeEntity(
    CoordinatorEntity[MovistarAskeyCoordinator],
    RestoreEntity,
    TimeEntity,
):
    """Time of day for scheduled router reboots."""

    _attr_has_entity_name = True
    _attr_translation_key = "scheduled_reboot_time"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MovistarAskeyCoordinator) -> None:
        """Initialize the scheduled reboot time entity."""
        super().__init__(coordinator)
        self._attr_unique_id = (
            f"{coordinator.config_entry.unique_id}_scheduled_reboot_time"
        )

    @property
    def device_info(self) -> DeviceInfo:
        """Return metadata for the parent router device."""
        return router_device_info(self.coordinator.config_entry)

    @property
    def available(self) -> bool:
        """Keep schedule configuration available."""
        return True

    @property
    def native_value(self) -> time:
        """Return the configured reboot time."""
        return self.coordinator.scheduled_reboot_time

    async def async_added_to_hass(self) -> None:
        """Restore the previous reboot time."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is None or last_state.state in (
            STATE_UNKNOWN,
            STATE_UNAVAILABLE,
        ):
            return
        try:
            self.coordinator.scheduled_reboot_time = time.fromisoformat(
                last_state.state
            )
            self.coordinator.reschedule_reboot()
        except ValueError:
            return

    async def async_set_value(self, value: time) -> None:
        """Update the scheduled reboot time."""
        self.coordinator.scheduled_reboot_time = value
        self.coordinator.reschedule_reboot()
        self.async_write_ha_state()
