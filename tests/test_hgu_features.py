"""Tests for HGU features (GPON, WAN, traffic, controls, scheduled reboot)."""

from __future__ import annotations

from datetime import UTC, datetime, time
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.movistar_askey import (
    binary_sensor,
    button,
    select,
    sensor,
    switch,
)
from custom_components.movistar_askey import time as time_platform
from custom_components.movistar_askey.const import (
    DOMAIN,
    EVENT_WAN_IP_CHANGED,
    REBOOT_DAY_DAILY,
)
from custom_components.movistar_askey.coordinator import MovistarAskeyCoordinator
from custom_components.movistar_askey.router import (
    MovistarAskeyClient,
    RouterParseError,
)
from custom_components.movistar_askey.status import (
    WanRole,
    parse_access_point,
    parse_gpon,
    parse_iot_install,
    parse_port_mappings,
    parse_statistics,
    parse_summary,
    parse_syslog,
    parse_upnp,
    parse_voice_line,
    parse_wan_interfaces,
)
from custom_components.movistar_askey.traffic import WRAP_32, TrafficAccumulator


def test_parse_gpon_strips_control_chars() -> None:
    """parse_gpon handles raw C0 control chars in OnuRegId and parses thresholds."""
    xml = (
        "<Response><cbGetGPONInfo>"
        "<OnuRegId>\x01\x02</OnuRegId>"
        "<OpticalRxPower>-19.52</OpticalRxPower>"
        "<OpticalTxPower>2.41</OpticalTxPower>"
        "<OpticalTemperature>42.5</OpticalTemperature>"
        "<OpticalVoltage>3.285</OpticalVoltage>"
        "<OpticalBiasCurrent>12.4</OpticalBiasCurrent>"
        "<OnuStatus>5</OnuStatus>"
        "<OmciPonUpTime>7200</OmciPonUpTime>"
        "<OmciRxPowerLowerThreshold>-28.0</OmciRxPowerLowerThreshold>"
        "<OmciRxPowerUpperThreshold>-8.0</OmciRxPowerUpperThreshold>"
        "<Result>0</Result></cbGetGPONInfo></Response>"
    )
    info = parse_gpon(xml)
    assert info is not None
    assert info.rx_power_dbm == -19.52
    assert info.tx_power_dbm == 2.41
    assert info.temperature_c == 42.5
    assert info.voltage_v == 3.285
    assert info.bias_current_ma == 12.4
    assert info.onu_state == 5
    assert info.pon_uptime_s == 7200
    assert info.rx_power_low_dbm == -28.0
    assert info.rx_power_high_dbm == -8.0


def test_parse_wan_interfaces_and_statistics() -> None:
    """parse_wan_interfaces and parse_statistics decode VLAN roles and ports."""
    wan_xml = (
        "<Response><cbGetWanIPIntf>"
        "<mll_wanconn_data><name>ppp0.1</name><vlanid>6</vlanid>"
        "<opr_status>1</opr_status><ipv4_opr_status>1</ipv4_opr_status>"
        "<dis_ipv4_addr>80.1.2.3</dis_ipv4_addr><dis_ipv4_gw>80.1.2.1</dis_ipv4_gw>"
        "</mll_wanconn_data>"
        "<mll_wanconn_data><name>veip0.2</name><vlanid>3</vlanid>"
        "<opr_status>1</opr_status><ipv4_opr_status>1</ipv4_opr_status>"
        "<dis_ipv4_addr>10.20.30.40</dis_ipv4_addr><dis_ipv4_gw>0.0.0.0</dis_ipv4_gw>"
        "</mll_wanconn_data>"
        "<Result>0</Result></cbGetWanIPIntf></Response>"
    )
    wans = parse_wan_interfaces(wan_xml)
    assert len(wans) == 2
    assert wans[0].role == WanRole.INTERNET
    assert wans[0].connected is True
    assert wans[0].ipv4 == "80.1.2.3"
    assert wans[1].role == WanRole.VOICE
    assert wans[1].gateway is None

    stat_xml = (
        "<Response><cbGetStatistic>"
        "<dpm_cfg_eth><name>eth0.1</name><opr_status>1</opr_status>"
        "<rx_byte>1000</rx_byte><tx_byte>500</tx_byte></dpm_cfg_eth>"
        "<rtm_cfg_ip_intf><name>ppp0.1</name><opr_state>1</opr_state>"
        "<rx_byte>2048</rx_byte><tx_byte>1024</tx_byte></rtm_cfg_ip_intf>"
        "<Result>0</Result></cbGetStatistic></Response>"
    )
    stats = parse_statistics(stat_xml)
    assert stats is not None
    assert len(stats.ethernet) == 1
    assert stats.ethernet[0].name == "eth0.1"
    assert stats.ethernet[0].up is True
    assert stats.ip_interfaces[0].rx_bytes == 2048


