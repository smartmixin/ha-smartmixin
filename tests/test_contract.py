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


def _missing(live: Any, frozen: Any, where: str) -> list[str]:
    """What the frozen baseline has that the live block lost or changed."""
    if isinstance(frozen, dict):
        if not isinstance(live, dict):
            return [f"{where}: no longer an object"]
        problems: list[str] = []
        for key, value in frozen.items():
            if key not in live:
                problems.append(f"{where}.{key}: missing")
            else:
                problems.extend(_missing(live[key], value, f"{where}.{key}"))
        return problems
    if where == "$.fields":
        live_by_name = {f["name"]: f for f in live}
        problems = []
        for field in frozen:
            now = live_by_name.get(field["name"])
            if now is None:
                problems.append(f"fields.{field['name']}: missing")
                continue
            for key in ("quantity", "shape", "unit"):
                if now[key] != field[key]:
                    problems.append(f"fields.{field['name']}.{key}: {now[key]!r}")
            # One-directional: a fractional field turning integer refuses fractions.
            if not field["integer"] and now["integer"]:
                problems.append(f"fields.{field['name']}.integer: turned integer")
        return problems
    if where == "$.state_fields":
        return [f"state_fields.{f}: missing" for f in frozen if f not in live]
    return [] if live == frozen else [f"{where}: {live!r} != {frozen!r}"]


def test_vendored_block_keeps_the_v1_baseline(block, baseline):
    assert _missing(block, baseline, "$") == []


def test_baseline_check_catches_a_break(block, baseline):
    """Known-bad cases: the check above must fail on each of them."""
    broken = json.loads(json.dumps(block))
    broken["max_records_per_request"] = 400
    broken["fields"] = [f for f in broken["fields"] if f["name"] != "temperature"]
    broken["state_fields"].remove("newest")
    next(f for f in broken["fields"] if f["name"] == "rain")["unit"] = "in"
    problems = _missing(broken, baseline, "$")
    assert len(problems) == 4, problems


def test_endpoints(block):
    assert contract.URL == block["url"]
    assert contract.STATE_URL == block["state_url"]
    assert urlsplit(contract.URL).path == block["path"] == contract.PATH
    assert contract.STATE_URL == contract.URL + "/state"
    assert block["transports"] == [{"port": 443, "scheme": "https"}]
    assert block["insecure_http"] is False
    assert block["method"] == "POST"
    assert block["state_method"] == "GET"


def test_auth(block):
    assert contract.AUTH_HEADER == block["auth"]["header"] == "Authorization"
    assert contract.AUTH_VALUE.format(key="k") == "Bearer k"


def test_limits(block):
    assert contract.MAX_RECORDS == block["max_records_per_request"] == 500
    assert contract.MAX_BODY_BYTES == block["max_body_bytes"]
    assert block["content_length_required"] is True
    # Our own budget leaves room for the envelope and a larger-than-planned record.
    assert const.BODY_BUDGET_BYTES < contract.MAX_BODY_BYTES
    assert contract.MIN_RECORD_INTERVAL_S == block["min_record_interval_s"] == 15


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
