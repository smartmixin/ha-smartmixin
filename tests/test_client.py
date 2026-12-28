"""SmartMixinClient on the wire: real requests to a local server through the HTTP session
Home Assistant gives to integrations."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.smartmixin import contract
from custom_components.smartmixin.api import (
    RESPONSE_READ_LIMIT,
    TIMEOUT_S,
    ActionKind,
    SmartMixinClient,
    user_agent,
)

from .conftest import KEY, logged
from .test_api import COUNTS, STATE

pytestmark = pytest.mark.usefixtures("key_never_logged")

VERSION = "0.1.0"
SPEC_DIR = Path(__file__).parent / "fixtures" / "backend" / "homeassistant-spec"
SPEC = {c["name"]: c for c in json.loads((SPEC_DIR / "manifest.json").read_text("utf-8"))["cases"]}


class FakeServer:
    """Records every request and answers with ``answer``."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.answer = lambda request: web.json_response(
            STATE if request.method == "GET" else COUNTS
        )

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.requests.append(
            {
                "method": request.method,
                "path": request.path_qs,
                "headers": request.headers.copy(),
                "body": await request.read(),
            }
        )
        result = self.answer(request)
        return await result if asyncio.iscoroutine(result) else result


@pytest.fixture
async def server(socket_enabled):
    fake = FakeServer()
    app = web.Application(client_max_size=4 * 1024 * 1024)
    app.router.add_route("*", "/{path:.*}", fake.handle)
    test_server = TestServer(app, host="127.0.0.1")
    await test_server.start_server()
    fake.base = str(test_server.make_url("")).rstrip("/")
    yield fake
    await test_server.close()


@pytest.fixture
async def client(hass, server):
    return SmartMixinClient(
        async_get_clientsession(hass), KEY, VERSION, server_url=server.base + contract.PATH
    )


async def test_the_log_check_sees_what_a_test_logs(caplog):
    logging.getLogger("custom_components.smartmixin").debug("canary %s", "x")
    assert "custom_components.smartmixin canary x" in logged(caplog)


async def test_get_state(client, server):
    outcome = await client.async_get_state()
    assert outcome.kind is ActionKind.OK
    assert outcome.state is not None
    assert outcome.state.newest == STATE["newest"]
    assert (outcome.status, outcome.body) == (200, STATE)
    (request,) = server.requests
    golden = SPEC["state"]
    assert (request["method"], request["path"]) == (golden["method"], golden["path"])
    assert request["headers"].getall("Authorization") == [f"Bearer {KEY}"]
    # Home Assistant's shared session sends its own User-Agent unless it is overridden.
    assert request["headers"].getall("User-Agent") == [user_agent(VERSION)]
    assert request["headers"]["Accept"] == golden["headers"]["Accept"]


@pytest.mark.parametrize("name", ["live_15s", "catch_up_500"])
async def test_post_sends_the_golden_request(client, server, name):
    golden = SPEC[name]
    body = (SPEC_DIR / golden["body_file"]).read_bytes()
    outcome = await client.async_post(body)
    assert outcome.kind is ActionKind.OK
    assert outcome.body == COUNTS
    (request,) = server.requests
    assert (request["method"], request["path"]) == (golden["method"], golden["path"])
    assert request["body"] == body
    # The server refuses a chunked body.
    assert request["headers"]["Content-Length"] == str(len(body))
    assert "Transfer-Encoding" not in request["headers"]
    assert request["headers"]["Content-Type"] == "application/json"


async def test_refusal_carries_the_code_and_the_message(client, server):
    server.answer = lambda _: web.json_response(
        {"detail": {"code": "protocol_mismatch", "message": "locked to\n weewx\x00"}}, status=403
    )
    outcome = await client.async_get_state()
    assert outcome.kind is ActionKind.BLOCK
    assert (outcome.status, outcome.code) == (403, "protocol_mismatch")
    assert outcome.message == "locked to weewx"
    assert outcome.state is None


async def test_retry_after_header(client, server):
    server.answer = lambda _: web.json_response(
        {"detail": {"code": "too_many_failures", "message": "wait"}},
        status=429,
        headers={"Retry-After": "600"},
    )
    outcome = await client.async_post(b"{}")
    assert (outcome.kind, outcome.wait) == (ActionKind.PAUSE, 600)