def test_parse_config_and_summary_load_averages() -> None:
    """parse_summary, access_point, port_mappings, upnp, syslog, voice_line, iot."""
    summary = parse_summary(
        "<Response><cbGetSummary><SysUptime>100</SysUptime>"
        "<CpuUsage>12</CpuUsage><MemUsage>45</MemUsage>"
        "<AvgLoad1>0.25</AvgLoad1><AvgLoad5>0.18</AvgLoad5><AvgLoad15>0.10</AvgLoad15>"
        "<Result>0</Result></cbGetSummary></Response>"
    )
    assert summary is not None
    assert summary.load_1 == 0.25
    assert summary.load_5 == 0.18
    assert summary.load_15 == 0.10

    ap = parse_access_point(
        "<Response><cbGetWifiAccPt><dpm_cfg_wifi_acc_pt>"
        "<dpm_cfg_wifi_acc_pt_id>2</dpm_cfg_wifi_acc_pt_id>"
        "<dpm_cfg_wifi_id>0</dpm_cfg_wifi_id><ssid>GuestNet</ssid>"
        "<adm_state>1</adm_state><opr_status>1</opr_status>"
        "<ssid_hide>0</ssid_hide><isolation>1</isolation>"
        "</dpm_cfg_wifi_acc_pt><Result>0</Result></cbGetWifiAccPt></Response>"
    )
    assert ap is not None
    assert ap.ssid == "GuestNet"
    assert ap.enabled is True
    assert ap.isolated is True

    mappings = parse_port_mappings(
        "<Response><cbGetNatPortMapping><rtm_cfg_nat_port_mapping>"
        "<desc>Web</desc><adm_state>1</adm_state><int_ip_addr>192.168.1.50</int_ip_addr>"
        "<ext_l4_port_min_value>443</ext_l4_port_min_value>"
        "<ext_l4_port_max_value>443</ext_l4_port_max_value>"
        "<l4_protocol_value>6</l4_protocol_value>"
        "</rtm_cfg_nat_port_mapping><Result>0</Result></cbGetNatPortMapping></Response>"
    )
    assert len(mappings) == 1
    assert mappings[0].external_port_min == 443

    assert (
        parse_upnp(
            "<Response><cbGetUpnpCfg><upnp_cfg><adm_state>1</adm_state>"
            "</upnp_cfg><Result>0</Result></cbGetUpnpCfg></Response>"
        )
        is True
    )
    syslog = parse_syslog(
        "<Response><cbGetSyslog><syslog_module_info><syslog_enable>1</syslog_enable>"
        "<syslog_mode>2</syslog_mode><remote_svr>192.168.1.10</remote_svr>"
        "<remote_port>514</remote_port></syslog_module_info>"
        "<Result>0</Result></cbGetSyslog></Response>"
    )
    assert syslog is not None
    assert syslog.enabled is True
    assert syslog.mode == 2

    voice = parse_voice_line(
        "<Response><cbGetVoiceLine><tr104_issue1_vp_line><adm_state>1</adm_state>"
        "<clt_status>Up</clt_status><call_status>Idle</call_status>"
        "</tr104_issue1_vp_line><Result>0</Result></cbGetVoiceLine></Response>"
    )
    assert voice is not None
    assert voice.status == "Up"

    iot = parse_iot_install(
        "var tef_assoc_state = '0'; var tef_assoc_time_left = '0';\n"
        "var tef_assoc_state = '1'; var tef_assoc_time_left = '420';"
    )
    assert iot is not None
    assert iot.active is True
    assert iot.remaining_s == 420


