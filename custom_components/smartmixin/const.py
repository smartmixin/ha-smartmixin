"""Constants of the SmartMixin integration (the server contract is in contract.py)."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "smartmixin"
# The User-Agent product token the server steers clients by.
PRODUCT: Final = "ha-smartmixin"
MIN_HA_VERSION: Final = "2026.3.0"
# Request bodies stay under this size, well inside the server's 2 MiB limit.
BODY_BUDGET_BYTES: Final = 1_500_000
