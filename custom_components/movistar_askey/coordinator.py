"""Polling coordinator for the Movistar Askey Router integration."""

from __future__ import annotations

import logging
import time as monotonic_time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING, Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .clients import (
    Attachment,
    attachment,
    client_model,
    describe_attachment,
    detect_roams,
    display_name,
    roam_message,
    update_suffixed,
)
from .const import (
    DOMAIN,
    EVENT_CLIENT_ROAMED,
    EVENT_ROUTER_REBOOTED,
    EVENT_WAN_IP_CHANGED,
    FAILURE_TOLERANCE,
    IP_SENSOR_UNIQUE_ID_SUFFIX,
    ISSUE_ROUTER_UNREACHABLE,
    MAX_LINK_BPS,
    REBOOT_DAY_DAILY,
    REBOOT_DAYS,
    ROAM_SENSOR_UNIQUE_ID_SUFFIX,
    SIGNAL_SENSOR_UNIQUE_ID_SUFFIX,
)
from .device import client_device_info, repeater_device_info, router_identifier
from .router import (
    NODE_REPEATER,
    CannotConnectError,
    InvalidAuthError,
    MovistarAskeyClient,
    RouterDevice,
    RouterStatus,
)
from .status import InterfaceCounters, WanInterface, WanRole
from .traffic import TrafficAccumulator

if TYPE_CHECKING:
    from .ssh import MovistarAskeySSHClient

_LOGGER = logging.getLogger(__name__)

_BOOT_DRIFT = timedelta(seconds=120)
_STORAGE_VERSION = 1
TRAFFIC_ROLES = (WanRole.INTERNET, WanRole.VOICE, WanRole.IPTV)


@dataclass(slots=True)
class TrafficSample:
    """Cumulative totals and instantaneous rates for one WAN VLAN."""

    rx_total: int = 0
    tx_total: int = 0
    rx_bps: float | None = None
    tx_bps: float | None = None


