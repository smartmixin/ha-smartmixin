"""HTTP client of the SmartMixin ingest server.

``SmartMixinClient`` makes one request and returns an ``Outcome``: what to do next, never an
exception for something the network or the server did. It does not retry, wait or log; the
caller does. The rules are in ``classify``.
"""

from __future__ import annotations

import json
import math
import platform
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Any, Final, NamedTuple, Self
from urllib.parse import urlsplit, urlunsplit

import aiohttp
from homeassistant.const import __version__ as HA_VERSION

from . import contract
from .const import PRODUCT
from .keys import canonicalize_key, key_prefix

# To connect and be answered; a body has its own time besides, down to this many bytes a second.
TIMEOUT_S: float = 30
SLOWEST_UPLOAD: float = 2_000
RESPONSE_READ_LIMIT: Final = 64 * 1024
MESSAGE_MAX_LENGTH: Final = 200

BLOCKED_RETRY_S: Final = 3600
RETRY_AFTER_MAX_S: Final = 6 * 3600
THROTTLED_DEFAULT_S: Final = 60
DISABLED_DEFAULT_S: Final = 3600
# Times are epoch seconds; the server refuses this and above, which would be milliseconds.
EPOCH_MAX: Final = 100_000_000_000
BACKFILL_DAYS_MAX: Final = 36_500

# The only 400 codes that mean "these records will never be accepted".
REFUSED_CODES: Final = frozenset({"invalid_payload", "future_timestamp"})
LOOPBACK_HOSTS: Final = frozenset({"localhost", "127.0.0.1", "::1"})
CLIENT_STATUSES: Final = frozenset({"ok", "outdated"})

_CODE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_STATION = re.compile(r"[0-9A-Za-z_-]{1,64}")
_SECONDS = re.compile(r"[0-9]+")


class ActionKind(StrEnum):
    """What to do with the server's answer."""

    OK = "ok"  # accepted: these records are done
    SKIP = "skip"  # refused for good: never send these records again
    SPLIT = "split"  # too large: send each half
    PAUSE = "pause"  # the server asked to wait
    BACKOFF = "backoff"  # transient: retry the same records, less and less often
    BLOCK = "block"  # needs a person: stop, and look at /state once an hour
    REAUTH = "reauth"  # the key is unknown or revoked: ask for a new one


class Action(NamedTuple):
    """``wait`` is the least time to wait, in seconds; 0 leaves it to the caller."""

    kind: ActionKind
    wait: int = 0


@dataclass(frozen=True)
class ServerReply:
    """An HTTP answer. ``body`` is None unless it is a JSON object."""

    status: int
    code: str | None
    message: str | None
    body: Mapping[str, Any] | None
    retry_after: str | None = None


class InvalidServerUrlError(ValueError):
    """This URL cannot be used as the ingest server."""


class InvalidStateError(ValueError):
    """``/state`` answered something that is not a state."""


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _clamped(value: object, default: int, low: int, high: int) -> int:
    return max(low, min(high, value)) if _is_int(value) else default


def clean_message(text: object) -> str:
    """Server and network text on one short printable line."""
    printable = "".join(c if c.isprintable() else " " for c in str(text))
    return " ".join(printable.split())[:MESSAGE_MAX_LENGTH]


@dataclass(frozen=True)
class ServerState:
    """``GET /state``: where to resume, and the pace the server asks for."""

    newest: int | None
    oldest: int | None
    protocol: str | None
    server_time: int
    max_records: int
    client_status: str
    client_latest: str | None
    client_message: str | None
    min_post_interval_s: int
    backfill_max_days: int | None
    post_interval_s: int
    min_record_interval_s: int
    # The station the key belongs to, the same whatever its key. None: the server did not say.
    station: str | None = None

    @classmethod
    def from_body(cls, body: Mapping[str, Any]) -> Self:
        """The times must be there and readable: a cursor read as "nothing stored" would
        start the whole history again. The tuning falls back to its default."""

        def cursor(key: str) -> int | None:
            value = body.get(key, "missing")
            if value is None or (_is_int(value) and 0 <= value < EPOCH_MAX):
                return value
            raise InvalidStateError(f"/state: unreadable {key}")

        server_time = cursor("server_time")
        if server_time is None:
            raise InvalidStateError("/state: unreadable server_time")
        client = body.get("client")
        client = client if isinstance(client, Mapping) else {}
        status, latest, message = (client.get(k) for k in ("status", "latest", "message"))
        protocol, days = body.get("protocol"), body.get("backfill_max_days")
        station = body.get("station")
        return cls(
            newest=cursor("newest"),
            oldest=cursor("oldest"),
            protocol=protocol if isinstance(protocol, str) and protocol else None,
            server_time=server_time,
            max_records=_clamped(
                body.get("max_records_per_request"), contract.MAX_RECORDS, 1, contract.MAX_RECORDS
            ),
            client_status=(
                status if isinstance(status, str) and status in CLIENT_STATUSES else "unknown"
            ),
            client_latest=clean_message(latest) if isinstance(latest, str) else None,
            client_message=clean_message(message) if isinstance(message, str) else None,
            min_post_interval_s=_clamped(body.get("min_post_interval_s"), 5, 2, 600),
            backfill_max_days=(
                min(days, BACKFILL_DAYS_MAX) if _is_int(days) and days >= 1 else None
            ),
            post_interval_s=_clamped(body.get("post_interval_s"), 60, 60, 900),
            min_record_interval_s=_clamped(
                body.get("min_record_interval_s"),
                contract.MIN_RECORD_INTERVAL_S,
                contract.MIN_RECORD_INTERVAL_S,
                900,
            ),
            station=station if isinstance(station, str) and _STATION.fullmatch(station) else None,
        )


