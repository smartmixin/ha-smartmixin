"""What came before the first record that SmartMixin has of a station, the most recent first.

Sent between the live uploads. Whenever it stops, the oldest record of the server says where to
go on: so nothing is sent before what is more recent than it.
"""

from __future__ import annotations

import math
from collections.abc import AsyncIterator, Collection, Iterable, Mapping
from zoneinfo import ZoneInfo

from homeassistant.core import HomeAssistant

from . import contract
from .builder import Record, RecordBuilder, Source, replay
from .history import Current, Window, async_read_window, oldest_state
from .hours import PIECE_S, async_hours, async_read_hours, seam

WINDOW_S: int = 6 * 3600


def _joined(last: Record, end: Record, time: int) -> Record:
    """Two records in one, at ``time``."""
    fields = dict(end.fields)
    for field, value in last.fields.items():
        if contract.FIELDS[field].shape == "increment":
            fields[field] = round(fields.get(field, 0) + value, 4)
        elif field == "wind_gust":
            fields[field] = max(value, fields.get(field, value))
    return Record(time, last.span_s + time - last.time, fields)


def rebuild(builder: RecordBuilder, window: Window) -> list[Record]:
    """The records of a window of the recorder, all of them: what follows has been sent."""
    until = int(window.until)
    builder.seed(*window.before)
    records = list(replay(builder, window.seen, until))
    end = builder.build(math.inf)
    if end is None or end.time <= until:
        return records if end is None else [*records, end]
    # Too soon after the last one, and what follows starts from ``until``.
    return [*records[:-1], _joined(records[-1], end, until)] if records else []


async def async_read_before(
    hass: HomeAssistant,
    entities: Mapping[str, str],
    sources: Iterable[Source],
    counters: Collection[str],
    current: Mapping[str, Current],
    *,
    oldest: int,
    start: float,
    now: float,
    floor_s: int,
    max_age_s: float,
) -> AsyncIterator[list[Record]]:
    """What happened from ``start`` and before the record of ``oldest``: pieces of records, each
    from the most recent to the oldest, as they are to be sent. For the others, see
    ``history.async_read``."""
    sources, zone = list(sources), ZoneInfo(hass.config.time_zone)
    end = oldest - floor_s
    details = oldest_state(hass)
    hours = await async_hours(hass, entities, start, end)
    # A record from before the seam is an hour: the details would say it again.
    while details is not None and (hours is None or end + floor_s > seam(details)):
        first = int(max(hours.end if hours else start, details - 1))
        if end <= first:
            break
        stop, end = end, max(first, end - WINDOW_S)
        window = await async_read_window(
            hass, entities, counters, current, end, stop, now, max_age_s
        )
        # Nothing comes before the first state of all.
        previous = None if hours is None and end == first else end
        builder = RecordBuilder(sources, zone=zone, previous_time=previous, floor_s=floor_s)
        if records := await hass.async_add_executor_job(rebuild, builder, window):
            yield records[::-1]
        if (still := oldest_state(hass)) != details:
            # Sending takes a while, and the recorder forgot some more: the hours have it.
            details, hours = still, await async_hours(hass, entities, start, end)
    if hours is None:
        return
    end = hours.end
    while end > hours.start:
        stop, end = end, max(hours.start, end - PIECE_S)
        async for records in async_read_hours(hass, entities, sources, end, stop):
            yield records[::-1]
