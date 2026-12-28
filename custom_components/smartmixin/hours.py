"""The past that the recorder has forgotten, from Home Assistant's long-term statistics: one
average an hour, kept for ever."""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Iterable, Mapping
from datetime import datetime
from typing import Final, Literal, NamedTuple

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.db_schema import Statistics, StatisticsMeta
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import get_metadata, statistics_during_period
from homeassistant.components.recorder.util import session_scope
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from sqlalchemy import func

from . import contract
from .builder import Observation, Record, Source
from .convert import UnusableStateError, convert

HOUR_S: Final = 3600
# Read in pieces: years of a station are a million numbers.
PIECE_S = 30 * 24 * HOUR_S
# How far back to look for the last total of a counter.
LOOK_BACK_S: Final = 24 * HOUR_S

type Column = Literal["mean", "max", "change", "state"]


class Hours(NamedTuple):
    """From the start of the first one to the end of the last."""

    start: float
    end: float


def _utc(at: float) -> datetime:
    return dt_util.utc_from_timestamp(at)


def _hour_from(at: float) -> int:
    """The first hour that starts at a time or after."""
    return math.ceil(at / HOUR_S) * HOUR_S


def _column(field: str, mean: StatisticMeanType | None) -> Column | None:
    """What an hour says of a field, if anything."""
    spec = contract.FIELDS[field]
    if spec.shape == "increment":
        return "change"
    if spec.shape != "instant":
        return None
    if spec.unit == "°" and mean is not StatisticMeanType.CIRCULAR:
        return None  # between 350° and 10°, it would say south
    return "max" if field == "wind_gust" else "mean"


def _rows(
    hass: HomeAssistant, entity_id: str, start: float, end: float, columns: Iterable[Column]
) -> tuple[list[dict[str, float | None]], str | None]:
    """The hours that start from ``start`` and before ``end``, and their unit: that of the
    statistics, whatever the entity shows today."""
    metadata = get_metadata(hass, statistic_ids={entity_id}).get(entity_id)
    if metadata is None:
        return [], None
    unit, unit_class = metadata[1]["unit_of_measurement"], metadata[1]["unit_class"]
    as_stored = {unit_class: unit} if unit_class and unit else None
    rows = statistics_during_period(
        hass, _utc(start), _utc(end), {entity_id}, "hour", as_stored, set(columns)
    )
    return rows.get(entity_id, []), unit


def _read(
    hass: HomeAssistant, entities: Mapping[str, str], sources: Iterable[Source], hours: Hours
) -> list[Record]:
    """In the recorder's executor."""
    means = {
        entity_id: metadata["mean_type"]
        for entity_id, (_, metadata) in get_metadata(hass, statistic_ids=set(entities)).items()
    }
    found: dict[int, dict[str, float | int]] = {}
    for entity_id, entity in entities.items():
        columns = {
            source.field: column
            for source in sources
            if source.entity == entity
            and (column := _column(source.field, means.get(entity_id))) is not None
        }
        if entity_id not in means or not columns:
            continue
        rows, unit = _rows(hass, entity_id, *hours, columns.values())
        for row in rows:
            for field, column in columns.items():
                value = row.get(column)
                if value is None:
                    continue
                if column == "change":
                    value = max(value, 0)  # a correction is not rain
                try:
                    amount = convert(field, str(value), unit)
                except UnusableStateError:
                    continue
                found.setdefault(int(row["start"]) + HOUR_S, {})[field] = amount
    return [
        Record(
            time,
            HOUR_S,
            {field: found[time][field] for field in contract.FIELDS if field in found[time]},
        )
        for time in sorted(found)
    ]


def _there_are(
    hass: HomeAssistant, entity_ids: Iterable[str], start: float, end: float
) -> Hours | None:
    """The whole hours between ``start`` and ``end``, from the first one there is to the last.
    In the recorder's executor."""
    with session_scope(hass=hass, read_only=True) as session:
        first, last = (
            session.query(func.min(Statistics.start_ts), func.max(Statistics.start_ts))
            .join(StatisticsMeta, Statistics.metadata_id == StatisticsMeta.id)
            .filter(StatisticsMeta.statistic_id.in_(list(entity_ids)))
            .filter(Statistics.start_ts >= start, Statistics.start_ts <= end - HOUR_S)
            .one()
        )
    return None if first is None else Hours(first, last + HOUR_S)


def last_total(hass: HomeAssistant, entity_id: str, entity: str, at: float) -> Observation | None:
    """A counter as it was at the end of the last hour before ``at``. In the recorder's
    executor."""
    rows, unit = _rows(hass, entity_id, at - LOOK_BACK_S, at - HOUR_S + 1, ["state"])
    for row in reversed(rows):
        if (state := row.get("state")) is not None:
            return Observation(row["start"] + HOUR_S, entity, str(state), unit)
    return None


async def async_hours(
    hass: HomeAssistant, entities: Mapping[str, str], start: float, end: float
) -> Hours | None:
    """The hours to send for what happened after ``start``, up to where the recorder has the
    details. None when it has them all, or when there are none. The hour that ``start`` cuts is
    left out: a part of its rain has been sent."""
    recorder = get_instance(hass)
    oldest = recorder.states_manager.oldest_ts
    if oldest is not None:
        # An hour at least, for each sensor to have spoken.
        end = min(_hour_from(oldest) + HOUR_S, end)
    hours = await recorder.async_add_executor_job(
        _there_are, hass, list(entities), _hour_from(start), end
    )
    if hours is None or (
        oldest is not None and max(start, hours.start) >= _hour_from(oldest) - HOUR_S
    ):
        return None
    return hours


async def async_read_hours(
    hass: HomeAssistant,
    entities: Mapping[str, str],
    sources: Iterable[Source],
    start: float,
    end: float,
) -> AsyncIterator[list[Record]]:
    """One record an hour, dated from its end, in time order. ``entities``: the registry's id by
    entity_id. Raises what the database raises."""
    recorder, sources = get_instance(hass), list(sources)
    while start < end:
        stop = min(start + PIECE_S, end)
        if records := await recorder.async_add_executor_job(
            _read, hass, entities, sources, Hours(start, stop)
        ):
            yield records
        start = stop
        await asyncio.sleep(0)
