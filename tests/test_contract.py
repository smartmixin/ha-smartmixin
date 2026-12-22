"""The integration is built against the backend's ``homeassistant`` contract.

``tests/fixtures/backend/`` holds a copy of that contract, of its frozen v1
baseline and of the golden request cases, taken from the backend repository by
``tools/sync_backend.py``. ``custom_components/smartmixin/contract.py`` is
generated from the same copy. When the backend contract changes, re-run the
sync in the same change: these tests fail until the copy, the generated module
and the code agree.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from custom_components.smartmixin import const, contract
from tools import sync_backend

FIXTURES = Path(__file__).parent / "fixtures" / "backend"
CONTRACT_MODULE = Path(contract.__file__)


def _load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def block() -> dict[str, Any]:
    return _load("ingest_contract_homeassistant.json")


@pytest.fixture(scope="module")
def baseline() -> dict[str, Any]:
    return _load("homeassistant_v1_baseline.json")


@pytest.fixture(scope="module")
def source() -> dict[str, Any]:
    return _load("SOURCE.json")


def test_generated_module_is_current(block, source):
    """contract.py is exactly what the generator makes from the vendored copy."""
    expected = sync_backend.render_contract(block, source)
    assert CONTRACT_MODULE.read_text(encoding="utf-8") == expected


def test_source_names_a_full_backend_commit(source):
    assert len(source["backend_commit"]) == 40
    int(source["backend_commit"], 16)


# The server's own rules for the frozen v1 contract, ported from the backend's
# tests/providers/push/compat/test_homeassistant_v1_baseline.py (assert_superset):
# the live block may grow (higher limits, a lower record floor, new fields, new
# non-400 codes) but never take back what a released integration relies on.
FROZEN_HOST = "ingest.smartmixin.io"
FROZEN_400_CODES = frozenset({"invalid_payload", "future_timestamp"})
DELIBERATE_STATUSES = frozenset({400, 401, 403, 404, 405, 410, 413, 429})
FIELD_KEYS = ("name", "quantity", "shape", "unit")


def baseline_breaks(live: dict[str, Any], frozen: dict[str, Any]) -> list[str]:
    """Every frozen v1 guarantee that ``live`` no longer keeps."""
    out: list[str] = []
    for name in ("url", "path", "state_url", "state_method", "method", "auth"):
        if live.get(name) != frozen[name]:
            out.append(f"{name} changed")
    for name in ("url", "state_url"):
        if urlsplit(str(live.get(name))).hostname != FROZEN_HOST:
            out.append(f"{name} host changed")
    if {"scheme": "https", "port": 443} not in live.get("transports", []):
        out.append("https:443 transport removed")
    if live.get("insecure_http") is not False:
        out.append("insecure_http")
    if live.get("content_length_required") is not True:
        out.append("content_length_required")
    if live.get("integration", {}).get("product") != frozen["integration"]["product"]:
        out.append("integration product changed")
    out += [
        f"state field {f} removed"
        for f in frozen["state_fields"]
        if f not in live.get("state_fields", [])
    ]
    codes = live.get("response_codes", {})
    for code, status in frozen["response_codes"].items():
        if codes.get(code) != status:
            out.append(f"code {code} is {codes.get(code)}, was {status}")
    new_400 = {c for c, s in codes.items() if s == 400} - FROZEN_400_CODES
    if new_400:
        out.append(f"new 400 codes {sorted(new_400)}")
    if codes.get("push_stations_disabled") != 503:
        out.append("push_stations_disabled is not 503")
    odd = sorted(
        c
        for c, s in codes.items()
        if s not in DELIBERATE_STATUSES and c != "push_stations_disabled"
    )
    if odd:
        out.append(f"codes on a status clients retry: {odd}")
    for name in ("max_records_per_request", "max_body_bytes"):
        if live.get(name, 0) < frozen[name]:
            out.append(f"{name} lowered")
    if live.get("units") != frozen["units"]:
        out.append("units changed")
    for quantity, unit in frozen["unit_table"].items():
        if live.get("unit_table", {}).get(quantity) != unit:
            out.append(f"unit of {quantity} changed")
    live_fields = {e.get("name"): e for e in live.get("fields", [])}
    for entry in frozen["fields"]:
        now = live_fields.get(entry["name"])
        if now is None:
            out.append(f"field {entry['name']} removed")
            continue
        out += [
            f"field {entry['name']}.{key} changed"
            for key in FIELD_KEYS
            if now.get(key) != entry[key]
        ]
        # One-directional: a fractional field turning integer refuses fractions.
        if not entry["integer"] and now.get("integer"):
            out.append(f"field {entry['name']} became integer-only")
    record, frozen_record = live.get("record", {}), frozen["record"]
    if record.get("time") != frozen_record["time"]:
        out.append("record time changed")
    span, frozen_span = record.get("span_s", {}), frozen_record["span_s"]
    if span.get("required") is not False:
        out.append("span_s became required")
    if span.get("min", frozen_span["min"] + 1) > frozen_span["min"]:
        out.append("span_s min raised")
    if span.get("max", 0) < frozen_span["max"]:
        out.append("span_s max lowered")
    if (
        live.get("min_record_interval_s", frozen["min_record_interval_s"] + 1)
        > frozen["min_record_interval_s"]
    ):
        out.append("record floor raised")
    return out


def _changed(block: dict[str, Any], change) -> dict[str, Any]:
    copy = json.loads(json.dumps(block))
    change(copy)
    return copy


def _set_field(name: str, key: str, value: Any):
    def change(c: dict[str, Any]) -> None:
        next(e for e in c["fields"] if e["name"] == name)[key] = value

    return change


def test_vendored_block_keeps_the_v1_baseline(block, baseline):
    assert baseline_breaks(block, baseline) == []


# Known-bad: the server's own list of breaks, each must be caught.
BREAKS = {
    "state-field": lambda c: c["state_fields"].remove("newest"),
    "state-field-ha": lambda c: c["state_fields"].remove("post_interval_s"),
    "code-status": lambda c: c["response_codes"].__setitem__("invalid_payload", 422),
    "code-removed": lambda c: c["response_codes"].pop("client_unsupported"),
    "new-400-code": lambda c: c["response_codes"].__setitem__("not_accepted", 400),
    "path": lambda c: c.__setitem__("path", "/api/push/v2/homeassistant"),
    "state-url": lambda c: c.__setitem__("state_url", c["state_url"] + "/"),
    "host": lambda c: c.__setitem__("url", "https://push.smartmixin.io/api/push/v1/homeassistant"),
    "auth": lambda c: c.__setitem__("auth", {"header": "X-Key", "value": "{key}"}),
    "http": lambda c: c.__setitem__("insecure_http", True),
    "transport": lambda c: c.__setitem__("transports", [{"scheme": "http", "port": 80}]),
    "content-length": lambda c: c.__setitem__("content_length_required", False),
    "body-limit": lambda c: c.__setitem__("max_body_bytes", 1_000_000),
    "records": lambda c: c.__setitem__("max_records_per_request", 499),
    "kill-switch": lambda c: c["response_codes"].__setitem__("push_stations_disabled", 500),
    "new-409-code": lambda c: c["response_codes"].__setitem__("conflict", 409),
    "new-503-code": lambda c: c["response_codes"].__setitem__("overloaded", 503),
    "units": lambda c: c.__setitem__("units", "metric"),
    "unit-table": lambda c: c["unit_table"].__setitem__("speed", "km/h"),
    "field-removed": lambda c: c.__setitem__(
        "fields", [e for e in c["fields"] if e["name"] != "humidity"]
    ),
    "field-unit": _set_field("wind_speed", "unit", "km/h"),
    "field-key-missing": lambda c: next(e for e in c["fields"] if e["name"] == "rain").pop("unit"),
    "field-shape": _set_field("rain", "shape", "counter"),
    "field-integer": _set_field("rain", "integer", True),
    "time-format": lambda c: c["record"].__setitem__(
        "time", {"format": "epoch_ms", "required": True}
    ),
    "span-required": lambda c: c["record"]["span_s"].__setitem__("required", True),
    "span-max": lambda c: c["record"]["span_s"].__setitem__("max", 3600),
    "span-min": lambda c: c["record"]["span_s"].__setitem__("min", 60),
    "record-floor": lambda c: c.__setitem__("min_record_interval_s", 30),
    "product": lambda c: c["integration"].__setitem__("product", "smartmixin-ha"),
}


@pytest.mark.parametrize("change", BREAKS.values(), ids=BREAKS.keys())
def test_baseline_check_catches_a_break(block, baseline, change):
    assert baseline_breaks(_changed(block, change), baseline) != []


def test_baseline_check_accepts_additions(block, baseline):
    """Known-good: what the server may change without breaking released clients."""

    def grow(c: dict[str, Any]) -> None:
        c["state_fields"].append("something_new")
        c["response_codes"]["some_new_refusal"] = 403
        c["max_body_bytes"] *= 2
        c["max_records_per_request"] += 500
        c["min_record_interval_s"] = 10
        c["record"]["span_s"]["max"] *= 2
        c["record"]["span_s"]["send_on_every_record"] = False
        c["transports"].append({"scheme": "https", "port": 8443})
        c["fields"].append(
            {
                "name": "snow_depth",
                "quantity": "identity",
                "shape": "instant",
                "unit": "cm",
                "integer": False,
            }
        )
        c["unit_table"]["depth"] = "cm"
        next(e for e in c["fields"] if e["name"] == "lightning_strike_count")["integer"] = False
        c["available"] = True
        c["integration"]["latest_version"] = "9.9.9"

    assert baseline_breaks(_changed(block, grow), baseline) == []


def test_endpoints(block):
    assert contract.URL == block["url"]
    assert contract.STATE_URL == block["state_url"]
    assert urlsplit(contract.URL).path == block["path"] == contract.PATH
    assert contract.STATE_URL == contract.URL + "/state"
    assert {"port": 443, "scheme": "https"} in block["transports"]
    assert block["insecure_http"] is False
    assert block["method"] == "POST"
    assert block["state_method"] == "GET"


def test_auth(block):
    assert contract.AUTH_HEADER == block["auth"]["header"] == "Authorization"
    assert contract.AUTH_VALUE.format(key="k") == "Bearer k"


def test_limits(block):
    assert contract.MAX_RECORDS == block["max_records_per_request"]
    assert contract.MAX_BODY_BYTES == block["max_body_bytes"]
    assert block["content_length_required"] is True
    # Our own budget leaves room for the envelope and a larger-than-planned record.
    assert const.BODY_BUDGET_BYTES < contract.MAX_BODY_BYTES
    # aiohttp warns about bytes bodies over 1 MiB.
    assert const.BODY_BUDGET_BYTES < 1024 * 1024
    assert contract.MIN_RECORD_INTERVAL_S == block["min_record_interval_s"]


def test_record_shape(block):
    span = block["record"]["span_s"]
    assert (contract.SPAN_S_MIN, contract.SPAN_S_MAX) == (span["min"], span["max"])
    assert span["send_on_every_record"] is True
    assert block["record"]["time"] == {"format": "epoch_s", "required": True}


def test_units(block):
    assert contract.UNITS == block["units"] == "metricwx"
    assert contract.UNIT_TABLE == block["unit_table"]


def test_response_codes(block):
    assert contract.RESPONSE_CODES == block["response_codes"]


def test_state_fields(block):
    assert contract.STATE_FIELDS == tuple(block["state_fields"])


def test_fields(block):
    assert list(contract.FIELDS) == [f["name"] for f in block["fields"]]
    for field in block["fields"]:
        spec = contract.FIELDS[field["name"]]
        assert (spec.quantity, spec.shape, spec.unit, spec.integer) == (
            field["quantity"],
            field["shape"],
            field["unit"],
            field["integer"],
        )


def test_product(block):
    assert const.PRODUCT == block["integration"]["product"] == "ha-smartmixin"
    assert block["integration"]["repository_url"].endswith("/ha-smartmixin")
