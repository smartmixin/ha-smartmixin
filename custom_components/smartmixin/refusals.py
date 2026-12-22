"""What to tell the user when the server does not accept a key, in the forms and at loading."""

from __future__ import annotations

import math
from typing import Final, NamedTuple

from .api import ActionKind, Outcome

# Every text ``explain`` can choose: under config.error and exceptions in translations/.
REFUSALS: Final = (
    "unknown_key",
    "other_software",
    "update_required",
    "service_paused",
    "too_many_attempts",
    "cannot_connect",
)
# Trying again cannot help: the user has something to do.
NEEDS_THE_USER: Final = frozenset({"other_software", "update_required"})

_BY_CODE: Final = {
    "protocol_mismatch": "other_software",
    "client_unsupported": "update_required",
    "push_stations_disabled": "service_paused",
}


class Refusal(NamedTuple):
    text: str
    placeholders: dict[str, str] | None = None


def explain(outcome: Outcome) -> Refusal:
    """The text for an outcome without a usable ``/state``."""
    if outcome.kind is ActionKind.REAUTH:
        return Refusal("unknown_key")
    if outcome.code in _BY_CODE:
        return Refusal(_BY_CODE[outcome.code])
    if outcome.kind is ActionKind.PAUSE:
        return Refusal("too_many_attempts", {"minutes": str(math.ceil(outcome.wait / 60))})
    return Refusal("cannot_connect", {"error": outcome.message or f"HTTP {outcome.status}"})
