"""UI configuration flow for the Movistar Askey Router integration."""

from __future__ import annotations

from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_PASSWORD, Platform
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector

from .const import (
    CONF_CONSIDER_HOME,
    CONF_POLL_METHOD,
    CONF_SCAN_INTERVAL,
    CONF_SIGNAL_SENSORS,
    CONF_SSH_KEY_FILE,
    CONF_SSH_PASSWORD,
    CONF_SSH_PORT,
    CONF_SSH_USERNAME,
    CONF_TRACKED_DEVICES,
    DEFAULT_CONSIDER_HOME,
    DEFAULT_HOST,
    DEFAULT_POLL_METHOD,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SIGNAL_SENSORS,
    DEFAULT_SSH_PORT,
    DEFAULT_SSH_USERNAME,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    POLL_METHOD_SSH,
    POLL_METHOD_WEB,
    POLL_METHODS,
    SIGNAL_SENSOR_MODES,
)
from .router import CannotConnectError, InvalidAuthError, MovistarAskeyClient

_PASSWORD_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)


def _user_schema(values: dict[str, Any] | None = None) -> vol.Schema:
    values = values or {}
    return vol.Schema(
        {
            vol.Required(CONF_HOST, default=values.get(CONF_HOST, DEFAULT_HOST)): str,
            vol.Required(
                CONF_PASSWORD, default=values.get(CONF_PASSWORD, "")
            ): _PASSWORD_SELECTOR,
            vol.Required(
                CONF_POLL_METHOD,
                default=values.get(CONF_POLL_METHOD, DEFAULT_POLL_METHOD),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(POLL_METHODS),
                    translation_key=CONF_POLL_METHOD,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
        }
    )


def _seconds_selector(minimum: int) -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=minimum,
            max=MAX_SCAN_INTERVAL,
            step=1,
            unit_of_measurement="s",
            mode=selector.NumberSelectorMode.BOX,
        )
    )


_NUMERIC_OPTIONS = (CONF_SCAN_INTERVAL, CONF_CONSIDER_HOME, CONF_SSH_PORT)


def _is_tracker_enabled(registry: er.EntityRegistry, mac: str) -> bool:
    entity_id = registry.async_get_entity_id(Platform.DEVICE_TRACKER, DOMAIN, mac)
    if entity_id is None or (entity := registry.async_get(entity_id)) is None:
        return False
    return entity.disabled_by is None


def _device_label(
    name: str,
    ip: str | None = None,
    interface: str | None = None,
) -> str:
    """Format a descriptive label for a router device."""
    parts: list[str] = []
    if ip and ip != name:
        parts.append(ip)
    if interface:
        parts.append(interface)
    details = f" ({', '.join(parts)})" if parts else ""
    return f"{name}{details}"


async def _async_validate(host: str, password: str) -> None:
    connector = aiohttp.TCPConnector(force_close=True)
    session = aiohttp.ClientSession(connector=connector)
    client = MovistarAskeyClient(session, host, password)
    try:
        await client.async_test_credentials()
    finally:
        await client.async_close()


async def _async_validate_ssh(
    host: str,
    password: str,
    username: str = DEFAULT_SSH_USERNAME,
    port: int = DEFAULT_SSH_PORT,
    key_file: str | None = None,
) -> None:
    from .ssh import MovistarAskeySSHClient

    client = MovistarAskeySSHClient(
        host=host,
        password=password,
        username=username,
        port=port,
        key_file=key_file,
    )
    try:
        await client.async_test_credentials()
    finally:
        await client.async_close()


class MovistarAskeyConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Configure the router and migrate legacy YAML."""

    VERSION = 2

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._user_input: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Return the options flow for a configured router."""
        return MovistarAskeyOptionsFlow()

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Handle setup initiated from the Home Assistant UI."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            poll_method = user_input.get(CONF_POLL_METHOD, DEFAULT_POLL_METHOD)
            await self.async_set_unique_id(host)
            self._abort_if_unique_id_configured()
            if poll_method == POLL_METHOD_SSH:
                self._user_input = user_input
                return await self.async_step_ssh()
            try:
                await _async_validate(host, user_input[CONF_PASSWORD])
            except CannotConnectError:
                errors["base"] = "cannot_connect"
            except InvalidAuthError:
                errors["base"] = "invalid_auth"
            except Exception:
                errors["base"] = "unknown"
            else:
                return self.async_create_entry(
                    title=f"Movistar Askey Router ({host})",
                    data={CONF_HOST: host, CONF_PASSWORD: user_input[CONF_PASSWORD]},
                    options={
                        CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL,
                        CONF_CONSIDER_HOME: DEFAULT_CONSIDER_HOME,
                        CONF_POLL_METHOD: POLL_METHOD_WEB,
                    },
                )
        return self.async_show_form(
            step_id="user",
            data_schema=_user_schema(user_input),
            errors=errors,
        )

    async def async_step_ssh(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Configure SSH connection parameters."""
        errors: dict[str, str] = {}
        host = self._user_input[CONF_HOST].strip()
        default_pwd = self._user_input[CONF_PASSWORD]

        if user_input is not None:
            username = user_input.get(CONF_SSH_USERNAME, DEFAULT_SSH_USERNAME).strip()
            password = user_input.get(CONF_SSH_PASSWORD) or default_pwd
            port = int(user_input.get(CONF_SSH_PORT, DEFAULT_SSH_PORT))
            key_file = user_input.get(CONF_SSH_KEY_FILE) or None
            try:
                await _async_validate_ssh(host, password, username, port, key_file)
            except CannotConnectError:
                errors["base"] = "cannot_connect"
            except InvalidAuthError:
                errors["base"] = "invalid_auth"
            except Exception:
                errors["base"] = "unknown"
            else:
                return self.async_create_entry(
                    title=f"Movistar Askey Router ({host})",
                    data={CONF_HOST: host, CONF_PASSWORD: default_pwd},
                    options={
                        CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL,
                        CONF_CONSIDER_HOME: DEFAULT_CONSIDER_HOME,
                        CONF_POLL_METHOD: POLL_METHOD_SSH,
                        CONF_SSH_USERNAME: username,
                        CONF_SSH_PORT: port,
                        CONF_SSH_PASSWORD: user_input.get(CONF_SSH_PASSWORD, ""),
                        CONF_SSH_KEY_FILE: key_file or "",
                    },
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_SSH_USERNAME, default=DEFAULT_SSH_USERNAME): str,
                vol.Optional(CONF_SSH_PASSWORD, default=""): selector.TextSelector(
                    selector.TextSelectorConfig(
                        type=selector.TextSelectorType.PASSWORD,
                    )
                ),
                vol.Required(
                    CONF_SSH_PORT, default=DEFAULT_SSH_PORT
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1,
                        max=65535,
                        step=1,
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(CONF_SSH_KEY_FILE, default=""): selector.TextSelector(),
            }
        )
        return self.async_show_form(
            step_id="ssh",
            data_schema=schema,
            errors=errors,
        )

    async def async_step_import(
        self,
        import_data: dict[str, Any],
    ) -> config_entries.ConfigFlowResult:
        """Import settings from the deprecated YAML device tracker."""
        host = import_data[CONF_HOST].strip()
        await self.async_set_unique_id(host)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=f"Movistar Askey Router ({host})",
            data={CONF_HOST: host, CONF_PASSWORD: import_data[CONF_PASSWORD]},
            options={
                CONF_SCAN_INTERVAL: import_data.get(
                    CONF_SCAN_INTERVAL,
                    DEFAULT_SCAN_INTERVAL,
                ),
                CONF_CONSIDER_HOME: import_data.get(
                    CONF_CONSIDER_HOME,
                    DEFAULT_CONSIDER_HOME,
                ),
            },
        )

    async def async_step_reconfigure(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Change the router address or password of an existing entry."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            try:
                await _async_validate(host, user_input[CONF_PASSWORD])
            except CannotConnectError:
                errors["base"] = "cannot_connect"
            except InvalidAuthError:
                errors["base"] = "invalid_auth"
            except Exception:
                errors["base"] = "unknown"
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    title=f"Movistar Askey Router ({host})",
                    data={CONF_HOST: host, CONF_PASSWORD: user_input[CONF_PASSWORD]},
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_user_schema(user_input or {CONF_HOST: entry.data[CONF_HOST]}),
            errors=errors,
        )

    async def async_step_reauth(
        self,
        entry_data: dict[str, Any],
    ) -> config_entries.ConfigFlowResult:
        """Start reauthentication after credentials stop working."""
        self._reauth_entry_data = entry_data
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Validate and store a replacement password."""
        errors: dict[str, str] = {}
        if user_input is not None:
            entry = self._get_reauth_entry()
            try:
                await _async_validate(entry.data[CONF_HOST], user_input[CONF_PASSWORD])
            except CannotConnectError:
                errors["base"] = "cannot_connect"
            except InvalidAuthError:
                errors["base"] = "invalid_auth"
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]},
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): _PASSWORD_SELECTOR}),
            errors=errors,
        )


