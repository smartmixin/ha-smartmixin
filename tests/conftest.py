"""Shared fixtures. pytest-homeassistant-custom-component provides ``hass``."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from homeassistant.components.recorder.pool import MutexPool, StaticPool

pytest_plugins = ["tests.conftest_uploads"]

if "dispose" not in vars(MutexPool):
    # As Home Assistant does since: the tests' database is one connection in memory, and closing
    # it while another thread reads crashes Python. A real one has a connection by thread.
    def _dispose(self: MutexPool) -> None:
        with MutexPool.pool_lock:
            StaticPool.dispose(self)

    MutexPool.dispose = _dispose

# For the tests that load the integration. The recorder, which it depends on, must be set up
# before ``hass``: hence first in the list.
LOADS_THE_INTEGRATION = pytest.mark.usefixtures(
    "recorder_mock", "enable_custom_integrations", "key_never_logged"
)

KEY = "abcd1234efgh5678jkmn90pq"
OTHER_KEY = "wxyz1234efgh5678jkmn90pq"
STATION = "psh_0a1b2c3d4e"


@pytest.fixture
def server_state() -> dict[str, Any]:
    """``GET /state`` of a station that never uploaded."""
    return {
        "newest": None,
        "oldest": None,
        "protocol": None,
        "server_time": 1796112050,
        "max_records_per_request": 500,
        "client": {"latest": "0.1.0", "status": "ok", "message": None},
        "min_post_interval_s": 5,
        "backfill_max_days": None,
        "post_interval_s": 60,
        "min_record_interval_s": 15,
        "station": STATION,
    }


def logged(caplog: pytest.LogCaptureFixture) -> str:
    """What the setup and the test itself logged. ``caplog.text`` only holds the current phase:
    in a fixture's teardown, nothing of the test."""
    formatter = logging.Formatter("%(name)s %(message)s")
    records = [r for phase in ("setup", "call") for r in caplog.get_records(phase)]
    return "\n".join(formatter.format(record) for record in records)


@pytest.fixture
def key_never_logged(caplog):
    caplog.set_level(logging.DEBUG)
    yield
    text = logged(caplog)
    for key in (KEY, OTHER_KEY):
        assert key not in text
