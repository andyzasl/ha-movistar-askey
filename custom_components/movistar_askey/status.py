"""Parsers for the router's XML status endpoints."""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from enum import StrEnum

BAND_24GHZ = "2.4 GHz"
BAND_5GHZ = "5 GHz"

# XML 1.0 forbids most C0 control characters; the router emits some raw
# (e.g. <OnuRegId> in cbGetGPONInfo), so they are dropped before parsing.
_INVALID_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_VAR_PATTERN = r"var\s+{name}\s*=\s*(?:htmlDecode\()?'([^']*)'"


class WanRole(StrEnum):
    """Movistar Spain WAN VLAN roles."""

    INTERNET = "internet"
    VOICE = "voice"
    IPTV = "iptv"
    OTHER = "other"


VLAN_ROLES: dict[int, WanRole] = {
    6: WanRole.INTERNET,
    3: WanRole.VOICE,
    2: WanRole.IPTV,
}

# dpm_cfg_wifi_id / dpm_cfg_wifi_0i used by the router for each radio.
RADIO_BANDS: dict[int, str] = {0: BAND_24GHZ, 1: BAND_5GHZ}

# opr_bandwidth codes. 1 (2.4 GHz, 20 MHz) and 3 (5 GHz, 80 MHz) were
# confirmed on an RTF8316VW; 2 and 4 follow the same sequence.
_BANDWIDTH_MHZ: dict[str, int] = {"1": 20, "2": 40, "3": 80, "4": 160}

# Access points 0 (2.4 GHz) and 1 (5 GHz) carry the main SSID on an RTF8316VW.
_MAIN_ACCESS_POINT_IDS = frozenset({0, 1})


@dataclass(frozen=True, slots=True)
class WifiClient:
    """A Wi-Fi station associated with one of the router's access points."""

    mac: str
    band: str
    ap_id: int | None
    rssi: int | None
    link_rate: str
    standard: str
    associated_seconds: int | None

    @property
    def access_point(self) -> str:
        """Return a readable name for the router access point."""
        if self.ap_id is None or self.ap_id in _MAIN_ACCESS_POINT_IDS:
            return f"Router {self.band}"
        return f"Router {self.band} (AP {self.ap_id})"


@dataclass(frozen=True, slots=True)
class RadioInfo:
    """Operational state of one router radio."""

    band: str
    enabled: bool
    channel: int | None
    bandwidth_mhz: int | None


@dataclass(frozen=True, slots=True)
class RepeaterInfo:
    """Mesh repeater status reported by the router."""

    connected: bool
    backhaul_band: str | None = None
    upstream_bssid: str | None = None
    agent_mac: str | None = None


@dataclass(frozen=True, slots=True)
class RouterSummary:
    """System summary reported by the router."""

    uptime_seconds: int | None
    cpu_usage: int | None
    memory_usage: int | None
    firmware: str
    hardware: str
    model: str
    temp_soc: float | None = None
    temp_wifi_24: float | None = None
    temp_wifi_5: float | None = None
    optical_rx_power: float | None = None
    optical_tx_power: float | None = None
    public_ip: str | None = None
    internet_status: str | None = None
    pppoe_status: str | None = None
    iptv_status: str | None = None
    voip_status: str | None = None
    sip_status: str | None = None
    load_1: float | None = None
    load_5: float | None = None
    load_15: float | None = None


@dataclass(frozen=True, slots=True)
class FiberInfo:
    """GPON optical transceiver diagnostics from cbGetGPONInfo.xml."""

    rx_power_dbm: float
    tx_power_dbm: float
    temperature_c: float
    voltage_v: float
    bias_current_ma: float
    onu_state: int | None
    pon_uptime_s: int | None
    rx_power_low_dbm: float | None = None
    rx_power_high_dbm: float | None = None


@dataclass(frozen=True, slots=True)
class WanInterface:
    """One WAN VLAN interface from cbGetWanIPIntf.xml."""

    name: str
    vlan: int
    role: WanRole
    connected: bool
    ipv4: str | None
    gateway: str | None