def test_traffic_accumulator_wrap_reboot_and_restore() -> None:
    """TrafficAccumulator handles 32-bit wraps, reboots, and state restore."""
    acc = TrafficAccumulator(max_bps=1_000_000_000)
    assert acc.update(1000, elapsed_s=None, rebooted=False) == 0
    assert acc.update(2500, elapsed_s=30.0, rebooted=False) == 1500
    assert acc.total == 1500

    # Simulate 32-bit wrap
    acc.last_raw = WRAP_32 - 500
    delta = acc.update(300, elapsed_s=30.0, rebooted=False)
    assert delta == 800
    assert acc.total == 2300

    # Simulate reboot reset
    assert acc.update(120, elapsed_s=30.0, rebooted=True) == 120
    assert acc.total == 2420

    # Restore state
    restored = TrafficAccumulator.from_state(acc.as_state(), max_bps=1_000_000_000)
    assert restored.total == 2420
    assert restored.last_raw == 120


def test_traffic_accumulator_64bit_counters_and_reset() -> None:
    """TrafficAccumulator handles 64-bit counters without negative wrap deltas."""
    acc = TrafficAccumulator(max_bps=10_000_000_000)
    base_64 = 229_502_999_566
    assert acc.update(base_64, elapsed_s=None, rebooted=False) == 0
    assert acc.update(base_64 + 500_000, elapsed_s=30.0, rebooted=False) == 500_000
    assert acc.total == 500_000

    # Decrease from a 64-bit value with rebooted=False must not add a negative delta
    assert acc.update(1_000, elapsed_s=30.0, rebooted=False) == 0
    assert acc.total == 500_000
    assert acc.last_raw == 1_000

    # Decrease from a 64-bit value with rebooted=True counts from 0
    acc.last_raw = base_64
    assert acc.update(2_500, elapsed_s=30.0, rebooted=True) == 2_500
    assert acc.total == 502_500

    # Negative raw values are ignored
    assert acc.update(-1, elapsed_s=30.0, rebooted=False) == 0
    assert acc.total == 502_500


@pytest.mark.anyio
async def test_client_controls_guest_wifi_refuses_wep_and_missing_key() -> None:
    """Guest Wi-Fi control refuses WEP or missing PSK without writing."""
    client = MovistarAskeyClient(MagicMock(), "192.168.1.1", "secret")
    client._async_session_key = AsyncMock(  # type: ignore[method-assign]
        return_value=(
            "key123",
            "var wifiSSIDName = 'Guest'; var wifiAuthMode = '00'; "
            "var wpaPskKey = '12345678';",
        )
    )
    with pytest.raises(RouterParseError, match="not supported"):
        await client.async_set_guest_wifi(True)

    client._async_session_key = AsyncMock(  # type: ignore[method-assign]
        return_value=(
            "key123",
            "var wifiSSIDName = 'Guest'; var wifiAuthMode = '04'; var wpaPskKey = '';",
        )
    )
    with pytest.raises(RouterParseError, match="missing"):
        await client.async_set_guest_wifi(True)


@pytest.mark.anyio
async def test_client_reboot_and_iot_controls() -> None:
    """Reboot and IoT install controls send expected CGI calls."""
    client = MovistarAskeyClient(MagicMock(), "192.168.1.1", "secret")
    client._cookies = {"_httpdSessionId_": "abc"}
    client._async_session_key = AsyncMock(  # type: ignore[method-assign]
        return_value=("sess42", "var unitNum = '0';")
    )
    client._async_post_xml = AsyncMock(  # type: ignore[method-assign]
        return_value="<Response><cbReboot><Result>0</Result></cbReboot></Response>"
    )
    await client.async_reboot()
    assert client._cookies == {}

    client._async_wifi_wl = AsyncMock()  # type: ignore[method-assign]
    await client.async_start_iot_install(600)
    client._async_wifi_wl.assert_awaited_once()
    await client.async_cancel_iot_install()
    assert client._async_wifi_wl.await_count == 2


