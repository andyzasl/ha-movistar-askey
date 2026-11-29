"""Asynchronous client and parser for compatible Movistar Askey routers."""

from __future__ import annotations

import ast
import logging
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import aiohttp

from .status import (
    RADIO_BANDS,
    AccessPoint,
    FiberInfo,
    IotInstall,
    PortMapping,
    RadioInfo,
    RepeaterInfo,
    RouterSummary,
    Statistics,
    SyslogConfig,
    VoiceLine,
    WanInterface,
    WifiClient,
    page_var,
    parse_access_point,
    parse_associations,
    parse_gpon,
    parse_iot_install,
    parse_port_mappings,
    parse_radio,
    parse_statistics,
    parse_summary,
    parse_syslog,
    parse_upnp,
    parse_voice_line,
    parse_wan_interfaces,
)

_DEVICE_DATA_PATTERN = re.compile(r"var\s+deviceData\s*=\s*([\w\W]+?);")
_MAC_PATTERN = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
_LOGIN_MARKERS = ("loginPassword", "te_acceso_router")

_LOGGER = logging.getLogger(__name__)

# deviceData index 7: the client's attachment point. Matched against the
# router's association table on an RTF8316VW (V2.19): 0 = router 2.4 GHz,
# 1 = router 5 GHz, 7 = mesh repeater, -1 = offline.
LINK_ROUTER_24GHZ = 0
LINK_ROUTER_5GHZ = 1
LINK_REPEATER = 7
NODE_ROUTER = "router"
NODE_REPEATER = "repeater"

MAP_PAGE = "te_mapa_red_local.asp"
LOGIN_PAGE = "te_acceso_router.cgi"


@dataclass(frozen=True, slots=True)
class Capture:
    """The last response of one router endpoint, for diagnostics."""

    status: int | None = None
    body: str = ""
    error: str | None = None
    cookie_names: tuple[str, ...] = ()


class MovistarAskeyError(Exception):
    """Base exception for router communication errors."""


class CannotConnectError(MovistarAskeyError):
    """Raised when the router cannot be reached or returns an invalid response."""


class InvalidAuthError(MovistarAskeyError):
    """Raised when the router rejects the supplied credentials."""


class RouterParseError(MovistarAskeyError):
    """Raised when the local-network map cannot be parsed."""


@dataclass(frozen=True, slots=True)
class RouterDevice:
    """A device reported as connected by the router."""

    mac: str
    ip: str
    name: str
    interface: str = ""
    link: int | None = None

    @property
    def node(self) -> str | None:
        """Return the mesh node a Wi-Fi client is attached to, if known."""
        if self.interface != "WIFI" or self.link is None:
            return None
        if self.link == LINK_REPEATER:
            return NODE_REPEATER
        if self.link in (LINK_ROUTER_24GHZ, LINK_ROUTER_5GHZ):
            return NODE_ROUTER
        return None

    @property
    def is_private_mac(self) -> bool:
        """Return whether the MAC address is locally administered (randomized)."""
        return is_private_mac(self.mac)


def is_private_mac(mac: str) -> bool:
    """Return whether a MAC address has the locally administered bit set."""
    try:
        return bool(int(mac[:2], 16) & 0x02)
    except ValueError:
        return False


GUEST_ACCESS_POINT = 2
IOT_MIN_SECONDS = 60
IOT_MAX_SECONDS = 1800
IOT_DEFAULT_SECONDS = 600


@dataclass(frozen=True, slots=True)
class RouterStatus:
    """Optional status data read alongside the device map."""

    wifi_clients: dict[str, WifiClient] = field(default_factory=dict)
    radios: dict[str, RadioInfo] = field(default_factory=dict)
    summary: RouterSummary | None = None
    repeater: RepeaterInfo | None = None
    fiber: FiberInfo | None = None
    wan_interfaces: list[WanInterface] = field(default_factory=list)
    statistics: Statistics | None = None
    guest_ap: AccessPoint | None = None
    port_mappings: list[PortMapping] = field(default_factory=list)
    upnp_enabled: bool | None = None
    syslog: SyslogConfig | None = None
    voice_line: VoiceLine | None = None
    iot_install: IotInstall | None = None


