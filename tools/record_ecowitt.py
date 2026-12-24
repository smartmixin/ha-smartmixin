"""Record what the backend reads in real Ecowitt uploads, to compare with the way through
Home Assistant's own ``ecowitt`` integration. Writes ``tests/fixtures/ecowitt.json``.

The uploads are the backend's test fixtures, from https://github.com/bachya/ecowitt2mqtt (MIT
licence, copyright (c) 2020-2023 Aaron Bach), with a fake PASSKEY. Run it with the backend's
Python from a copy of the backend's ``master`` (see record_counter_vectors.py; add ``tests`` to
the archive):

    ../backend/.venv/bin/python <this repo>/tools/record_ecowitt.py <commit>
"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "tests/fixtures/ecowitt.json"
FORMS = "tests/providers/push/adapters/fixtures/ecowitt"
# Classic gauge and channels; piezo with leaks and lightning; both gauges and air quality;
# piezo alone (not a gw2000a_wet: Home Assistant cannot read its ``srain_piezo=Wet``); a console
# without a yearly total.
CAPTURES = ("gw1100b", "gw2000a_1", "gw2000a_2", "gw3000a", "ws2900")


def main() -> int:
    sys.path.insert(0, ".")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.test")
    import django

    django.setup()
    from apps.providers.push.adapters.ecowitt import ECOWITT_FIELD_MAP, parse_ecowitt
    from apps.providers.push.ingestion.fields import FIELDS
    from apps.providers.push.ingestion.normalizer import normalize

    names = {spec.metric: name for name, spec in FIELDS.items() if spec.metric}
    captures = {}
    for capture in CAPTURES:
        form = json.loads(Path(FORMS, f"{capture}.json").read_text("utf-8"))
        sent = datetime.strptime(form["dateutc"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
        record = parse_ecowitt(form, received_at=sent).record
        read = normalize(record, exclude=(), received_at=sent)
        captures[capture] = {
            "form": form,
            # In the backend's storage units: wind in km/h, unlike the contract's m/s.
            "instant": {names[metric]: value for metric, value in read.instant.items()},
            "counters_mm": dict(read.counters),
            "piezo": record.rain_source_hint is not None
            and record.rain_source_hint.name == "PIEZO",
        }
    data = {"backend_commit": sys.argv[1], "fields": ECOWITT_FIELD_MAP, "captures": captures}
    OUT.write_text(json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n", "utf-8")
    print({name: len(c["instant"]) for name, c in captures.items()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