@pytest.mark.anyio
async def test_coordinator_wan_ip_changed_and_scheduled_reboot() -> None:
    """Coordinator fires wan_ip_changed and runs scheduled reboot on matching day."""
    hass = MagicMock()
    entry = MagicMock()
    entry.entry_id = "entry1"
    entry.unique_id = "entry1"
    entry.data = {"host": "192.168.1.1", "password": "pw"}
    entry.options = {}

    client = MagicMock(spec=MovistarAskeyClient)
    coord = MovistarAskeyCoordinator(
        hass=hass,
        config_entry=entry,
        client=client,
        scan_interval=300,
        consider_home=600,
    )
    coord._store = MagicMock()
    coord._store.async_load = AsyncMock(return_value={})
    coord._store.async_save = AsyncMock()

    # First poll: records initial IP without firing event.
    status_1 = MagicMock(
        summary=None,
        fiber=None,
        wan_interfaces=[
            parse_wan_interfaces(
                "<Response><cbGetWanIPIntf><mll_wanconn_data><name>ppp0.1</name>"
                "<vlanid>6</vlanid><opr_status>1</opr_status><ipv4_opr_status>1</ipv4_opr_status>"
                "<dis_ipv4_addr>1.2.3.4</dis_ipv4_addr></mll_wanconn_data>"
                "<Result>0</Result></cbGetWanIPIntf></Response>"
            )[0]
        ],
        statistics=None,
    )
    client.async_get_status = AsyncMock(return_value=status_1)
    await coord._async_update_status(datetime.now(UTC))
    hass.bus.async_fire.assert_not_called()

    # Second poll: IP changes -> fires event.
    status_2 = MagicMock(
        summary=None,
        fiber=None,
        wan_interfaces=[
            parse_wan_interfaces(
                "<Response><cbGetWanIPIntf><mll_wanconn_data><name>ppp0.1</name>"
                "<vlanid>6</vlanid><opr_status>1</opr_status><ipv4_opr_status>1</ipv4_opr_status>"
                "<dis_ipv4_addr>5.6.7.8</dis_ipv4_addr></mll_wanconn_data>"
                "<Result>0</Result></cbGetWanIPIntf></Response>"
            )[0]
        ],
        statistics=None,
    )
    client.async_get_status = AsyncMock(return_value=status_2)
    await coord._async_update_status(datetime.now(UTC))
    hass.bus.async_fire.assert_called_once_with(
        EVENT_WAN_IP_CHANGED,
        {
            "entry_id": "entry1",
            "role": "internet",
            "previous": "1.2.3.4",
            "current": "5.6.7.8",
        },
    )

    # Scheduled reboot day filter.
    coord.async_reboot = AsyncMock()  # type: ignore[method-assign]
    coord.scheduled_reboot_day = "monday"
    # 2026-11-29 is Sunday (weekday == 6)
    await coord._async_on_scheduled_reboot(datetime(2026, 11, 29, 4, 0, tzinfo=UTC))
    coord.async_reboot.assert_not_awaited()

    coord.scheduled_reboot_day = REBOOT_DAY_DAILY
    await coord._async_on_scheduled_reboot(datetime(2026, 11, 29, 4, 0, tzinfo=UTC))
    coord.async_reboot.assert_awaited_once()
    coord.async_shutdown()