@pytest.mark.parametrize("status", [301, 302, 307, 308])
async def test_redirects_are_never_followed(client, server, status):
    """Following one would hand the key to another host."""
    server.answer = lambda _: web.Response(status=status, headers={"Location": server.base + "/x"})
    outcome = await client.async_post(b"{}")
    assert outcome.kind is ActionKind.BLOCK
    assert len(server.requests) == 1


async def test_captive_portal_page_is_retried(client, server):
    server.answer = lambda _: web.Response(text="<html>Sign in</html>", content_type="text/html")
    for outcome in (await client.async_post(b"{}"), await client.async_get_state()):
        assert outcome.kind is ActionKind.BACKOFF
        assert outcome.message == "HTTP 200 without a SmartMixin answer"


async def test_unreadable_state_is_retried(client, server):
    server.answer = lambda _: web.json_response(STATE | {"newest": "yesterday"})
    outcome = await client.async_get_state()
    assert outcome.kind is ActionKind.BACKOFF
    assert outcome.state is None
    assert "newest" in outcome.message


async def test_an_upload_answer_is_not_a_state(client, server):
    server.answer = lambda _: web.json_response(COUNTS)
    assert (await client.async_get_state()).kind is ActionKind.BACKOFF


async def test_a_state_is_not_an_upload_answer(client, server):
    server.answer = lambda _: web.json_response(STATE)
    assert (await client.async_post(b"{}")).kind is ActionKind.BACKOFF


async def test_a_body_sent_in_pieces_is_read_whole(client, server):
    async def answer(request):
        response = web.StreamResponse()
        await response.prepare(request)
        data = json.dumps(STATE).encode()
        for start in range(0, len(data), 40):
            await response.write(data[start : start + 40])
            await asyncio.sleep(0)
        await response.write_eof()
        return response

    server.answer = answer
    assert (await client.async_get_state()).kind is ActionKind.OK


async def test_an_endless_body_is_cut(client, server):
    """The server sends just over the limit, then never finishes."""
    release = asyncio.Event()

    async def answer(request):
        response = web.StreamResponse()
        await response.prepare(request)
        await response.write(b"x" * (RESPONSE_READ_LIMIT + 1))
        await release.wait()
        return response

    server.answer = answer
    async with asyncio.timeout(5):
        outcome = await client.async_post(b"{}")
    release.set()
    assert outcome.kind is ActionKind.BACKOFF
    assert outcome.status == 200


async def test_deeply_nested_json_is_not_a_crash(client, server, monkeypatch):
    """json.loads raises RecursionError on Alpine, Home Assistant's own image; not on macOS."""

    def too_deep(_):
        raise RecursionError

    monkeypatch.setattr("custom_components.smartmixin.api.json.loads", too_deep)
    server.answer = lambda _: web.Response(text="[" * 60000, content_type="application/json")
    assert (await client.async_post(b"{}")).kind is ActionKind.BACKOFF


@pytest.mark.parametrize(
    ("status", "retry_after", "kind", "wait"),
    [
        (413, None, ActionKind.SPLIT, 0),
        (429, "600", ActionKind.PAUSE, 600),
        (503, "3600", ActionKind.BACKOFF, 3600),
        # Without its code, a refusal says too little to stop or to ask for a new key.
        (401, None, ActionKind.BACKOFF, 0),
        (403, None, ActionKind.BACKOFF, 0),
        (200, None, ActionKind.BACKOFF, 0),
    ],
)
async def test_an_answer_cut_in_its_body(client, server, status, retry_after, kind, wait):
    async def answer(request):
        headers = {"Content-Length": "500"}
        if retry_after:
            headers["Retry-After"] = retry_after
        response = web.StreamResponse(status=status, headers=headers)
        await response.prepare(request)
        await response.write(b'{"stored": 4')
        request.transport.close()
        return response

    server.answer = answer
    outcome = await client.async_post(b"{}")
    assert (outcome.kind, outcome.wait, outcome.status) == (kind, wait, status)
    assert outcome.message


