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

### The server contract

`tests/fixtures/backend/` is a copy of the SmartMixin server's Home Assistant contract,
its frozen v1 baseline and its golden request cases.
`custom_components/smartmixin/contract.py` is generated from it. To update both from a
SmartMixin backend checkout:

```sh
.venv/bin/python tools/sync_backend.py --backend ../backend --ref origin/master
```

`tests/test_contract.py` fails until the copy, the generated module and the code agree.