@dataclass(frozen=True, slots=True)
class InterfaceCounters:
    """Link state and 32-bit byte/packet counters from cbGetStatistic.xml."""

    name: str
    up: bool
    rx_bytes: int
    tx_bytes: int
    rx_packets: int
    tx_packets: int


@dataclass(frozen=True, slots=True)
class Statistics:
    """Ethernet port and IP interface counters."""

    ethernet: list[InterfaceCounters] = field(default_factory=list)
    ip_interfaces: list[InterfaceCounters] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class AccessPoint:
    """Wi-Fi access point configuration (secrets excluded)."""

    index: int | None
    radio: int | None
    ssid: str
    enabled: bool
    up: bool
    hidden: bool
    isolated: bool


@dataclass(frozen=True, slots=True)
class PortMapping:
    """NAT port forwarding rule from cbGetNatPortMapping.xml."""

    description: str
    enabled: bool
    internal_ip: str
    external_port_min: int | None
    external_port_max: int | None
    protocol: int | None


@dataclass(frozen=True, slots=True)
class SyslogConfig:
    """Syslog configuration from cbGetSyslog.xml."""

    enabled: bool
    mode: int | None
    remote_server: str
    remote_port: int


@dataclass(frozen=True, slots=True)
class VoiceLine:
    """Router VoIP line status from cbGetVoiceLine.xml."""

    enabled: bool
    status: str
    call_status: str


@dataclass(frozen=True, slots=True)
class IotInstall:
    """2.4 GHz IoT pairing window status from te_wifi.asp."""

    active: bool
    remaining_s: int


def _root(xml_text: str) -> ET.Element | None:
    """Return the XML root when the router reports success, otherwise None."""
    try:
        root = ET.fromstring(_INVALID_XML_CHARS.sub("", xml_text).strip())
    except ET.ParseError, ValueError:
        return None
    if (root.findtext(".//Result") or "").strip() != "0":
        return None
    return root


def _int(value: str | None) -> int | None:
    try:
        return int(float((value or "").strip())) if (value or "").strip() else None
    except ValueError:
        return None


def _float(value: str | None) -> float | None:
    try:
        return float((value or "").strip()) if (value or "").strip() else None
    except ValueError:
        return None


def _ip(value: str | None) -> str | None:
    cleaned = (value or "").strip()
    return cleaned if cleaned and cleaned not in ("0.0.0.0", "::") else None


def parse_associations(xml_text: str, band: str) -> dict[str, WifiClient]:
    """Parse cbListWifiAccPtAssociation.xml into stations keyed by MAC address."""
    root = _root(xml_text)
    if root is None:
        return {}

    clients: dict[str, WifiClient] = {}
    for group in root.iter("wifi_association_group"):
        ap_id = _int(group.findtext("dpm_cfg_wifi_acc_pt_id"))
        for station in group.iter("rtm_cfg_wifi_association"):
            mac = (station.findtext("mac_addr") or "").strip().upper()
            if not mac or station.findtext("is_wds_peer") == "1":
                continue
            clients[mac] = WifiClient(
                mac=mac,
                band=band,
                ap_id=ap_id,
                rssi=_int(station.findtext("rssi")),
                link_rate=(station.findtext("link_rate") or "").strip(),
                standard=(station.findtext("standard") or "").strip(),
                associated_seconds=_int(station.findtext("associated_time")),
            )
    return clients


def parse_radio(xml_text: str, band: str) -> RadioInfo | None:
    """Parse cbGetWifi.xml for one radio."""
    root = _root(xml_text)
    if root is None:
        return None
    return RadioInfo(
        band=band,
        enabled=root.findtext(".//radio_opr_status") == "1",
        channel=_int(root.findtext(".//opr_channel")),
        bandwidth_mhz=_BANDWIDTH_MHZ.get(
            (root.findtext(".//opr_bandwidth") or "").strip()
        ),
    )