def encode_router_value(value: str) -> str:
    """Apply the reversible encoding used by the Askey login form."""
    return "".join(chr(ord(character) ^ 0x1F) for character in value)


def parse_device_data(page: str) -> dict[str, RouterDevice]:
    """Parse the router's JavaScript deviceData array."""
    match = _DEVICE_DATA_PATTERN.search(page)
    if match is None:
        raise RouterParseError("The router page did not contain deviceData")

    try:
        raw_devices: list[list[Any]] = ast.literal_eval(
            match.group(1).replace("\\", "")
        )
    except (SyntaxError, ValueError) as err:
        raise RouterParseError(
            "The router returned an unreadable deviceData array"
        ) from err

    devices: dict[str, RouterDevice] = {}
    for record in raw_devices:
        if len(record) < 7 or str(record[0]) != "1":
            continue
        mac = str(record[6]).strip().upper().replace("-", ":")
        if not _MAC_PATTERN.fullmatch(mac):
            continue
        ip = str(record[3]).strip()
        name = str(record[1]).strip() or mac
        interface = str(record[4]).strip().upper() if len(record) > 4 else ""
        link = _int_or_none(record[7]) if len(record) > 7 else None
        devices[mac] = RouterDevice(
            mac=mac, ip=ip, name=name, interface=interface, link=link
        )
    return devices


async def _read_text(response: aiohttp.ClientResponse) -> str:
    """Read response text, replacing invalid UTF-8 bytes when supported."""
    try:
        return await response.text(errors="replace")
    except TypeError:
        return await response.text()