class MovistarAskeyOptionsFlow(config_entries.OptionsFlow):
    """Manage polling and presence options."""

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Display and store polling and presence options."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {
                key: int(value) if key in _NUMERIC_OPTIONS else value
                for key, value in user_input.items()
            }
            if CONF_TRACKED_DEVICES not in data:
                data[CONF_TRACKED_DEVICES] = []

            if data.get(CONF_POLL_METHOD) == POLL_METHOD_SSH:
                host = self.config_entry.data[CONF_HOST]
                username = data.get(CONF_SSH_USERNAME) or DEFAULT_SSH_USERNAME
                password = data.get(CONF_SSH_PASSWORD) or self.config_entry.data.get(
                    CONF_PASSWORD, ""
                )
                port = int(data.get(CONF_SSH_PORT) or DEFAULT_SSH_PORT)
                key_file = data.get(CONF_SSH_KEY_FILE) or None
                try:
                    await _async_validate_ssh(host, password, username, port, key_file)
                except CannotConnectError:
                    errors["base"] = "cannot_connect"
                except InvalidAuthError:
                    errors["base"] = "invalid_auth"
                except Exception:
                    errors["base"] = "unknown"

            if not errors:
                return self.async_create_entry(data=data)

        coordinator = getattr(self.config_entry, "runtime_data", None)
        device_options: list[selector.SelectOptionDict] = []
        known_macs: set[str] = set()

        if coordinator and coordinator.data:
            for mac, device in coordinator.data.items():
                name = coordinator.display_name(mac, device.name)
                label = _device_label(name, device.ip, device.interface)
                device_options.append(selector.SelectOptionDict(value=mac, label=label))
                known_macs.add(mac)

        registry = er.async_get(self.hass)
        for entity in er.async_entries_for_config_entry(
            registry, self.config_entry.entry_id
        ):
            if entity.domain == Platform.DEVICE_TRACKER and entity.unique_id:
                mac = entity.unique_id
                if mac not in known_macs:
                    label = entity.original_name or entity.name or mac
                    device_options.append(
                        selector.SelectOptionDict(value=mac, label=label)
                    )
                    known_macs.add(mac)

        current_tracked = self.config_entry.options.get(CONF_TRACKED_DEVICES)
        if current_tracked:
            for mac in current_tracked:
                if mac not in known_macs:
                    device_options.append(
                        selector.SelectOptionDict(value=mac, label=mac)
                    )
                    known_macs.add(mac)

        device_options.sort(key=lambda opt: opt["label"].lower())

        if current_tracked:
            suggested_tracked = current_tracked
        else:
            suggested_tracked = [
                mac for mac in known_macs if _is_tracker_enabled(registry, mac)
            ]
            if not suggested_tracked:
                suggested_tracked = list(known_macs)

        options_schema = vol.Schema(
            {
                vol.Required(
                    CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
                ): _seconds_selector(MIN_SCAN_INTERVAL),
                vol.Required(
                    CONF_CONSIDER_HOME, default=DEFAULT_CONSIDER_HOME
                ): _seconds_selector(0),
                vol.Optional(
                    CONF_TRACKED_DEVICES, default=suggested_tracked
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=device_options,
                        multiple=True,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(
                    CONF_SIGNAL_SENSORS, default=DEFAULT_SIGNAL_SENSORS
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=list(SIGNAL_SENSOR_MODES),
                        translation_key=CONF_SIGNAL_SENSORS,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Required(
                    CONF_POLL_METHOD, default=DEFAULT_POLL_METHOD
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=list(POLL_METHODS),
                        translation_key=CONF_POLL_METHOD,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(
                    CONF_SSH_PORT, default=DEFAULT_SSH_PORT
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1,
                        max=65535,
                        step=1,
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_SSH_USERNAME, default=DEFAULT_SSH_USERNAME
                ): selector.TextSelector(),
                vol.Optional(CONF_SSH_PASSWORD, default=""): selector.TextSelector(
                    selector.TextSelectorConfig(
                        type=selector.TextSelectorType.PASSWORD,
                    )
                ),
                vol.Optional(CONF_SSH_KEY_FILE, default=""): selector.TextSelector(),
            }
        )

        schema = self.add_suggested_values_to_schema(
            options_schema,
            {
                CONF_SCAN_INTERVAL: self.config_entry.options.get(
                    CONF_SCAN_INTERVAL,
                    DEFAULT_SCAN_INTERVAL,
                ),
                CONF_CONSIDER_HOME: self.config_entry.options.get(
                    CONF_CONSIDER_HOME,
                    DEFAULT_CONSIDER_HOME,
                ),
                CONF_TRACKED_DEVICES: suggested_tracked,
                CONF_SIGNAL_SENSORS: self.config_entry.options.get(
                    CONF_SIGNAL_SENSORS,
                    DEFAULT_SIGNAL_SENSORS,
                ),
                CONF_POLL_METHOD: self.config_entry.options.get(
                    CONF_POLL_METHOD,
                    self.config_entry.data.get(CONF_POLL_METHOD, DEFAULT_POLL_METHOD),
                ),
                CONF_SSH_PORT: self.config_entry.options.get(
                    CONF_SSH_PORT,
                    self.config_entry.data.get(CONF_SSH_PORT, DEFAULT_SSH_PORT),
                ),
                CONF_SSH_USERNAME: self.config_entry.options.get(
                    CONF_SSH_USERNAME,
                    self.config_entry.data.get(CONF_SSH_USERNAME, DEFAULT_SSH_USERNAME),
                ),
                CONF_SSH_PASSWORD: self.config_entry.options.get(
                    CONF_SSH_PASSWORD,
                    self.config_entry.data.get(CONF_SSH_PASSWORD, ""),
                ),
                CONF_SSH_KEY_FILE: self.config_entry.options.get(
                    CONF_SSH_KEY_FILE,
                    self.config_entry.data.get(CONF_SSH_KEY_FILE, ""),
                ),
            },
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