@pytest.mark.anyio
async def test_platforms_setup_buttons_switches_time_select_ports() -> None:
    """New entity platforms set up expected entities cleanly."""
    hass = MagicMock()
    coord = MagicMock(spec=MovistarAskeyCoordinator)
    coord.config_entry = MagicMock()
    coord.config_entry.unique_id = "uid1"
    coord.config_entry.entry_id = "uid1"
    coord.config_entry.data = {"host": "192.168.1.1"}
    coord.config_entry.options = {}
    coord.is_ssh = False
    coord.data = {}
    coord.present = frozenset()
    coord.wans = {}
    coord.ethernet_ports = {
        "eth0.1": parse_statistics(
            "<Response><cbGetStatistic><dpm_cfg_eth><name>eth0.1</name>"
            "<opr_status>1</opr_status></dpm_cfg_eth><Result>0</Result></cbGetStatistic></Response>"
        ).ethernet[0]  # type: ignore[union-attr]
    }
    coord.traffic = {
        role: MagicMock(rx_total=0, tx_total=0, rx_bps=None, tx_bps=None)
        for role in (WanRole.INTERNET, WanRole.VOICE, WanRole.IPTV)
    }
    coord.status = MagicMock(
        summary=None,
        fiber=None,
        guest_ap=None,
        upnp_enabled=True,
        syslog=None,
        voice_line=None,
        iot_install=None,
        port_mappings=[],
        statistics=None,
        radios={},
        wifi_clients={},
        repeater=None,
    )
    coord.scheduled_reboot_enabled = False
    coord.scheduled_reboot_time = time(4, 0)
    coord.scheduled_reboot_day = REBOOT_DAY_DAILY
    coord.async_add_listener = MagicMock(return_value=lambda: None)
    coord.config_entry.runtime_data = coord

    buttons: list = []
    await button.async_setup_entry(hass, coord.config_entry, buttons.extend)
    assert {b.entity_description.key for b in buttons} == {
        "reboot",
        "iot_install_start",
        "iot_install_cancel",
    }

    switches: list = []
    await switch.async_setup_entry(hass, coord.config_entry, switches.extend)
    assert len(switches) == 2

    times: list = []
    await time_platform.async_setup_entry(hass, coord.config_entry, times.extend)
    assert len(times) == 1

    selects: list = []
    await select.async_setup_entry(hass, coord.config_entry, selects.extend)
    assert len(selects) == 1

    binaries: list = []
    await binary_sensor.async_setup_entry(hass, coord.config_entry, binaries.extend)
    assert any(getattr(b, "_port", None) == "eth0.1" for b in binaries)

    sensors: list = []
    await sensor.async_setup_entry(hass, coord.config_entry, sensors.extend)
    sensor_keys = {getattr(s, "translation_key", None) for s in sensors}
    assert {
        "optical_temperature",
        "onu_state",
        "internet_download_total",
        "internet_download_rate",
        "port_mappings",
        "iot_install_remaining",
        "public_ip",
    }.issubset(sensor_keys)
    assert DOMAIN == "movistar_askey"


@pytest.mark.anyio
async def test_reconfigure_preserves_entry_unique_id(monkeypatch) -> None:
    """Reconfiguring router IP preserves the config entry unique_id."""
    from custom_components.movistar_askey import config_flow

    monkeypatch.setattr(config_flow, "_async_validate", AsyncMock())
    flow = config_flow.MovistarAskeyConfigFlow()
    entry = MagicMock()
    entry.data = {"host": "192.168.1.1", "password": "old"}
    flow._get_reconfigure_entry = MagicMock(return_value=entry)  # type: ignore[method-assign]
    flow.async_update_reload_and_abort = MagicMock(return_value={"type": "abort"})  # type: ignore[method-assign]

    await flow.async_step_reconfigure({"host": "192.168.1.2", "password": "new"})
    flow.async_update_reload_and_abort.assert_called_once_with(
        entry,
        title="Movistar Askey Router (192.168.1.2)",
        data={"host": "192.168.1.2", "password": "new"},
    )


@pytest.mark.anyio
async def test_diagnostics_redacts_tracked_devices_and_ssh_key_file(
    monkeypatch,
) -> None:
    """Diagnostics redact tracked_devices MACs and ssh_key_file path."""
    from custom_components.movistar_askey import diagnostics

    hass = MagicMock()
    monkeypatch.setattr(
        diagnostics,
        "async_get_integration",
        AsyncMock(return_value=MagicMock(version="3.2.6")),
    )
    coord = MagicMock()
    coord.client = MagicMock(stats={}, captures={})
    coord.data = {}
    coord.present = frozenset()
    coord.status = MagicMock(wifi_clients={}, radios={}, summary=None)
    coord.last_exception = None
    coord.last_update_success = True
    coord.update_interval.total_seconds.return_value = 300
    coord.consider_home = 600
    coord.consecutive_failures = 0
    coord.last_successful_poll = None

    entry = MagicMock()
    entry.runtime_data = coord
    entry.as_dict.return_value = {
        "data": {"host": "192.168.1.1", "password": "secret"},
        "options": {
            "ssh_password": "sshsecret",
            "ssh_key_file": "/config/.ssh/id_ed25519",
            "tracked_devices": ["AA:BB:CC:DD:EE:FF"],
        },
    }

    result = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
    opts = result["config_entry"]["options"]
    assert opts["ssh_password"] == "**REDACTED**"
    assert opts["ssh_key_file"] == "**REDACTED**"
    assert opts["tracked_devices"] == "**REDACTED**"
    assert result["config_entry"]["data"]["password"] == "**REDACTED**"


