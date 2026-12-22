"""Print the installed packages whose version differs from Home Assistant's pins.

pytest-homeassistant-custom-component installs Home Assistant but not always the
versions HA pins in ``homeassistant/package_constraints.txt`` (a newer habluetooth,
for one, breaks the plugin's autouse fixtures). Re-pin them after installing:

    pip install $(python tools/ha_constraints.py)
"""

from __future__ import annotations

import re
import sys
from importlib import metadata
from pathlib import Path

import homeassistant

PIN = re.compile(r"^([A-Za-z0-9_.\-\[\]]+)==([^\s;#]+)\s*(?:#.*)?$")


def _normalise(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.split("[")[0]).lower()


def mismatches() -> list[str]:
    constraints = Path(homeassistant.__file__).parent / "package_constraints.txt"
    installed = {_normalise(d.metadata["Name"]): d.version for d in metadata.distributions()}
    out = []
    for line in constraints.read_text(encoding="utf-8").splitlines():
        match = PIN.match(line.strip())
        if not match:
            continue
        name, version = match.groups()
        have = installed.get(_normalise(name))
        if have is not None and have != version:
            out.append(f"{name.split('[')[0]}=={version}")
    return out


if __name__ == "__main__":
    print(" ".join(mismatches()))
    sys.exit(0)
