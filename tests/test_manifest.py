"""manifest.json and hacs.json: what HA, HACS and the server read from them."""

from __future__ import annotations

import json
import re
import struct
from pathlib import Path

from custom_components.smartmixin import const

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = json.loads((ROOT / "custom_components/smartmixin/manifest.json").read_text())
HACS = json.loads((ROOT / "hacs.json").read_text())

# The server reads the version from the User-Agent with this pattern, copied from
# the backend's apps/core/client_version.py (_VERSION_PATTERN, 40 characters at
# most). Anything it does not match is an "unknown" client there, which the
# server can neither warn nor stop. The suffix is ignored: a beta counts as its
# release. We also require all three parts and only "-beta.N" as a suffix.
SERVER_VERSION = re.compile(
    r"([0-9]{1,4})\.([0-9]{1,4})(?:\.([0-9]{1,4}))?(?:[-+][0-9A-Za-z.+-]{1,24})?"
)
OUR_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-beta\.[0-9]+)?")


def server_version(raw: str) -> tuple[int, int, int] | None:
    if len(raw) > 40 or not (match := SERVER_VERSION.fullmatch(raw)):
        return None
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch or 0)


def test_domain():
    assert MANIFEST["domain"] == const.DOMAIN == "smartmixin"


def test_version_is_one_the_server_parses():
    version = MANIFEST["version"]
    assert OUR_VERSION.fullmatch(version), version
    release = version.split("-", 1)[0]
    assert server_version(version) == tuple(int(p) for p in release.split("."))


def test_server_version_parser_copy():
    """Known-good and known-bad cases of the backend's own tests."""
    assert server_version("0.1.0-beta.1") == (0, 1, 0)
    assert server_version("1.12.3") == (1, 12, 3)
    assert server_version("0.1.0b1") is None
    assert server_version("10000.0.0") is None
    assert server_version("\u0660.\u0661.\u0660") is None
    assert not OUR_VERSION.fullmatch("0.1.0-rc.1")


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


def test_store_metadata():
    assert MANIFEST["codeowners"] == ["@vtoupet"]
    assert MANIFEST["categories"] == ["weather_alerts"]


def _png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", path
    return struct.unpack(">II", data[16:24])


def test_brand_icons():
    """Home Assistant 2026.3+ and HACS read the icons from the integration."""
    brand = ROOT / "custom_components/smartmixin/brand"
    assert _png_size(brand / "icon.png") == (256, 256)
    assert _png_size(brand / "icon@2x.png") == (512, 512)
