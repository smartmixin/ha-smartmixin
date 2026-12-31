# SmartMixin for Home Assistant

A [Home Assistant](https://www.home-assistant.io) integration that uploads your weather
station's sensors to a [SmartMixin](https://smartmixin.io) push station.

Status: beta. License: MIT (see `LICENSE`).

## Requirements

- Home Assistant 2026.3 or later, with the recorder enabled (it is by default).
- A SmartMixin push station and its upload key.

## Installation

With [HACS](https://hacs.xyz):

1. HACS → the three dots, top right → Custom repositories.
2. Repository `https://github.com/smartmixin/ha-smartmixin`, type Integration, then Add.
3. Open SmartMixin in HACS, download it, and restart Home Assistant.

## Setup

Settings → Devices & services → Add integration → SmartMixin.

1. **Upload key:** add a push station in the SmartMixin app, and copy its upload key.
2. **Devices:** those that make up the station. Ecowitt gateways (Home Assistant's `ecowitt`
   integration) are recognised; nothing more to say about their sensors.
3. **Places:** where the other sensors are: outdoors, indoors, another room, in the ground...
4. **Rain gauge:** which counter, and when it starts again from zero.
5. **Summary:** what will be public, what only you will see, and what is not sent, with the
   reason. And whether to send past readings too.

Only sensors that belong to a device can be chosen, and Home Assistant lists the devices by what
their sensors say they measure: one that only gives a UV index without saying so is not offered.

**Only outdoor measures and lightning are public on SmartMixin**, as for its other push
stations. A sensor without a place is never sent. "Configure" shows the same steps again, with
your answers; the channels of the rooms and probes do not change.

## What is sent, and when

- A record each time the station reports, 15 seconds apart at least, sent every minute.
- **After a restart of Home Assistant or an internet outage**, what the recorder kept meanwhile
  is sent first. Nothing to do. The recorder keeps ten days by default (`purge_keep_days`), and
  must not exclude the sensors you send. What it no longer has of a longer outage is sent as one
  average an hour.
- **Past readings**, unless you say no: what the recorder has in detail (ten days by default),
  and before that one average an hour from Home Assistant's long-term statistics, as far back as
  they go. An hour gives the average of each measure, the strongest gust and the amount of rain.
  A new station gets its past first, then the live readings: a few minutes for several years. One
  that already has readings on SmartMixin gets what came before them, between the live uploads.
  Past outdoor readings are public too, as if each sensor had always been where it is now. A
  station added with the first beta sends its past once you say so in "Configure". For a station
  that was used without Home Assistant before, say so when you add it: later, the time between
  its last reading and the day you added it is not filled.
- Long-term statistics only exist for sensors with a state class. The direction of the wind also
  needs the one made for angles (`measurement_angle`).
- Rain and lightning are counted as SmartMixin does for a station that uploads directly:
  resets, dropouts and corrections of the counters are not rain.
- When something needs you (a new key, a wrong clock, a unit that does not fit), it is in
  Settings → Repairs.

## Development

```sh
python3.14 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/pip install $(.venv/bin/python tools/ha_constraints.py)
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

`requirements_test_min.txt` runs the same tests on the oldest supported Home Assistant.

To point a development Home Assistant at another ingest server, start it with
`SMARTMIXIN_SERVER_URL` set to the upload URL (https, or http on `localhost`).

### The server contract

`tests/fixtures/backend/` is a copy of the SmartMixin server's Home Assistant contract,
its frozen v1 baseline and its golden request cases.
`custom_components/smartmixin/contract.py` is generated from it. To update both from a
SmartMixin backend checkout:

```sh
.venv/bin/python tools/sync_backend.py --backend ../backend --ref origin/master
```

`tests/test_contract.py` fails until the copy, the generated module and the code agree.

`custom_components/smartmixin/counters.py` counts rain and strikes with the server's own rules.
`tests/fixtures/counter_vectors.json` holds what the server books on generated counters;
`tools/record_counter_vectors.py` explains how to record it again when those rules change.

`tests/fixtures/ecowitt.json` holds real uploads of Ecowitt gateways, from
[ecowitt2mqtt](https://github.com/bachya/ecowitt2mqtt) (MIT licence, copyright (c) 2020-2023
Aaron Bach), with what the server reads in them. `tools/record_ecowitt.py` records it.

### Release

1. In a pull request, set `version` in `custom_components/smartmixin/manifest.json`, and finish
   and date its section in `CHANGELOG.md` (`## [0.1.0-beta.1] - 2027-01-10`): it becomes the
   text of the release.
2. After the merge, tag that commit of `master` `v` + the version, and push the tag.

The release workflow runs the CI again, checks that the tag, the manifest and the changelog
agree, and publishes the GitHub Release. From 1.0.0 on, a `-beta.N` version is published as a
pre-release, which HACS only offers to users who ask for it. Earlier versions are all betas and
are normal releases: with nothing but pre-releases, HACS would install `master` instead.
