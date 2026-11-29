"""Buttons for the Movistar Askey Router integration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import MovistarAskeyCoordinator
from .device import router_device_info
from .router import MovistarAskeyError


@dataclass(frozen=True, kw_only=True)
class RouterButtonDescription(ButtonEntityDescription):
    """Describe a router action button."""

    press_fn: Callable[[MovistarAskeyCoordinator], Awaitable[None]]


BUTTONS: tuple[RouterButtonDescription, ...] = (
    RouterButtonDescription(
        key="reboot",
        translation_key="reboot",
        device_class=ButtonDeviceClass.RESTART,
        entity_category=EntityCategory.CONFIG,
        press_fn=lambda c: c.async_reboot(),
    ),
    RouterButtonDescription(
        key="iot_install_start",
        translation_key="iot_install_start",
        entity_category=EntityCategory.CONFIG,
        press_fn=lambda c: c.async_start_iot_install(),
    ),
    RouterButtonDescription(
        key="iot_install_cancel",
        translation_key="iot_install_cancel",
        entity_category=EntityCategory.CONFIG,
        press_fn=lambda c: c.async_cancel_iot_install(),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up router action buttons."""
    coordinator: MovistarAskeyCoordinator = entry.runtime_data
    async_add_entities(RouterButton(coordinator, desc) for desc in BUTTONS)


class RouterButton(CoordinatorEntity[MovistarAskeyCoordinator], ButtonEntity):
    """Button triggering an explicit router control action."""

    entity_description: RouterButtonDescription
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: MovistarAskeyCoordinator,
        description: RouterButtonDescription,
    ) -> None:
        """Initialize the router button."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.config_entry.unique_id}_{description.key}"

    @property
    def device_info(self) -> DeviceInfo:
        """Return metadata for the parent router device."""
        return router_device_info(self.coordinator.config_entry)

    async def async_press(self) -> None:
        """Execute the button action."""
        try:
            await self.entity_description.press_fn(self.coordinator)
        except (MovistarAskeyError, ValueError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="action_failed",
                translation_placeholders={"error": str(err)},
            ) from err
