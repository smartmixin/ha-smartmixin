"""Record what the backend's counter rules book, as test vectors for ``counters.py``.

The integration counts rain and strikes with the backend's own rules, so that a station gives
the same rain whether its gateway uploads by itself or through Home Assistant. This runs the
backend's real code on generated counters (rain, resets, dropouts, garbage, gaps, midnights)
and writes ``tests/fixtures/counter_vectors.json``. Run it with the backend's Python,
from a copy of the backend's ``master``:

    git -C ../backend archive origin/master apps config | tar -x -C /tmp/backend-master
    cd /tmp/backend-master
    ../backend/.venv/bin/python <this repo>/tools/record_counter_vectors.py <commit>
"""

from __future__ import annotations

import itertools
import json
import random
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

OUT = Path(__file__).resolve().parent.parent / "tests/fixtures/counter_vectors.json"
ZONES = ("Europe/Paris", "America/New_York", "Australia/Adelaide")
STEPS = (15, 15, 16, 60, 60, 300, 300, 900, 3600, 5 * 3600, 30 * 3600)


def samples(rng: random.Random, zone: ZoneInfo, integer: bool, day: bool) -> list:
    """(epoch, value) of a counter living a rough life."""
    at = int(
        datetime(2026, rng.choice((3, 7, 10, 12)), rng.randint(1, 28), 21, tzinfo=zone).timestamp()
    )
    step = rng.choice(STEPS[:8])
    level = float(rng.choice((0, 0.2, 4, 12, 60, 480, 3000)))
    true, out, override = level, [], []
    reset_hour = rng.choice((0, 0, 0, 9, 21))
    for _ in range(rng.randint(20, 60)):
        gap = rng.choice(STEPS) if rng.random() < 0.08 else step
        before = datetime.fromtimestamp(at, zone)
        at += gap
        now = datetime.fromtimestamp(at, zone)
        if day and (now.date() != before.date() or before.hour < reset_hour <= now.hour):
            true = 0.0
        if rng.random() < 0.35:
            true += rng.randint(1, 4) * (1 if integer else rng.choice((0.1, 0.2, 0.254, 1.0)))
        if not override and rng.random() < 0.07:
            low = rng.choice((0.0, 0.0, true * 0.5, true * 0.9, true - 0.05, true - 3))
            high = rng.choice((true + 40, true + 80, true + 1862, 65535.0))
            glitch = low if rng.random() < 0.7 else high
            override = [max(glitch, 0.0)] * rng.choice((1, 1, 2, 3, 8))
            if rng.random() < 0.2:
                true = override[0]  # an edit, or a reset: it stays
        value = override.pop() if override else true
        out.append((at, round(value) if integer else round(value, 3)))
    return out


def main() -> int:
    sys.path.insert(0, ".")
    from apps.providers.push.ingestion.booking import counter_context
    from apps.providers.push.ingestion.counters import LIGHTNING_COUNTER, RAIN_COUNTER, advance

    # Three decimals, not the backend's two: a 0.01 in tip is 0.254 mm.
    rain = replace(RAIN_COUNTER, decimals=3)
    names = {
        ("rain", True): "rain_day",
        ("rain", False): "rain_total",
        ("strikes", True): "lightning_strike_count_day",
        ("strikes", False): "lightning_strike_counter",
    }
    rng = random.Random(417)
    cases = []
    for index in range(400):
        kind = "strikes" if index % 4 == 3 else "rain"
        day = index // 4 % 2 == 0
        zone = ZONES[index % len(ZONES)]
        spec = LIGHTNING_COUNTER if kind == "strikes" else rain
        state, booked = None, []
        rows = samples(rng, ZoneInfo(zone), kind == "strikes", day)
        for at, value in rows:
            context = counter_context(names[kind, day], state, at, {}, ZoneInfo(zone), None)
            amount, state = advance(state, value, at, spec, context)
            booked.append(amount)
        cases.append(
            {
                "kind": kind,
                "day": day,
                "zone": zone,
                "at": [rows[0][0], *(b[0] - a[0] for a, b in itertools.pairwise(rows))],
                "value": [value for _, value in rows],
                "booked": booked,
            }
        )
    body = ",\n".join(json.dumps(case, separators=(",", ":")) for case in cases)
    OUT.write_text(f'{{"backend_commit":"{sys.argv[1]}","cases":[\n{body}\n]}}\n', encoding="utf-8")
    print(len(cases), "cases,", sum(len(c["value"]) for c in cases), "samples")
    return 0


if __name__ == "__main__":
    sys.exit(main())