def parse_summary(xml_text: str) -> RouterSummary | None:
    """Parse cbGetSummary.xml."""
    root = _root(xml_text)
    if root is None:
        return None
    return RouterSummary(
        uptime_seconds=_int(root.findtext(".//SysUptime")),
        cpu_usage=_int(root.findtext(".//CpuUsage")),
        memory_usage=_int(root.findtext(".//MemUsage")),
        firmware=(root.findtext(".//SWVersion") or "").strip(),
        hardware=(root.findtext(".//HWVersion") or "").strip(),
        model=(root.findtext(".//ModelName") or "").strip(),
        load_1=_float(root.findtext(".//AvgLoad1")),
        load_5=_float(root.findtext(".//AvgLoad5")),
        load_15=_float(root.findtext(".//AvgLoad15")),
    )


def parse_gpon(xml_text: str) -> FiberInfo | None:
    """Parse cbGetGPONInfo.xml."""
    root = _root(xml_text)
    if root is None:
        return None
    rx_power = _float(root.findtext(".//OpticalRxPower"))
    tx_power = _float(root.findtext(".//OpticalTxPower"))
    temp = _float(root.findtext(".//OpticalTemperature"))
    voltage = _float(root.findtext(".//OpticalVoltage"))
    bias = _float(root.findtext(".//OpticalBiasCurrent"))
    if (
        rx_power is None
        and tx_power is None
        and temp is None
        and voltage is None
        and bias is None
    ):
        return None
    return FiberInfo(
        rx_power_dbm=rx_power or 0.0,
        tx_power_dbm=tx_power or 0.0,
        temperature_c=temp or 0.0,
        voltage_v=voltage or 0.0,
        bias_current_ma=bias or 0.0,
        onu_state=_int(
            root.findtext(".//OnuStatus") or root.findtext(".//OmciGponState")
        ),
        pon_uptime_s=_int(root.findtext(".//OmciPonUpTime")),
        rx_power_low_dbm=_float(root.findtext(".//OmciRxPowerLowerThreshold")),
        rx_power_high_dbm=_float(root.findtext(".//OmciRxPowerUpperThreshold")),
    )


def parse_wan_interfaces(xml_text: str) -> list[WanInterface]:
    """Parse cbGetWanIPIntf.xml."""
    root = _root(xml_text)
    if root is None:
        return []
    wans: list[WanInterface] = []
    for row in root.iter("mll_wanconn_data"):
        vlan = _int(row.findtext("vlanid"))
        vlan_id = vlan if vlan is not None else -1
        wans.append(
            WanInterface(
                name=(row.findtext("name") or "").strip(),
                vlan=vlan_id,
                role=VLAN_ROLES.get(vlan_id, WanRole.OTHER),
                connected=(
                    (row.findtext("opr_status") or "").strip() == "1"
                    and (row.findtext("ipv4_opr_status") or "").strip() == "1"
                ),
                ipv4=_ip(row.findtext("dis_ipv4_addr")),
                gateway=_ip(row.findtext("dis_ipv4_gw")),
            )
        )
    return wans


def _parse_counters(row: ET.Element) -> InterfaceCounters:
    opr = (row.findtext("opr_status") or row.findtext("opr_state") or "").strip()
    return InterfaceCounters(
        name=(row.findtext("name") or "").strip(),
        up=opr == "1",
        rx_bytes=_int(row.findtext("rx_byte")) or 0,
        tx_bytes=_int(row.findtext("tx_byte")) or 0,
        rx_packets=_int(row.findtext("rx_pkt")) or 0,
        tx_packets=_int(row.findtext("tx_pkt")) or 0,
    )


def parse_statistics(xml_text: str) -> Statistics | None:
    """Parse cbGetStatistic.xml."""
    root = _root(xml_text)
    if root is None:
        return None
    return Statistics(
        ethernet=[_parse_counters(r) for r in root.iter("dpm_cfg_eth")],
        ip_interfaces=[_parse_counters(r) for r in root.iter("rtm_cfg_ip_intf")],
    )


