"""manifest.json and hacs.json: what HA, HACS and the server read from them."""

from __future__ import annotations

import json
import re
from pathlib import Path

from custom_components.smartmixin import const

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = json.loads((ROOT / "custom_components/smartmixin/manifest.json").read_text())
HACS = json.loads((ROOT / "hacs.json").read_text())

# The server reads the version from the User-Agent; it parses SemVer with an
# optional "-beta.N" suffix ("0.1.0b1" would be "unknown" there).
SERVER_VERSION = re.compile(r"^\d+\.\d+\.\d+(-beta\.\d+)?$")


def test_domain():
    assert MANIFEST["domain"] == const.DOMAIN == "smartmixin"


def test_version_is_one_the_server_parses():
    assert SERVER_VERSION.match(MANIFEST["version"]), MANIFEST["version"]
    assert not SERVER_VERSION.match("0.1.0b1")


def test_required_manifest_keys():
    for key in (
        "domain",
        "name",
        "codeowners",
        "documentation",
        "issue_tracker",
        "iot_class",
        "integration_type",
        "requirements",
        "version",
    ):
        assert key in MANIFEST, key
    assert MANIFEST["iot_class"] == "cloud_push"
    assert MANIFEST["requirements"] == []


def test_minimum_home_assistant():
    assert HACS["homeassistant"] == const.MIN_HA_VERSION == "2026.3.0"
