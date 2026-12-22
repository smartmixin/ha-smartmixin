"""Push-station upload keys, read with the backend's own rules."""

from __future__ import annotations

import re
from typing import Final

KEY_ALPHABET: Final = "0123456789abcdefghjkmnpqrstvwxyz"
KEY_LENGTH: Final = 24
KEY_PREFIX_LENGTH: Final = 4

_CANONICAL = re.compile(f"[{KEY_ALPHABET}]{{{KEY_LENGTH}}}")
# What a person may type for a digit; none of the three is in the alphabet.
_LOOKALIKES = str.maketrans({"i": "1", "l": "1", "o": "0"})


def canonicalize_key(raw: object) -> str | None:
    """The key as the server stores it, or None when ``raw`` cannot be a key."""
    if not isinstance(raw, str):
        return None
    key = raw.strip().lower().translate(_LOOKALIKES)
    return key if _CANONICAL.fullmatch(key) else None


def key_prefix(key: str) -> str:
    """The only part of a key that may appear in a log, an error or a diagnostic."""
    return key[:KEY_PREFIX_LENGTH]
