# SmartMixin for Home Assistant

A [Home Assistant](https://www.home-assistant.io) integration that uploads your weather
station's sensors to a [SmartMixin](https://smartmixin.io) push station.

Status: in development, not usable yet. License: MIT (see `LICENSE`).

## Requirements

- Home Assistant 2026.3 or later, with the recorder enabled (it is by default).
- A SmartMixin push station and its upload key.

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
