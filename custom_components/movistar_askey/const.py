"""Constants for the Movistar Askey Router integration."""

from typing import Final

DOMAIN: Final = "movistar_askey"

CONF_SCAN_INTERVAL: Final = "scan_interval"
CONF_CONSIDER_HOME: Final = "consider_home"
CONF_SIGNAL_SENSORS: Final = "signal_sensors"
CONF_TRACKED_DEVICES: Final = "tracked_devices"
CONF_POLL_METHOD: Final = "poll_method"
CONF_SSH_PORT: Final = "ssh_port"
CONF_SSH_USERNAME: Final = "ssh_username"
CONF_SSH_PASSWORD: Final = "ssh_password"
CONF_SSH_KEY_FILE: Final = "ssh_key_file"

POLL_METHOD_WEB: Final = "web"
POLL_METHOD_SSH: Final = "ssh"
POLL_METHODS: Final = (POLL_METHOD_WEB, POLL_METHOD_SSH)
DEFAULT_POLL_METHOD: Final = POLL_METHOD_WEB

DEFAULT_SSH_PORT: Final = 22
DEFAULT_SSH_USERNAME: Final = "1234"

SIGNAL_SENSORS_MANUAL: Final = "manual"
SIGNAL_SENSORS_FOLLOW_TRACKER: Final = "follow_tracker"
SIGNAL_SENSORS_ALL: Final = "all"
SIGNAL_SENSOR_MODES: Final = (
    SIGNAL_SENSORS_MANUAL,
    SIGNAL_SENSORS_FOLLOW_TRACKER,
    SIGNAL_SENSORS_ALL,
)
DEFAULT_SIGNAL_SENSORS: Final = SIGNAL_SENSORS_MANUAL
SIGNAL_SENSOR_UNIQUE_ID_SUFFIX: Final = "_signal_strength"
IP_SENSOR_UNIQUE_ID_SUFFIX: Final = "_ip_address"
PERSON_SENSOR_UNIQUE_ID_SUFFIX: Final = "_person"
ROAM_SENSOR_UNIQUE_ID_SUFFIX: Final = "_roams"
CLIENT_SENSOR_UNIQUE_ID_SUFFIXES: Final = (
    SIGNAL_SENSOR_UNIQUE_ID_SUFFIX,
    IP_SENSOR_UNIQUE_ID_SUFFIX,
    PERSON_SENSOR_UNIQUE_ID_SUFFIX,
    ROAM_SENSOR_UNIQUE_ID_SUFFIX,
)

DEFAULT_HOST: Final = "192.168.1.1"
DEFAULT_SCAN_INTERVAL: Final = 300
DEFAULT_CONSIDER_HOME: Final = 600

FAILURE_TOLERANCE: Final = 3

EVENT_ROUTER_REBOOTED: Final = f"{DOMAIN}_router_rebooted"
EVENT_CLIENT_ROAMED: Final = f"{DOMAIN}_client_roamed"
EVENT_WAN_IP_CHANGED: Final = f"{DOMAIN}_wan_ip_changed"
ISSUE_ROUTER_UNREACHABLE: Final = "router_unreachable"

REBOOT_DAY_DAILY: Final = "daily"
REBOOT_DAYS: Final = (
    REBOOT_DAY_DAILY,
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
DEFAULT_REBOOT_TIME: Final = "04:00:00"
MAX_LINK_BPS: Final = 10_000_000_000

MIN_SCAN_INTERVAL: Final = 30
MAX_SCAN_INTERVAL: Final = 3600

ROUTER_MANUFACTURER: Final = "Askey"
ROUTER_MODEL: Final = "RTF8115VW / RTF8316VW"
ROUTER_NAME: Final = "Movistar Askey Router"
