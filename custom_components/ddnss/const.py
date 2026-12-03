"""Constants for the ddnss.de integration."""

from datetime import timedelta
from typing import Final

DOMAIN: Final = "ddnss"

CONF_ADVANCED: Final = "advanced"
CONF_API_DOMAIN: Final = "api_domain"
CONF_HOSTS: Final = "hosts"
CONF_IPV4: Final = "ipv4"
CONF_IPV6: Final = "ipv6"
CONF_UPDATE_INTERVAL: Final = "update_interval"

DEFAULT_IPV4: Final = True
DEFAULT_IPV6: Final = True
# Minutes. ddnss.de blocks a client address for 60 s after more than six requests in 20 s and counts at most
# 60 changing updates per account and day, so the interval never goes below five minutes.
DEFAULT_UPDATE_INTERVAL: Final = 5
MIN_UPDATE_INTERVAL: Final = 5
MAX_UPDATE_INTERVAL: Final = 1440

# Delays after consecutive failures. The first retry comes after one minute, which also outlasts the 60 s
# anti-flooding block; after a block (HTTP 503) the delay is never shorter than the regular interval.
BACKOFF_INTERVALS: Final = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=15),
    timedelta(minutes=30),
)

ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"
ATTR_HOSTNAME: Final = "hostname"
ATTR_TXT: Final = "txt"

SERVICE_SET_TXT: Final = "set_txt"
SERVICE_CLEAR_TXT: Final = "clear_txt"
SERVICE_UPDATE: Final = "update"

DOCUMENTATION_URL: Final = "https://ddnss.de/en/docs/home-assistant-integration"
CONTROL_CENTER_URL: Final = "https://ddnss.de/"