@dataclass(frozen=True)
class Outcome:
    """The result of one request. ``status`` is None when no answer came back."""

    action: Action
    status: int | None = None
    code: str | None = None
    message: str | None = None
    body: Mapping[str, Any] | None = None
    state: ServerState | None = None

    @property
    def kind(self) -> ActionKind:
        return self.action.kind

    @property
    def wait(self) -> int:
        return self.action.wait


def parse_retry_after(value: str | None, default: int, now: float | None = None) -> int:
    """``Retry-After`` (seconds or an HTTP date) in 1..RETRY_AFTER_MAX_S, or ``default``
    when missing or unreadable."""
    text = (value or "").strip()
    if _SECONDS.fullmatch(text):
        # Bounded first: int() refuses thousands of digits.
        seconds = int(text) if len(text) <= 9 else RETRY_AFTER_MAX_S
    else:
        try:
            when = parsedate_to_datetime(text)
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            seconds = math.ceil(when.timestamp() - (time.time() if now is None else now))
        except TypeError, ValueError, IndexError, OverflowError:
            return default
    return max(1, min(RETRY_AFTER_MAX_S, seconds))


def classify(reply: ServerReply) -> Action:
    """What to do with an answer. A code of ours wins over the status."""
    status, code = reply.status, reply.code
    if code == "push_stations_disabled":
        return Action(ActionKind.PAUSE, parse_retry_after(reply.retry_after, DISABLED_DEFAULT_S))
    if 200 <= status < 300:
        # A captive portal or a proxy also answers 200: only an answer of ours counts.
        body = reply.body or {}
        if "stored" in body or "server_time" in body:
            return Action(ActionKind.OK)
        return Action(ActionKind.BACKOFF)
    if status == 400 and code in REFUSED_CODES:
        return Action(ActionKind.SKIP)
    if status == 401 and code == "unknown_key":
        return Action(ActionKind.REAUTH)
    if status == 413:
        return Action(ActionKind.SPLIT)
    if status == 429:
        return Action(ActionKind.PAUSE, parse_retry_after(reply.retry_after, THROTTLED_DEFAULT_S))
    if 300 <= status < 400 or status in (401, 403, 404, 405, 410):
        return Action(ActionKind.BLOCK, BLOCKED_RETRY_S)
    return Action(ActionKind.BACKOFF, parse_retry_after(reply.retry_after, 0))


def parse_server_url(url: object) -> tuple[str, str]:
    """``(post_url, state_url)``. https only, except to this machine: the key is in a header."""
    text = url.strip() if isinstance(url, str) else ""
    if not text or not text.isprintable() or " " in text:
        raise InvalidServerUrlError("not a URL")
    try:
        parts = urlsplit(text)
        host, _port = parts.hostname, parts.port
    except ValueError:
        raise InvalidServerUrlError("not a URL") from None
    if parts.scheme not in ("https", "http") or not host:
        raise InvalidServerUrlError("the URL must start with https://")
    if "@" in parts.netloc or "?" in text or "#" in text:
        raise InvalidServerUrlError("the URL must have no user name, query or fragment")
    if parts.scheme == "http" and host not in LOOPBACK_HOSTS:
        raise InvalidServerUrlError("http:// only works for localhost")
    post_url = urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), "", ""))
    return post_url, f"{post_url}/state"


def user_agent(version: str) -> str:
    """``ha-smartmixin/0.1.0 homeassistant/2026.12.2 python/3.14.2``: the product token first,
    the server reads the version there."""

    def token(value: str) -> str:
        return re.sub(r"[^0-9A-Za-z.+_-]", "", value)[:40] or "unknown"

    return (
        f"{PRODUCT}/{token(version)} homeassistant/{token(HA_VERSION)} "
        f"python/{token(platform.python_version())}"
    )