def parse_access_point(xml_text: str) -> AccessPoint | None:
    """Parse cbGetWifiAccPt.xml (secrets excluded)."""
    root = _root(xml_text)
    if root is None:
        return None
    row = next(iter(root.iter("dpm_cfg_wifi_acc_pt")), None)
    if row is None:
        return None
    return AccessPoint(
        index=_int(row.findtext("dpm_cfg_wifi_acc_pt_id")),
        radio=_int(row.findtext("dpm_cfg_wifi_id")),
        ssid=(row.findtext("ssid") or "").strip(),
        enabled=(row.findtext("adm_state") or "").strip() == "1",
        up=(row.findtext("opr_status") or "").strip() == "1",
        hidden=(row.findtext("ssid_hide") or "").strip() == "1",
        isolated=(row.findtext("isolation") or "").strip() == "1",
    )


def parse_port_mappings(xml_text: str) -> list[PortMapping]:
    """Parse cbGetNatPortMapping.xml."""
    root = _root(xml_text)
    if root is None:
        return []
    return [
        PortMapping(
            description=(row.findtext("desc") or "").strip(),
            enabled=(row.findtext("adm_state") or "").strip() == "1",
            internal_ip=(row.findtext("int_ip_addr") or "").strip(),
            external_port_min=_int(row.findtext("ext_l4_port_min_value")),
            external_port_max=_int(row.findtext("ext_l4_port_max_value")),
            protocol=_int(row.findtext("l4_protocol_value")),
        )
        for row in root.iter("rtm_cfg_nat_port_mapping")
    ]


def parse_upnp(xml_text: str) -> bool | None:
    """Parse cbGetUpnpCfg.xml."""
    root = _root(xml_text)
    if root is None:
        return None
    row = next(iter(root.iter("upnp_cfg")), None)
    if row is None:
        return None
    return (row.findtext("adm_state") or "").strip() == "1"


def parse_syslog(xml_text: str) -> SyslogConfig | None:
    """Parse cbGetSyslog.xml."""
    root = _root(xml_text)
    if root is None:
        return None
    row = next(iter(root.iter("syslog_module_info")), None)
    if row is None:
        return None
    return SyslogConfig(
        enabled=(row.findtext("syslog_enable") or "").strip() == "1",
        mode=_int(row.findtext("syslog_mode")),
        remote_server=(row.findtext("remote_svr") or "").strip(),
        remote_port=_int(row.findtext("remote_port")) or 514,
    )


def parse_voice_line(xml_text: str) -> VoiceLine | None:
    """Parse cbGetVoiceLine.xml."""
    root = _root(xml_text)
    if root is None:
        return None
    row = next(iter(root.iter("tr104_issue1_vp_line")), None)
    if row is None:
        return None
    return VoiceLine(
        enabled=(row.findtext("adm_state") or "").strip() == "1",
        status=(row.findtext("clt_status") or "").strip(),
        call_status=(row.findtext("call_status") or "").strip(),
    )


def page_var(page: str, name: str) -> str | None:
    """Return a ``var name = '...'`` string from an ASP page, HTML-decoded."""
    match = re.search(_VAR_PATTERN.format(name=re.escape(name)), page)
    return html.unescape(match.group(1)) if match else None


def page_vars(page: str, name: str) -> list[str]:
    """Return all ``var name = '...'`` strings in an ASP page."""
    return [
        html.unescape(v)
        for v in re.findall(_VAR_PATTERN.format(name=re.escape(name)), page)
    ]


def parse_iot_install(page: str) -> IotInstall | None:
    """Parse IoT pairing window state from te_wifi.asp."""
    states = page_vars(page, "tef_assoc_state")
    times = page_vars(page, "tef_assoc_time_left")
    if not states and not times:
        return None
    remaining = max((_int(v) or 0 for v in times), default=0)
    return IotInstall(active="1" in states and remaining > 0, remaining_s=remaining)