class MovistarAskeyCoordinator(DataUpdateCoordinator[dict[str, RouterDevice]]):
    """Coordinate a single poll and share the result with all entities."""

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        client: MovistarAskeyClient | MovistarAskeySSHClient,
        scan_interval: int,
        consider_home: int,
    ) -> None:
        """Initialize coordinated router polling."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan_interval),
        )
        self.client = client
        self.consider_home = max(consider_home, scan_interval)
        self.last_seen: dict[str, datetime] = {}
        self.present: frozenset[str] = frozenset()
        self.last_successful_poll: datetime | None = None
        self.consecutive_failures = 0
        self.status = RouterStatus()
        self.last_boot: datetime | None = None
        self._last_uptime: int | None = None
        self.suffixed: set[str] = set()
        self._attachments: dict[str, Attachment] = {}
        # Roam counters; restored by their sensors after a restart.
        self.roam_counts: dict[str, int] = {}
        self.total_roams = 0
        # Extended WAN, traffic, and fiber state.
        self.wans: dict[WanRole, WanInterface] = {}
        self.ethernet_ports: dict[str, InterfaceCounters] = {}
        self.pon_up_since: datetime | None = None
        self.traffic: dict[WanRole, TrafficSample] = {
            role: TrafficSample() for role in TRAFFIC_ROLES
        }
        self._traffic_rx: dict[WanRole, TrafficAccumulator] = {
            role: TrafficAccumulator(max_bps=MAX_LINK_BPS) for role in TRAFFIC_ROLES
        }
        self._traffic_tx: dict[WanRole, TrafficAccumulator] = {
            role: TrafficAccumulator(max_bps=MAX_LINK_BPS) for role in TRAFFIC_ROLES
        }
        self._traffic_last_monotonic: float | None = None
        self._last_wan_ips: dict[str, str] = {}
        self._store: Store[dict[str, Any]] = Store(
            hass,
            _STORAGE_VERSION,
            f"{DOMAIN}.{config_entry.entry_id}.state",
        )
        self._store_loaded = False
        # Scheduled reboot state (managed by switch, time, select entities).
        self.scheduled_reboot_enabled = False
        self.scheduled_reboot_time = time(4, 0)
        self.scheduled_reboot_day = REBOOT_DAY_DAILY
        self._unsub_reboot_timer: Callable[[], None] | None = None

    async def _async_update_data(self) -> dict[str, RouterDevice]:
        try:
            devices = await self.client.async_get_devices()
        except InvalidAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except Exception as err:
            if self.data is None:
                if isinstance(err, CannotConnectError):
                    raise ConfigEntryNotReady(str(err)) from err
                raise UpdateFailed(f"Unexpected router response: {err}") from err
            return self._handle_poll_failure(err)

        now = dt_util.utcnow()
        for mac in devices:
            self.last_seen[mac] = now
        self.present = frozenset(devices)
        self.last_successful_poll = now
        if self.consecutive_failures >= FAILURE_TOLERANCE:
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_ROUTER_UNREACHABLE)
        self.consecutive_failures = 0
        await self._async_update_status(now)
        self.suffixed = update_suffixed(devices, self.suffixed)
        self._detect_roams(devices)
        self._sync_client_devices(devices)
        return devices

    @property
    def is_ssh(self) -> bool:
        """Return True if coordinator is using the SSH client."""
        from .ssh import MovistarAskeySSHClient

        return isinstance(self.client, MovistarAskeySSHClient)

    def client_device_info(self, mac: str) -> DeviceInfo:
        """Return device metadata for a network client."""
        device = (self.data or {}).get(mac)
        if device is None:
            return client_device_info(self.config_entry, mac, mac)
        client = self.status.wifi_clients.get(mac)
        return client_device_info(
            self.config_entry,
            mac,
            display_name(device, self.suffixed),
            model=client_model(device, client.band if client else None),
            node=device.node,
        )

    def _sync_client_devices(self, devices: dict[str, RouterDevice]) -> None:
        """
        Keep each client device's parent node, model and name current.

        Entity device_info is only applied when an entity is added, so roams
        between router and repeater are written to the device registry here.
        """
        registry = dr.async_get(self.hass)
        router = registry.async_get_device(
            identifiers={router_identifier(self.config_entry)}
        )
        if router is None:
            return
        repeater_id: str | None = None
        if any(devices[mac].node == NODE_REPEATER for mac in self.present):
            repeater_id = registry.async_get_or_create(
                config_entry_id=self.config_entry.entry_id,
                **repeater_device_info(self.config_entry),
            ).id

        for mac in self.present:
            entry = registry.async_get_device(
                connections={(dr.CONNECTION_NETWORK_MAC, mac)}
            )
            if entry is None or entry.config_entries != {self.config_entry.entry_id}:
                continue
            device = devices[mac]
            client = self.status.wifi_clients.get(mac)
            via = (
                repeater_id
                if device.node == NODE_REPEATER and repeater_id
                else router.id
            )
            model = client_model(device, client.band if client else None)
            name = display_name(device, self.suffixed)
            if (entry.via_device_id, entry.model, entry.name) != (via, model, name):
                registry.async_update_device(
                    entry.id, via_device_id=via, model=model, name=name
                )

    def display_name(self, mac: str, fallback: str) -> str:
        """Return a unique display name for a client."""
        if (device := (self.data or {}).get(mac)) is None:
            return fallback
        return display_name(device, self.suffixed)

    def client_entity_id(self, mac: str) -> str | None:
        """Return the best entity ID created by this integration for a client."""
        registry = er.async_get(self.hass)
        tracker_id = registry.async_get_entity_id(Platform.DEVICE_TRACKER, DOMAIN, mac)
        if (
            tracker_id
            and (entry := registry.async_get(tracker_id))
            and not entry.disabled
        ):
            return tracker_id

        for suffix in (
            ROAM_SENSOR_UNIQUE_ID_SUFFIX,
            SIGNAL_SENSOR_UNIQUE_ID_SUFFIX,
            IP_SENSOR_UNIQUE_ID_SUFFIX,
        ):
            sensor_id = registry.async_get_entity_id(
                Platform.SENSOR, DOMAIN, f"{mac}{suffix}"
            )
            if (
                sensor_id
                and (entry := registry.async_get(sensor_id))
                and not entry.disabled
            ):
                return sensor_id

        return tracker_id

    def person_names(self, mac: str) -> list[str]:
        """Return the names of persons that use this client's device tracker."""
        tracker_id = er.async_get(self.hass).async_get_entity_id(
            Platform.DEVICE_TRACKER, DOMAIN, mac
        )
        if tracker_id is None:
            return []
        return sorted(
            state.name
            for state in self.hass.states.async_all("person")
            if tracker_id in (state.attributes.get("device_trackers") or ())
        )

    def _detect_roams(self, devices: dict[str, RouterDevice]) -> None:
        """Fire an event for clients whose node or band changed since last poll."""
        current = {
            mac: attachment(device, self.status.wifi_clients.get(mac))
            for mac, device in devices.items()
        }
        for mac, before, now in detect_roams(self._attachments, current):
            name = display_name(devices[mac], self.suffixed)
            self.roam_counts[mac] = self.roam_counts.get(mac, 0) + 1
            self.total_roams += 1
            device_entry = dr.async_get(self.hass).async_get_device(
                connections={(dr.CONNECTION_NETWORK_MAC, mac)}
            )
            entity_id = self.client_entity_id(mac)
            from_ap = describe_attachment(before)
            to_ap = describe_attachment(now)
            self.hass.bus.async_fire(
                EVENT_CLIENT_ROAMED,
                {
                    "mac": mac,
                    "name": name,
                    "client_name": name,
                    "entity_id": entity_id,
                    "device_id": device_entry.id if device_entry else None,
                    "from_node": before.node,
                    "to_node": now.node,
                    "from_band": before.band,
                    "to_band": now.band,
                    "from_access_point": from_ap,
                    "to_access_point": to_ap,
                    "message": roam_message(name, before, now),
                    "roam_count": self.roam_counts[mac],
                },
            )
        self._attachments = current

    async def _async_load_store(self) -> None:
        """Load persisted traffic accumulators and last seen WAN IPs once."""
        if self._store_loaded:
            return
        self._store_loaded = True
        stored = await self._store.async_load() or {}
        traffic_data = stored.get("traffic") or {}
        for role in TRAFFIC_ROLES:
            if state := traffic_data.get(role.value):
                self._traffic_rx[role] = TrafficAccumulator.from_state(
                    state.get("rx", {}), max_bps=MAX_LINK_BPS
                )
                self._traffic_tx[role] = TrafficAccumulator.from_state(
                    state.get("tx", {}), max_bps=MAX_LINK_BPS
                )
                self.traffic[role] = TrafficSample(
                    rx_total=self._traffic_rx[role].total,
                    tx_total=self._traffic_tx[role].total,
                )
        self._last_wan_ips = dict(stored.get("wan_ips") or {})

    async def _async_save_store(self) -> None:
        """Persist traffic accumulators and last seen WAN IPs."""
        await self._store.async_save(
            {
                "traffic": {
                    role.value: {
                        "rx": self._traffic_rx[role].as_state(),
                        "tx": self._traffic_tx[role].as_state(),
                    }
                    for role in TRAFFIC_ROLES
                },
                "wan_ips": self._last_wan_ips,
            }
        )

    async def _async_update_status(self, now: datetime) -> None:
        """Refresh optional Wi-Fi and system status; never fail the poll."""
        await self._async_load_store()
        try:
            self.status = await self.client.async_get_status()
        except Exception:
            _LOGGER.debug("Router status could not be read", exc_info=True)
            return

        rebooted = False
        summary = self.status.summary
        if summary is not None and summary.uptime_seconds is not None:
            uptime = summary.uptime_seconds
            if self._last_uptime is not None and uptime < self._last_uptime:
                rebooted = True
                self.hass.bus.async_fire(
                    EVENT_ROUTER_REBOOTED,
                    {
                        "uptime_seconds": uptime,
                        "previous_uptime_seconds": self._last_uptime,
                    },
                )
            self._last_uptime = uptime

            boot = now - timedelta(seconds=uptime)
            # Uptime and poll time are read separately; ignore small drift so the
            # boot timestamp does not change on every poll.
            if self.last_boot is None or abs(boot - self.last_boot) > _BOOT_DRIFT:
                self.last_boot = boot

        if (fiber := self.status.fiber) is not None and fiber.pon_uptime_s is not None:
            pon_since = now - timedelta(seconds=fiber.pon_uptime_s)
            if (
                self.pon_up_since is None
                or abs(pon_since - self.pon_up_since) > _BOOT_DRIFT
            ):
                self.pon_up_since = pon_since

        store_dirty = False
        if self.status.wan_interfaces:
            self.wans = {
                wan.role: wan
                for wan in self.status.wan_interfaces
                if wan.role != WanRole.OTHER
            }
            for role, wan in self.wans.items():
                if wan.ipv4 is None:
                    continue
                prev_ip = self._last_wan_ips.get(role.value)
                if prev_ip != wan.ipv4:
                    if prev_ip is not None:
                        self.hass.bus.async_fire(
                            EVENT_WAN_IP_CHANGED,
                            {
                                "entry_id": self.config_entry.entry_id,
                                "role": role.value,
                                "previous": prev_ip,
                                "current": wan.ipv4,
                            },
                        )
                    self._last_wan_ips[role.value] = wan.ipv4
                    store_dirty = True

        if (stats := self.status.statistics) is not None:
            self.ethernet_ports = {
                port.name: port for port in stats.ethernet if port.name
            }
            counters_by_name = {c.name: c for c in stats.ip_interfaces}
            now_mono = monotonic_time.monotonic()
            elapsed = (
                now_mono - self._traffic_last_monotonic
                if self._traffic_last_monotonic is not None
                else None
            )
            self._traffic_last_monotonic = now_mono
            for role in TRAFFIC_ROLES:
                wan = self.wans.get(role)
                counters = counters_by_name.get(wan.name) if wan else None
                if counters is None:
                    continue
                rx_delta = self._traffic_rx[role].update(
                    counters.rx_bytes, elapsed_s=elapsed, rebooted=rebooted
                )
                tx_delta = self._traffic_tx[role].update(
                    counters.tx_bytes, elapsed_s=elapsed, rebooted=rebooted
                )
                rx_bps = rx_delta * 8 / elapsed if elapsed and elapsed > 0 else None
                tx_bps = tx_delta * 8 / elapsed if elapsed and elapsed > 0 else None
                self.traffic[role] = TrafficSample(
                    rx_total=self._traffic_rx[role].total,
                    tx_total=self._traffic_tx[role].total,
                    rx_bps=rx_bps,
                    tx_bps=tx_bps,
                )
                store_dirty = True

        if store_dirty:
            await self._async_save_store()

    async def _async_run_web_action(
        self, action: Callable[[MovistarAskeyClient], Awaitable[None]]
    ) -> None:
        """Run a router write action via the active web client or a temporary one."""
        if isinstance(self.client, MovistarAskeyClient):
            await action(self.client)
            return
        connector = aiohttp.TCPConnector(force_close=True)
        session = aiohttp.ClientSession(connector=connector)
        web_client = MovistarAskeyClient(
            session=session,
            host=self.config_entry.data[CONF_HOST],
            password=self.config_entry.data[CONF_PASSWORD],
        )
        try:
            await action(web_client)
        finally:
            await web_client.async_close()

    async def async_reboot(self) -> None:
        """Reboot the router."""
        await self._async_run_web_action(lambda c: c.async_reboot())

    async def async_start_iot_install(self) -> None:
        """Open the router's 2.4 GHz IoT pairing window."""
        await self._async_run_web_action(lambda c: c.async_start_iot_install())
        await self.async_request_refresh()

    async def async_cancel_iot_install(self) -> None:
        """Cancel the router's IoT pairing window."""
        await self._async_run_web_action(lambda c: c.async_cancel_iot_install())
        await self.async_request_refresh()

    async def async_set_guest_wifi(self, enabled: bool) -> None:
        """Enable or disable the guest Wi-Fi network."""
        await self._async_run_web_action(lambda c: c.async_set_guest_wifi(enabled))
        await self.async_request_refresh()

    def reschedule_reboot(self) -> None:
        """Schedule or cancel the periodic router reboot timer."""
        if self._unsub_reboot_timer is not None:
            self._unsub_reboot_timer()
            self._unsub_reboot_timer = None
        if not self.scheduled_reboot_enabled:
            return
        self._unsub_reboot_timer = async_track_time_change(
            self.hass,
            self._async_on_scheduled_reboot,
            hour=self.scheduled_reboot_time.hour,
            minute=self.scheduled_reboot_time.minute,
            second=self.scheduled_reboot_time.second,
        )

    async def _async_on_scheduled_reboot(self, now: datetime) -> None:
        """Execute a scheduled reboot when the configured weekday matches."""
        if self.scheduled_reboot_day != REBOOT_DAY_DAILY:
            expected_weekday = REBOOT_DAYS.index(self.scheduled_reboot_day) - 1
            if now.weekday() != expected_weekday:
                return
        _LOGGER.info("Executing scheduled router reboot")
        try:
            await self.async_reboot()
        except Exception:
            _LOGGER.exception("Scheduled router reboot failed")

    def async_shutdown(self) -> None:
        """Clean up coordinator timers on entry unload."""
        if self._unsub_reboot_timer is not None:
            self._unsub_reboot_timer()
            self._unsub_reboot_timer = None

    def _handle_poll_failure(self, err: Exception) -> dict[str, RouterDevice]:
        """
        Keep entities available through short router or network interruptions.

        A failed poll is a collection gap, not evidence that clients left.
        Trackers fall back to their presence grace period, based on the last
        successful observation, until the failure tolerance is exhausted.
        """
        self.consecutive_failures += 1
        self.present = frozenset()
        if self.consecutive_failures >= FAILURE_TOLERANCE:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                ISSUE_ROUTER_UNREACHABLE,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_ROUTER_UNREACHABLE,
                translation_placeholders={
                    "failures": str(self.consecutive_failures),
                    "error": str(err),
                },
            )
            raise UpdateFailed(
                f"Router poll failed {self.consecutive_failures} times in a row: {err}"
            ) from err
        _LOGGER.warning(
            "Router poll failed (%s of %s tolerated): %s",
            self.consecutive_failures,
            FAILURE_TOLERANCE - 1,
            err,
        )
        return self.data