async def test_connection_refused(hass, unused_tcp_port_factory, socket_enabled):
    client = SmartMixinClient(
        async_get_clientsession(hass),
        KEY,
        VERSION,
        server_url=f"http://127.0.0.1:{unused_tcp_port_factory()}/x",
    )
    outcome = await client.async_get_state()
    assert (outcome.kind, outcome.status, outcome.state) == (ActionKind.BACKOFF, None, None)
    assert outcome.message
    assert KEY not in outcome.message


async def test_connection_cut_before_the_answer(client, server):
    def answer(request):
        request.transport.abort()
        return web.Response()

    server.answer = answer
    assert (await client.async_post(b"{}")).kind is ActionKind.BACKOFF


async def test_timeout(client, server, monkeypatch):
    monkeypatch.setattr("custom_components.smartmixin.api.TIMEOUT_S", 0.05)
    release = asyncio.Event()

    async def answer(_):
        await release.wait()
        return web.json_response(STATE)

    server.answer = answer
    outcome = await client.async_get_state()
    release.set()
    assert outcome.kind is ActionKind.BACKOFF
    assert outcome.message


async def test_a_large_body_has_the_time_to_go_through(client, server, monkeypatch):
    """A catch-up over a slow connection: cut at the time of a small one, the same records would
    be sent again and again, and never arrive."""
    monkeypatch.setattr("custom_components.smartmixin.api.TIMEOUT_S", 0.1)
    monkeypatch.setattr("custom_components.smartmixin.api.SLOWEST_UPLOAD", 10_000)

    async def answer(_):
        await asyncio.sleep(0.5)
        return web.json_response(COUNTS)

    server.answer = answer
    assert (await client.async_post(b"x" * 100_000)).kind is ActionKind.OK
    assert (await client.async_post(b"x" * 100)).kind is ActionKind.BACKOFF


async def test_a_large_body_waits_no_longer_for_a_server_that_is_away(client, monkeypatch):
    timeouts = []

    def request(*_, timeout, **__):
        timeouts.append(timeout)
        raise OSError

    monkeypatch.setattr(client, "_session", SimpleNamespace(request=request))
    await client.async_post(b"x" * 1_000_000)
    await client.async_get_state()
    assert timeouts[0].total > 300
    assert [timeout.sock_connect for timeout in timeouts] == [TIMEOUT_S, TIMEOUT_S]
    assert timeouts[1].total == TIMEOUT_S


async def test_cancellation_goes_through(client, server):
    """Home Assistant stops the uploads by cancelling them."""
    started, release = asyncio.Event(), asyncio.Event()

    async def answer(_):
        started.set()
        await release.wait()
        return web.json_response(STATE)

    server.answer = answer
    task = asyncio.create_task(client.async_get_state())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()


async def test_a_key_echoed_by_the_server_is_masked(client, server):
    server.answer = lambda _: web.json_response(
        {"detail": {"code": "unknown_key", "message": f"no station for {KEY}"}, "key": KEY},
        status=401,
    )
    outcome = await client.async_get_state()
    assert outcome.kind is ActionKind.REAUTH
    assert outcome.message == "no station for abcd..."
    assert KEY not in repr(outcome)

    server.answer = lambda _: web.json_response(
        STATE | {"client": {"status": "outdated", "message": KEY, "latest": KEY}}
    )
    outcome = await client.async_get_state()
    assert outcome.kind is ActionKind.OK
    assert KEY not in repr(outcome)


async def test_a_network_error_message_is_short_and_masked(client, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError(f"cannot send {KEY}\n" + "x" * 5000)

    monkeypatch.setattr(client, "_session", SimpleNamespace(request=fail))
    outcome = await client.async_get_state()
    assert outcome.kind is ActionKind.BACKOFF
    assert outcome.message.startswith("OSError: cannot send abcd... xxx")
    assert len(outcome.message) == 200


async def test_the_key_is_not_in_the_repr(client):
    assert KEY not in repr(client)
    assert "abcd" in repr(client)


async def test_a_bad_key_is_refused(hass):
    with pytest.raises(ValueError, match="key"):
        SmartMixinClient(async_get_clientsession(hass), "nope", VERSION)


async def test_the_default_server_is_the_contracts(hass):
    client = SmartMixinClient(async_get_clientsession(hass), KEY, VERSION)
    assert (client.post_url, client.state_url) == (contract.URL, contract.STATE_URL)
