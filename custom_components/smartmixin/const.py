"""Constants of the SmartMixin integration (the server contract is in contract.py)."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "smartmixin"
# The User-Agent product token the server steers clients by.
PRODUCT: Final = "ha-smartmixin"
# An entry's option: send what came before the station, too.
CONF_PAST_READINGS: Final = "past_readings"
MIN_HA_VERSION: Final = "2026.3.0"
# Development only: another ingest server, https, or http on this machine.
SERVER_URL_ENV: Final = "SMARTMIXIN_SERVER_URL"
# Request bodies stay under this size: half the server's 2 MiB limit, and below the 1 MiB from
# which aiohttp warns about sending bytes.
BODY_BUDGET_BYTES: Final = 1_000_000
