"""Records into request bodies, within the server's limits."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from typing import Final

from . import contract
from .builder import Record
from .const import BODY_BUDGET_BYTES

_HEAD: Final = f'{{"units":"{contract.UNITS}","records":['.encode()
_TAIL: Final = b"]}"


def _body(parts: list[bytes]) -> bytes:
    return _HEAD + b",".join(parts) + _TAIL


def encode_batches(
    records: Iterable[Record],
    max_records: int = contract.MAX_RECORDS,
    max_bytes: int = BODY_BUDGET_BYTES,
) -> Iterator[tuple[bytes, list[Record]]]:
    """Each body to send, with the records it holds, in order."""
    parts: list[bytes] = []
    batch: list[Record] = []
    size = len(_HEAD) + len(_TAIL)
    for record in records:
        part = json.dumps(record.to_json(), separators=(",", ":"), allow_nan=False).encode()
        if batch and (len(batch) >= max_records or size + len(part) + 1 > max_bytes):
            yield _body(parts), batch
            parts, batch, size = [], [], len(_HEAD) + len(_TAIL)
        parts.append(part)
        batch.append(record)
        size += len(part) + 1
    if batch:
        yield _body(parts), batch
