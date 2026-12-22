"""Shared fixtures. pytest-homeassistant-custom-component provides ``hass``."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let HA load ``custom_components/smartmixin`` in every test."""
    return