def _parse_reply(status: int, retry_after: str | None, raw: bytes) -> ServerReply:
    try:
        parsed = json.loads(raw)
    except ValueError, RecursionError:
        parsed = None
    body = parsed if isinstance(parsed, dict) else None
    detail = body.get("detail") if body else None
    code = message = None
    if isinstance(detail, dict):
        code, message = detail.get("code"), detail.get("message")
    return ServerReply(
        status=status,
        code=code if isinstance(code, str) and _CODE.fullmatch(code) else None,
        message=message if isinstance(message, str) else None,
        body=body,
        retry_after=retry_after,
    )


class SmartMixinClient:
    """Requests for one push station, whose key only appears in the Authorization header."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        key: str,
        version: str,
        server_url: str = contract.URL,
    ) -> None:
        canonical = canonicalize_key(key)
        if canonical is None:
            raise ValueError("not an upload key")
        self._session = session
        self._key = canonical
        self._user_agent = user_agent(version)
        self.post_url, self.state_url = parse_server_url(server_url)

    def __repr__(self) -> str:
        return f"<SmartMixinClient {self.post_url} key={key_prefix(self._key)}...>"

    async def async_get_state(self) -> Outcome:
        """``GET /state``; ``Outcome.state`` is set if, and only if, the kind is OK."""
        outcome = await self._async_request("GET", self.state_url)
        if outcome.kind is not ActionKind.OK:
            return outcome
        try:
            state = ServerState.from_body(outcome.body or {})
        except InvalidStateError as error:
            return Outcome(Action(ActionKind.BACKOFF), status=outcome.status, message=str(error))
        return Outcome(outcome.action, status=outcome.status, body=outcome.body, state=state)

    async def async_post(self, body: bytes) -> Outcome:
        """``POST`` one encoded batch; ``Outcome.body`` holds the server's counts."""
        outcome = await self._async_request("POST", self.post_url, body)
        if outcome.kind is ActionKind.OK and "stored" not in (outcome.body or {}):
            return Outcome(
                Action(ActionKind.BACKOFF), status=outcome.status, message="unexpected answer"
            )
        return outcome

    def _clean(self, text: object) -> str:
        return clean_message(str(text).replace(self._key, f"{key_prefix(self._key)}..."))

    async def _async_request(self, method: str, url: str, body: bytes | None = None) -> Outcome:
        headers = {
            contract.AUTH_HEADER: contract.AUTH_VALUE.format(key=self._key),
            "Accept": "application/json",
            "User-Agent": self._user_agent,
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        status: int | None = None
        retry_after: str | None = None
        try:
            async with self._session.request(
                method,
                url,
                # bytes: aiohttp then sends Content-Length, which the server requires.
                data=body,
                headers=headers,
                # A redirect would take the key to another host.
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(
                    total=TIMEOUT_S + len(body or b"") / SLOWEST_UPLOAD, sock_connect=TIMEOUT_S
                ),
            ) as response:
                status, retry_after = response.status, response.headers.get("Retry-After")
                raw = await _read_limited(response)
        except (aiohttp.ClientError, OSError) as error:  # OSError includes TimeoutError
            return Outcome(
                _classify_cut(status, retry_after),
                status=status,
                message=self._clean(f"{type(error).__name__}: {error}".rstrip(": ")),
            )
        # Masked before anything is parsed, so that no part of an Outcome can hold the key.
        raw = raw.replace(self._key.encode(), f"{key_prefix(self._key)}...".encode())
        reply = _parse_reply(status, retry_after, raw)
        action, message = classify(reply), reply.message
        if 200 <= status < 300 and action.kind is ActionKind.BACKOFF:
            message = f"HTTP {status} without a SmartMixin answer"
        return Outcome(
            action,
            status=status,
            code=reply.code,
            message=clean_message(message) if message else None,
            body=reply.body,
        )


def _classify_cut(status: int | None, retry_after: str | None) -> Action:
    """The answer stopped after its headers, or never came. Without its code, only what the
    status says by itself counts: too large, or wait."""
    if status in (413, 429):
        return classify(ServerReply(status, None, None, None, retry_after))
    return Action(ActionKind.BACKOFF, parse_retry_after(retry_after, 0))


async def _read_limited(response: aiohttp.ClientResponse) -> bytes:
    """The body, or its first RESPONSE_READ_LIMIT bytes (then not JSON, so never a success)."""
    raw = bytearray()
    async for chunk in response.content.iter_any():
        raw += chunk
        if len(raw) > RESPONSE_READ_LIMIT:
            break  # the caller's ``async with`` drops the connection
    return bytes(raw[:RESPONSE_READ_LIMIT])