def test_device_registry_helpers_modern_ha_api(monkeypatch) -> None:
    """Device helpers use non-deprecated HA 2026.8+ APIs when available."""
    from homeassistant.helpers import device_registry as dr

    from custom_components.movistar_askey.device import (
        device_belongs_to_entry,
        ensure_repeater_device,
        get_client_device,
        get_router_device,
    )

    entry = MagicMock()
    entry.entry_id = "entry1"
    entry.unique_id = "uid1"

    registry = MagicMock()
    registry.async_get_device_by_identifier = MagicMock(return_value="router-dev")
    registry.async_get_device_by_connection = MagicMock(return_value="client-dev")

    monkeypatch.setattr(
        dr.DeviceRegistry,
        "async_get_device_by_identifier",
        lambda self, ident, eid: None,
        raising=False,
    )
    monkeypatch.setattr(
        dr.DeviceRegistry,
        "async_get_device_by_connection",
        lambda self, conn, eid: None,
        raising=False,
    )
    monkeypatch.setattr(
        dr.DeviceEntry,
        "config_entry_id",
        "entry1",
        raising=False,
    )

    assert get_router_device(registry, entry) == "router-dev"
    registry.async_get_device_by_identifier.assert_called_once_with(
        ("movistar_askey", "uid1"), "entry1"
    )
    assert get_client_device(registry, entry, "AA:BB:CC:DD:EE:FF") == "client-dev"
    registry.async_get_device_by_connection.assert_called_once_with(
        (dr.CONNECTION_NETWORK_MAC, "AA:BB:CC:DD:EE:FF"), "entry1"
    )

    dev_entry = MagicMock(config_entry_id="entry1")
    assert device_belongs_to_entry(dev_entry, "entry1") is True
    assert device_belongs_to_entry(dev_entry, "other") is False

    repeater = MagicMock(id="rep-id", via_device_id=None)
    registry.async_get_or_create.return_value = repeater
    registry.async_update_device.return_value = repeater
    ensure_repeater_device(registry, entry, "router-id")
    _, kwargs = registry.async_get_or_create.call_args
    assert "via_device" not in kwargs
    registry.async_update_device.assert_called_once_with(
        "rep-id", via_device_id="router-id"
    )


def test_config_flow_password_fields_use_password_selector() -> None:
    """Router admin password fields in user/reconfigure/reauth use PASSWORD selector."""
    from homeassistant.const import CONF_PASSWORD
    from homeassistant.helpers import selector

    from custom_components.movistar_askey import config_flow

    schema = config_flow._user_schema().schema
    pw_key = next(k for k in schema if k.schema == CONF_PASSWORD)
    pw_sel = schema[pw_key]
    assert isinstance(pw_sel, selector.TextSelector)
    assert pw_sel.config["type"] == selector.TextSelectorType.PASSWORD
    assert config_flow._PASSWORD_SELECTOR.config["type"] == (
        selector.TextSelectorType.PASSWORD
    )


@pytest.mark.anyio
async def test_post_xml_handles_non_utf8_bytes() -> None:
    """_async_post_xml decodes responses with errors='replace' for binary OnuRegId."""
    response = MagicMock()
    response.status = 200

    async def _text(errors: str = "strict") -> str:
        raw = (
            b"<Response><cbGetGPONInfo><OnuRegId>\xff\xfe</OnuRegId>"
            b"<Result>0</Result></cbGetGPONInfo></Response>"
        )
        return raw.decode("utf-8", errors=errors)

    response.text = _text
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=response)
    ctx.__aexit__ = AsyncMock(return_value=False)

    session = MagicMock()
    session.post.return_value = ctx

    client = MovistarAskeyClient(session, "192.168.1.1", "pw")
    client._cookies = {"_httpdSessionId_": "abc"}
    body = await client._async_post_xml("cbGetGPONInfo.xml", {})
    assert body is not None
    assert "<Result>0</Result>" in body
