"""Records into request bodies."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from custom_components.smartmixin import const, contract
from custom_components.smartmixin.builder import Record
from custom_components.smartmixin.wire import encode_batches

SPEC = Path(__file__).parent / "fixtures" / "backend" / "homeassistant-spec"


def records(count, fields=None):
    return [
        Record(1797940800 + 15 * i, 15, fields or {"temperature": i / 10}) for i in range(count)
    ]


def test_the_golden_body():
    golden = json.loads((SPEC / "live_15s.body.json").read_text("utf-8"))
    built = [Record(r["time"], r["span_s"], r["fields"]) for r in golden["records"]]
    ((body, sent),) = encode_batches(built)
    assert json.loads(body) == golden
    assert sent == built


@pytest.mark.parametrize(
    ("count", "limit", "sizes"),
    [(0, 500, []), (1, 500, [1]), (500, 500, [500]), (501, 500, [500, 1]), (7, 3, [3, 3, 1])],
)
def test_batches_by_count(count, limit, sizes):
    batches = list(encode_batches(records(count), max_records=limit))
    assert [len(sent) for _, sent in batches] == sizes
    assert [r for _, sent in batches for r in sent] == records(count)
    for body, sent in batches:
        assert [r["time"] for r in json.loads(body)["records"]] == [r.time for r in sent]


def test_batches_by_size():
    """A station with every field there is, for 500 records."""
    everything = dict.fromkeys(contract.FIELDS, 1234.5678)
    batches = list(encode_batches(records(500, everything)))
    assert len(batches) > 1
    assert sum(len(sent) for _, sent in batches) == 500
    for body, _ in batches:
        assert (
            const.BODY_BUDGET_BYTES / 2 < len(body) <= const.BODY_BUDGET_BYTES
            or (body, _) == batches[-1]
        )


def test_the_default_limit_is_the_servers():
    assert [len(sent) for _, sent in encode_batches(records(501))] == [500, 1]


def test_a_batch_is_filled_to_the_last_byte():
    ((body, _),) = encode_batches(records(3))
    assert len(list(encode_batches(records(3), max_bytes=len(body)))) == 1
    assert len(list(encode_batches(records(3), max_bytes=len(body) - 1))) == 2


def test_what_is_not_json_is_an_error():
    with pytest.raises(ValueError, match="JSON"):
        list(encode_batches(records(1, {"temperature": float("nan")})))
