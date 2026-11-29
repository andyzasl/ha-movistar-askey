"""Select entities for the Movistar Askey Router integration."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import REBOOT_DAYS
from .coordinator import MovistarAskeyCoordinator
from .device import router_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up router select entities."""
    coordinator: MovistarAskeyCoordinator = entry.runtime_data
    async_add_entities([ScheduledRebootDaySelect(coordinator)])


class ScheduledRebootDaySelect(
    CoordinatorEntity[MovistarAskeyCoordinator],
    RestoreEntity,
    SelectEntity,
):
    """Day-of-week selector for scheduled router reboots."""

    _attr_has_entity_name = True
    _attr_translation_key = "scheduled_reboot_day"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MovistarAskeyCoordinator) -> None:
        """Initialize the scheduled reboot day select entity."""
        super().__init__(coordinator)
        self._attr_options = list(REBOOT_DAYS)
        self._attr_unique_id = (
            f"{coordinator.config_entry.unique_id}_scheduled_reboot_day"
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
    def current_option(self) -> str:
        """Return the currently selected reboot day."""
        return self.coordinator.scheduled_reboot_day

    async def async_added_to_hass(self) -> None:
        """Restore the previously selected reboot day."""
        await super().async_added_to_hass()
        if (
            last_state := await self.async_get_last_state()
        ) is not None and last_state.state in REBOOT_DAYS:
            self.coordinator.scheduled_reboot_day = last_state.state

    async def async_select_option(self, option: str) -> None:
        """Select a new reboot day."""
        if option not in REBOOT_DAYS:
            return
        self.coordinator.scheduled_reboot_day = option
        self.async_write_ha_state()
