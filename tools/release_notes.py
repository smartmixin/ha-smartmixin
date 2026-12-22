"""Check a release tag and print its CHANGELOG section, for the GitHub Release.

    python tools/release_notes.py v0.1.0-beta.1

Fails unless the tag is ``v`` + the version in ``manifest.json``, and CHANGELOG.md has a
non-empty ``## [version] - YYYY-MM-DD`` section: a version still marked "Unreleased", or
missing, is not released.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

_HEADING = re.compile(r"## \[([^\]]+)\](.*)")
_DATED = re.compile(r" - [0-9]{4}-[0-9]{2}-[0-9]{2}")
# Keep a Changelog link definitions, e.g. "[0.1.0]: https://...", usually at the end.
_LINK_DEFINITION = re.compile(r"\[[^\]]+\]: ")


class ReleaseError(ValueError):
    """This version cannot be released as it stands."""


def manifest_version(root: Path) -> str:
    manifest = root / "custom_components" / "smartmixin" / "manifest.json"
    return json.loads(manifest.read_text(encoding="utf-8"))["version"]


def section(version: str, text: str) -> str:
    """The body of ``version``'s section in ``text``, without its heading."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        heading = _HEADING.fullmatch(line)
        if heading is None or heading.group(1) != version:
            continue
        if not _DATED.fullmatch(heading.group(2)):
            raise ReleaseError(f"CHANGELOG.md: {version} is not dated ({line!r})")
        body: list[str] = []
        for following in lines[index + 1 :]:
            if following.startswith("## "):
                break
            if not _LINK_DEFINITION.match(following):
                body.append(following)
        notes = "\n".join(body).strip()
        if not notes:
            raise ReleaseError(f"CHANGELOG.md: the section of {version} is empty")
        return notes + "\n"
    raise ReleaseError(f"CHANGELOG.md has no section for {version}")


def main(argv: list[str], root: Path = ROOT) -> int:
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    version = manifest_version(root)
    try:
        if argv[0] != f"v{version}":
            raise ReleaseError(f"tag {argv[0]} is not the manifest version ({version})")
        notes = section(version, (root / "CHANGELOG.md").read_text(encoding="utf-8"))
    except ReleaseError as error:
        print(error, file=sys.stderr)
        return 1
    sys.stdout.write(notes)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