def _int_or_none(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except ValueError:
        return None


class MovistarAskeyClient:
    """Fetch the local-network map using the router's web interface."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        password: str,
    ) -> None:
        """Initialize a local router client."""
        self._session = session
        self._base_url = f"http://{host.strip().rstrip('/')}"
        self._password = password
        self._cookies: dict[str, str] = {}
        # Last response per endpoint, kept in memory for diagnostics only.
        # Diagnostics reduce them to structure; raw bodies are never exported.
        self.captures: dict[str, Capture] = {}
        self.stats: dict[str, int] = {
            "logins": 0,
            "session_reuses": 0,
            "session_expirations": 0,
        }

    async def async_get_devices(self) -> dict[str, RouterDevice]:
        """
        Return all currently connected devices.

        The router session is reused between polls. A new login happens only
        when no session exists or the router no longer accepts it, so polling
        does not repeatedly displace other web-interface sessions.
        """
        if self._cookies:
            page = await self._async_get_map_page(self._cookies)
            if "deviceData" in page:
                self.stats["session_reuses"] += 1
                return parse_device_data(page)
            self.stats["session_expirations"] += 1
            self._cookies = {}

        self.stats["logins"] += 1
        cookies, login_page = await self._async_login()
        page = await self._async_get_map_page(cookies)
        if _authentication_failed(page, login_page):
            raise InvalidAuthError("The router rejected the supplied password")
        devices = parse_device_data(page)
        self._cookies = cookies
        return devices

    async def async_get_status(self, *, include_config: bool = True) -> RouterStatus:
        """
        Return optional Wi-Fi and system status using the current session.

        Call after async_get_devices. Each endpoint is best effort: a failed or
        unsupported endpoint yields no data instead of failing the poll.
        """
        wifi_clients: dict[str, WifiClient] = {}
        radios: dict[str, RadioInfo] = {}
        for radio_id, band in RADIO_BANDS.items():
            if text := await self._async_post_xml(
                "cbListWifiAccPtAssociation.xml", {"dpm_cfg_wifi_id": str(radio_id)}
            ):
                wifi_clients.update(parse_associations(text, band))
            if (
                text := await self._async_post_xml(
                    "cbGetWifi.xml", {"dpm_cfg_wifi_0i": str(radio_id)}
                )
            ) and (radio := parse_radio(text, band)):
                radios[band] = radio

        summary = None
        if text := await self._async_post_xml("cbGetSummary.xml", {}):
            summary = parse_summary(text)

        fiber = None
        if text := await self._async_post_xml("cbGetGPONInfo.xml", {}):
            fiber = parse_gpon(text)

        wan_interfaces: list[WanInterface] = []
        if text := await self._async_post_xml("cbGetWanIPIntf.xml", {}):
            wan_interfaces = parse_wan_interfaces(text)

        statistics = None
        if text := await self._async_post_xml("cbGetStatistic.xml", {}):
            statistics = parse_statistics(text)

        iot_install = None
        if page := await self._async_get_page("te_wifi.asp"):
            iot_install = parse_iot_install(page)

        guest_ap = None
        port_mappings: list[PortMapping] = []
        upnp_enabled = None
        syslog = None
        voice_line = None
        if include_config:
            if text := await self._async_post_xml(
                "cbGetWifiAccPt.xml",
                {"dpm_cfg_wifi_acc_pt_0i": str(GUEST_ACCESS_POINT)},
            ):
                guest_ap = parse_access_point(text)
            if text := await self._async_post_xml("cbGetNatPortMapping.xml", {}):
                port_mappings = parse_port_mappings(text)
            if text := await self._async_post_xml("cbGetUpnpCfg.xml", {}):
                upnp_enabled = parse_upnp(text)
            if text := await self._async_post_xml("cbGetSyslog.xml", {}):
                syslog = parse_syslog(text)
            if text := await self._async_post_xml("cbGetVoiceLine.xml", {}):
                voice_line = parse_voice_line(text)

        return RouterStatus(
            wifi_clients=wifi_clients,
            radios=radios,
            summary=summary,
            fiber=fiber,
            wan_interfaces=wan_interfaces,
            statistics=statistics,
            guest_ap=guest_ap,
            port_mappings=port_mappings,
            upnp_enabled=upnp_enabled,
            syslog=syslog,
            voice_line=voice_line,
            iot_install=iot_install,
        )

    async def _async_ensure_session(self) -> None:
        """Ensure an authenticated session exists."""
        if self._cookies:
            return
        cookies, login_page = await self._async_login()
        if not cookies and _looks_like_login_page(login_page):
            raise InvalidAuthError("The router rejected the supplied password")
        self._cookies = cookies

    async def _async_get_page(self, page: str) -> str | None:
        """GET an ASP page using the current session and return its body, or None."""
        if not self._cookies:
            return None
        headers = self._cookie_headers(self._cookies)
        try:
            async with self._session.get(
                f"{self._base_url}/{page}",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=15),
                allow_redirects=True,
            ) as response:
                body = await _read_text(response)
                self.captures[page] = Capture(status=response.status, body=body)
                if response.status >= 400:
                    _LOGGER.debug("%s returned HTTP %s", page, response.status)
                    return None
                return body
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            self.captures[page] = Capture(error=type(err).__name__)
            _LOGGER.debug("Could not read %s: %s", page, err)
            return None

    async def _async_session_key(self, page: str) -> tuple[str, str]:
        """Fetch an ASP page (re-logging in if needed) and extract sessionKey."""
        await self._async_ensure_session()
        text = await self._async_get_page(page)
        key = page_var(text, "sessionKey") if text else None
        if not key:
            self._cookies = {}
            await self._async_ensure_session()
            text = await self._async_get_page(page)
            key = page_var(text, "sessionKey") if text else None
        if not text or not key:
            raise RouterParseError(f"Could not obtain sessionKey from {page}")
        return key, text

    async def _async_wifi_wl(self, script: str, query: list[tuple[str, str]]) -> None:
        """Execute a router Wi-Fi control CGI GET request."""
        qs = "&".join(f"{k}={v}" for k, v in query)
        headers = self._cookie_headers(self._cookies)
        try:
            async with self._session.get(
                f"{self._base_url}/cgi-bin/{script}?{qs}",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=15),
                allow_redirects=True,
            ) as response:
                await response.read()
                if response.status >= 400:
                    raise CannotConnectError(
                        f"{script} returned HTTP {response.status}"
                    )
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            raise CannotConnectError(f"Failed to call {script}: {err}") from err

    async def async_reboot(self) -> None:
        """Reboot the router via /cgi-bin/cbReboot.xml."""
        key, _ = await self._async_session_key("te_wifi.asp")
        text = await self._async_post_xml("cbReboot.xml", {"sessionKey": key})
        if not text or "<Result>0</Result>" not in text.replace(" ", ""):
            raise RouterParseError("Router did not confirm reboot")
        self._cookies = {}

    async def async_start_iot_install(self, seconds: int = IOT_DEFAULT_SECONDS) -> None:
        """Open the router's 2.4 GHz IoT pairing window."""
        if not IOT_MIN_SECONDS <= seconds <= IOT_MAX_SECONDS:
            raise ValueError(
                f"IoT install window must be {IOT_MIN_SECONDS}-{IOT_MAX_SECONDS} s"
            )
        await self._async_set_iot(1, seconds)

    async def async_cancel_iot_install(self) -> None:
        """Cancel an active IoT pairing window."""
        await self._async_set_iot(0, 0)

    async def _async_set_iot(self, state: int, seconds: int) -> None:
        key, page = await self._async_session_key("te_wifi.asp")
        await self._async_wifi_wl(
            "te_wifi.wl",
            [
                ("wlSsidIdx", "0"),
                ("tef_assoc_state", str(state)),
                ("tef_assoc_timeout_sec", str(seconds)),
                ("unitNum", page_var(page, "unitNum") or "0"),
                ("sessionKey", key),
                ("curWebPage", "/te_wifi.asp"),
            ],
        )

    async def async_set_guest_wifi(self, enabled: bool) -> None:
        """Enable or disable guest Wi-Fi, preserving SSID, auth mode and key."""
        key, page = await self._async_session_key("te_wifi_guest.asp")
        ssid = page_var(page, "wifiSSIDName")
        auth = page_var(page, "wifiAuthMode")
        psk = page_var(page, "wpaPskKey")
        if not ssid or not auth:
            raise RouterParseError("Guest Wi-Fi page missing SSID or security mode")
        if auth in ("00", "02"):
            raise RouterParseError(f"Guest security mode {auth} is not supported")
        if not psk or not 8 <= len(psk) <= 63:
            raise RouterParseError("Guest Wi-Fi key missing; refusing to overwrite it")
        query = [
            ("wlSsidIdx", "1"),
            (
                "ssid_id",
                page_var(page, "ssid_id") or str(GUEST_ACCESS_POINT),
            ),
            (
                "acc_pt_id",
                page_var(page, "acc_pt_id") or str(GUEST_ACCESS_POINT),
            ),
            ("wlSsid", quote(ssid, safe="-_.!~*'()")),
            ("wlAuthMode", auth),
            ("wlWpaPsk", quote(encode_router_value(psk), safe="-_.!~*'()")),
            ("wlEnbl", "1" if enabled else "0"),
            ("wlSyncNvram", "1"),
            ("unitNum", page_var(page, "unitNum") or "0"),
            ("sessionKey", key),
            ("curWebPage", "/te_wifi_guest.asp"),
        ]
        await self._async_wifi_wl("te_wifi_guest.wl", query)

    async def _async_post_xml(self, endpoint: str, data: dict[str, str]) -> str | None:
        """POST to an XML status endpoint and return its body, or None."""
        if not self._cookies:
            return None
        key = endpoint + "".join(f"?{k}={v}" for k, v in data.items())
        headers = {
            **self._cookie_headers(self._cookies),
            "X-Requested-With": "XMLHttpRequest",
        }
        try:
            async with self._session.post(
                f"{self._base_url}/cgi-bin/{endpoint}",
                headers=headers,
                data=data,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as response:
                body = await _read_text(response)
                self.captures[key] = Capture(status=response.status, body=body)
                if response.status >= 400:
                    _LOGGER.debug("%s returned HTTP %s", endpoint, response.status)
                    return None
                return body
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            self.captures[key] = Capture(error=type(err).__name__)
            _LOGGER.debug("Could not read %s: %s", endpoint, err)
            return None

    async def _async_login(self) -> tuple[dict[str, str], str]:
        """Start a new router session and return its cookies and login page."""
        cookies = await self._async_initial_cookies()
        headers = self._cookie_headers(cookies)

        try:
            async with self._session.post(
                f"{self._base_url}/cgi-bin/te_acceso_router.cgi",
                headers=headers,
                data={
                    "loginUsername": encode_router_value("1234"),
                    "loginPassword": encode_router_value(self._password),
                },
                timeout=aiohttp.ClientTimeout(total=15),
                allow_redirects=True,
            ) as response:
                login_page = await _read_text(response)
                self.captures[LOGIN_PAGE] = Capture(
                    status=response.status,
                    body=login_page,
                    cookie_names=tuple(sorted(response.cookies)),
                )
                if response.status >= 400:
                    raise CannotConnectError(
                        f"Router login returned HTTP {response.status}"
                    )
                cookies.update(self._response_cookies(response))
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            raise CannotConnectError(
                "Could not submit credentials to the router"
            ) from err
        return cookies, login_page

    async def _async_get_map_page(self, cookies: dict[str, str]) -> str:
        """Return the local-network map page for the given session cookies."""
        headers = self._cookie_headers(cookies)
        try:
            async with self._session.get(
                f"{self._base_url}/te_mapa_red_local.asp",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=15),
                allow_redirects=True,
            ) as response:
                page = await _read_text(response)
                self.captures[MAP_PAGE] = Capture(status=response.status, body=page)
                if response.status >= 400:
                    raise CannotConnectError(
                        f"Network map returned HTTP {response.status}"
                    )
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            self.captures[MAP_PAGE] = Capture(error=type(err).__name__)
            raise CannotConnectError(
                "Could not retrieve the router network map"
            ) from err
        return page

    async def async_test_credentials(self) -> None:
        """Raise a typed exception unless credentials and parser both work."""
        await self.async_get_devices()

    async def async_close(self) -> None:
        """Close the private HTTP session."""
        await self._session.close()

    async def _async_initial_cookies(self) -> dict[str, str]:
        try:
            async with self._session.get(
                self._base_url,
                timeout=aiohttp.ClientTimeout(total=15),
                allow_redirects=True,
            ) as response:
                await response.read()
                if response.status >= 400:
                    raise CannotConnectError(
                        f"Router landing page returned HTTP {response.status}"
                    )
                return self._response_cookies(response)
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            raise CannotConnectError("Could not connect to the router") from err

    @staticmethod
    def _response_cookies(response: aiohttp.ClientResponse) -> dict[str, str]:
        return {name: morsel.value for name, morsel in response.cookies.items()}

    @staticmethod
    def _cookie_headers(cookies: dict[str, str]) -> dict[str, str]:
        if not cookies:
            return {}
        return {"Cookie": "; ".join(f"{key}={value}" for key, value in cookies.items())}


def _looks_like_login_page(page: str) -> bool:
    lowered = page.lower()
    return any(marker.lower() in lowered for marker in _LOGIN_MARKERS)


def _authentication_failed(map_page: str, login_page: str) -> bool:
    """
    Return whether the router redirected an unauthenticated client to login.

    Authenticated map pages on the RTF8316VW still contain references to the
    login endpoint, so login markers are only meaningful when deviceData is
    absent from the map response.
    """
    return "deviceData" not in map_page and (
        _looks_like_login_page(map_page) or _looks_like_login_page(login_page)
    )
