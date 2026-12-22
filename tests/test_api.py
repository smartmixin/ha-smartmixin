"""The server's answers, as data: what the client does with each, and /state."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import pytest

from custom_components.smartmixin import contract
from custom_components.smartmixin.api import (
    RETRY_AFTER_MAX_S,
    ActionKind,
    InvalidServerUrlError,
    InvalidStateError,
    ServerReply,
    ServerState,
    classify,
    parse_retry_after,
    parse_server_url,
    user_agent,
)

FIXTURES = Path(__file__).parent / "fixtures" / "backend"
BLOCK = json.loads((FIXTURES / "ingest_contract_homeassistant.json").read_text("utf-8"))
SPEC = json.loads((FIXTURES / "homeassistant-spec" / "manifest.json").read_text("utf-8"))

COUNTS = {
    "stored": 4,
    "duplicates": 0,
    "throttled": 0,
    "refused_future": 0,
    "refused_invalid": 0,
    "newest": 1796112045,
    "issues": [],
}
STATE = {
    "newest": 1796112045,
    "oldest": 1796112000,
    "protocol": "homeassistant",
    "server_time": 1796112050,
    "max_records_per_request": 500,
    "client": {"latest": "0.1.0", "status": "ok", "message": None},
    "min_post_interval_s": 5,
    "backfill_max_days": None,
    "post_interval_s": 60,
    "min_record_interval_s": 15,
    "station": "psh_0a1b2c3d4e",
}


def reply(status, code=None, body=None, retry_after=None):
    if body is None and code is not None:
        body = {"detail": {"code": code, "message": "why"}}
    return ServerReply(status, code, "why" if code else None, body, retry_after)


# What the integration does with each code the server publishes, as (action, wait).
EXPECTED = {
    "client_unsupported": (ActionKind.BLOCK, 3600),
    "future_timestamp": (ActionKind.SKIP, 0),
    "insecure_transport": (ActionKind.BLOCK, 3600),
    "invalid_payload": (ActionKind.SKIP, 0),
    "method_not_allowed": (ActionKind.BLOCK, 3600),
    "protocol_mismatch": (ActionKind.BLOCK, 3600),
    "push_stations_disabled": (ActionKind.PAUSE, 3600),
    "throttled": (ActionKind.PAUSE, 60),
    "too_many_failures": (ActionKind.PAUSE, 600),
    "too_many_records": (ActionKind.SPLIT, 0),
    "unknown_key": (ActionKind.REAUTH, 0),
}
RETRY_AFTER = {"push_stations_disabled": "3600", "throttled": "60", "too_many_failures": "600"}


def test_every_published_code_has_an_expected_action():
    assert set(EXPECTED) == set(contract.RESPONSE_CODES)


@pytest.mark.parametrize("code", EXPECTED)
def test_action_of_each_published_code(code):
    action = classify(reply(contract.RESPONSE_CODES[code], code, retry_after=RETRY_AFTER.get(code)))
    assert (action.kind, action.wait) == EXPECTED[code]


@pytest.mark.parametrize(
    ("status", "code", "wait"), [(429, "throttled", 60), (503, "push_stations_disabled", 3600)]
)
def test_pause_without_a_retry_after(status, code, wait):
    assert classify(reply(status, code)) == (ActionKind.PAUSE, wait)


@pytest.mark.parametrize("body", [COUNTS, STATE])
def test_a_smartmixin_200_is_accepted(body):
    assert classify(reply(200, body=body)).kind is ActionKind.OK


@pytest.mark.parametrize("body", [None, {}, {"status": "welcome"}])
@pytest.mark.parametrize("status", [200, 204])
def test_a_200_that_is_not_smartmixins_is_not_accepted(status, body):
    """A captive portal or a proxy page: taking it for a success would lose the records."""
    assert classify(reply(status, body=body)).kind is ActionKind.BACKOFF


@pytest.mark.parametrize(
    ("status", "code", "kind"),
    [
        # The kill switch pauses whatever its status.
        (403, "push_stations_disabled", ActionKind.PAUSE),
        # A code of ours on another status is not the published refusal: never drop records or
        # ask for a new key on it.
        (500, "invalid_payload", ActionKind.BACKOFF),
        (403, "invalid_payload", ActionKind.BLOCK),
        (403, "unknown_key", ActionKind.BLOCK),
        (500, "unknown_key", ActionKind.BACKOFF),
        # Without SmartMixin's code, a 401 says nothing about the key.
        (401, None, ActionKind.BLOCK),
        (302, None, ActionKind.BLOCK),
        (404, None, ActionKind.BLOCK),
        (410, None, ActionKind.BLOCK),
        # Only the two published refusals drop records.
        (400, None, ActionKind.BACKOFF),
        (400, "something_new", ActionKind.BACKOFF),
        (409, None, ActionKind.BACKOFF),
        (413, None, ActionKind.SPLIT),
        (422, None, ActionKind.BACKOFF),
        (429, None, ActionKind.PAUSE),
        (500, None, ActionKind.BACKOFF),
        (502, None, ActionKind.BACKOFF),
        (503, None, ActionKind.BACKOFF),
    ],
)
def test_other_answers(status, code, kind):
    assert classify(reply(status, code)).kind is kind


def test_retry_after_is_honoured_on_server_errors():
    assert classify(reply(503, retry_after="120")).wait == 120
    assert classify(reply(503)).wait == 0


NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, 60),
        ("", 60),
        ("soon", 60),
        ("-5", 60),
        ("1.5", 60),
        ("\u0661\u0662", 60),
        ("120", 120),
        (" 120 ", 120),
        ("0", 1),
        ("9" * 5000, RETRY_AFTER_MAX_S),
        (format_datetime(NOW + timedelta(seconds=90), usegmt=True), 90),
        (format_datetime(NOW - timedelta(seconds=90), usegmt=True), 1),
        (format_datetime(NOW + timedelta(days=30), usegmt=True), RETRY_AFTER_MAX_S),
    ],
)
def test_retry_after(value, expected):
    assert parse_retry_after(value, default=60, now=NOW.timestamp()) == expected


def test_retry_after_longest_wait_and_real_clock():
    assert RETRY_AFTER_MAX_S == 6 * 3600
    soon = format_datetime(datetime.now(UTC) + timedelta(seconds=300), usegmt=True)
    assert 290 <= parse_retry_after(soon, default=60) <= 300
    # An HTTP date without a zone is read as UTC.
    assert parse_retry_after("Tue, 22 Dec 2026 12:01:30 -0000", 60, now=NOW.timestamp()) == 90


def test_state():
    state = ServerState.from_body(STATE)
    assert state == ServerState(
        newest=1796112045,
        oldest=1796112000,
        protocol="homeassistant",
        server_time=1796112050,
        max_records=500,
        client_status="ok",
        client_latest="0.1.0",
        client_message=None,
        min_post_interval_s=5,
        backfill_max_days=None,
        post_interval_s=60,
        min_record_interval_s=15,
        station="psh_0a1b2c3d4e",
    )


def test_the_sample_state_has_every_published_field():
    assert set(STATE) == set(contract.STATE_FIELDS)


def test_state_of_a_fresh_station():
    state = ServerState.from_body(STATE | {"newest": None, "oldest": None, "protocol": None})
    assert (state.newest, state.oldest, state.protocol) == (None, None, None)


@pytest.mark.parametrize(
    ("key", "value", "attribute", "expected"),
    [
        ("max_records_per_request", 200, "max_records", 200),
        # Never more than the batches this version was built for.
        ("max_records_per_request", 5000, "max_records", 500),
        ("max_records_per_request", 0, "max_records", 1),
        ("max_records_per_request", "x", "max_records", 500),
        ("min_post_interval_s", 1, "min_post_interval_s", 2),
        ("min_post_interval_s", 9999, "min_post_interval_s", 600),
        ("min_post_interval_s", None, "min_post_interval_s", 5),
        ("min_post_interval_s", True, "min_post_interval_s", 5),
        ("post_interval_s", 1, "post_interval_s", 60),
        ("post_interval_s", 9999, "post_interval_s", 900),
        ("post_interval_s", None, "post_interval_s", 60),
        ("min_record_interval_s", 5, "min_record_interval_s", 15),
        ("min_record_interval_s", 30, "min_record_interval_s", 30),
        ("min_record_interval_s", 10**9, "min_record_interval_s", 900),
        ("min_record_interval_s", None, "min_record_interval_s", 15),
        ("backfill_max_days", 30, "backfill_max_days", 30),
        ("backfill_max_days", 0, "backfill_max_days", None),
        ("backfill_max_days", "30", "backfill_max_days", None),
        ("client", None, "client_status", "unknown"),
        ("client", {"status": "retired"}, "client_status", "unknown"),
        ("client", {"status": []}, "client_status", "unknown"),
        ("client", {"status": {}}, "client_status", "unknown"),
        ("client", {"latest": 1}, "client_latest", None),
        ("client", {"message": ["x"]}, "client_message", None),
        ("client", {"message": "x" * 5000}, "client_message", "x" * 200),
        ("protocol", ["homeassistant"], "protocol", None),
        ("backfill_max_days", 10**30, "backfill_max_days", 36500),
        ("station", None, "station", None),
        ("station", "", "station", None),
        ("station", 5, "station", None),
        ("station", "psh\nx", "station", None),
        ("station", "x" * 65, "station", None),
        ("client", {"status": "outdated", "message": "a\nb"}, "client_message", "a b"),
    ],
)
def test_state_tuning_is_clamped(key, value, attribute, expected):
    assert getattr(ServerState.from_body(STATE | {key: value}), attribute) == expected


def test_state_tuning_may_be_missing():
    kept = ("newest", "oldest", "protocol", "server_time")
    state = ServerState.from_body({key: STATE[key] for key in kept})
    assert (state.max_records, state.post_interval_s, state.client_status) == (500, 60, "unknown")


@pytest.mark.parametrize("key", ["newest", "oldest", "server_time"])
@pytest.mark.parametrize("value", ["MISSING", "1796112045", 1.5, True, -1, 1796112045000, 10**30])
def test_an_unreadable_cursor_is_an_error(key, value):
    """Read as "nothing stored", it would start the whole history again."""
    body = (
        {k: v for k, v in STATE.items() if k != key} if value == "MISSING" else STATE | {key: value}
    )
    with pytest.raises(InvalidStateError, match=key):
        ServerState.from_body(body)


def test_server_time_cannot_be_null():
    with pytest.raises(InvalidStateError, match="server_time"):
        ServerState.from_body(STATE | {"server_time": None})


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (contract.URL, contract.URL),
        (contract.URL + "/", contract.URL),
        (" https://example.test:8443/x ", "https://example.test:8443/x"),
        ("http://127.0.0.1:8000/x", "http://127.0.0.1:8000/x"),
        ("http://localhost:8000/x", "http://localhost:8000/x"),
        ("http://[::1]:8000/x", "http://[::1]:8000/x"),
    ],
)
def test_server_url(url, expected):
    assert parse_server_url(url) == (expected, expected + "/state")


@pytest.mark.parametrize(
    "url",
    [
        "",
        None,
        "ingest.smartmixin.io/x",
        "ftp://example.test/x",
        "http://example.test/x",
        "http://127.0.0.1.example.test/x",
        "http://localhost@example.test/x",
        "https://user:secret@example.test/x",
        "https:///x",
        "https://example.test:99999/x",
        "https://example.test/x?key=1",
        "https://example.test/x#y",
        "https://exam ple.test/x",
        "https://example.test/x\r\nX-Evil:1",
    ],
)
def test_bad_server_url(url):
    with pytest.raises(InvalidServerUrlError):
        parse_server_url(url)


def test_user_agent():
    agent = user_agent("0.1.0-beta.1")
    # The contract's own template: the product token first, or the server cannot steer us.
    template = re.escape(BLOCK["integration"]["user_agent"])
    pattern = re.sub(r"\\\{\w+\\\}", r"[0-9A-Za-z.+_-]+", template)
    assert re.fullmatch(pattern, agent), agent
    assert agent.startswith("ha-smartmixin/0.1.0-beta.1 homeassistant/20")
    assert len(agent) <= 128


def test_user_agent_is_one_header_whatever_the_version():
    agent = user_agent("0.1.0\r\nX-Evil: 1" + "9" * 100)
    assert agent.isprintable()
    assert len(agent.split()[0]) == len("ha-smartmixin/") + 40
    assert user_agent("").startswith("ha-smartmixin/unknown ")


def test_the_golden_user_agent_is_ours():
    for case in SPEC["cases"]:
        assert case["headers"]["User-Agent"].split()[0] == "ha-smartmixin/0.1.0"
