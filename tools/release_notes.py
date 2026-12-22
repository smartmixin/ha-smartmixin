"""Check a release tag and print its CHANGELOG section, for the GitHub Release.

    python tools/release_notes.py v0.1.0-beta.1                 the notes
    python tools/release_notes.py --prerelease v0.1.0-beta.1    "true" or "false"

Fails unless the tag is ``v`` + the version in ``manifest.json``, and CHANGELOG.md has a
non-empty ``## [version] - YYYY-MM-DD`` section: a version still marked "Unreleased", or
missing, is not released.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

_HEADING = re.compile(r"## \[([^\]]+)\](.*)")
_DATE = re.compile(r" - ([0-9]{4}-[0-9]{2}-[0-9]{2})")
# Keep a Changelog's version links, e.g. "[0.1.0]: https://...", usually at the end.
_VERSION_LINK = re.compile(r"\[(?:[0-9]+\.[0-9]+\.[0-9]+[^\]]*|Unreleased)\]: ")


class ReleaseError(ValueError):
    """This version cannot be released as it stands."""


def manifest_version(root: Path) -> str:
    manifest = root / "custom_components" / "smartmixin" / "manifest.json"
    return json.loads(manifest.read_text(encoding="utf-8"))["version"]


def is_prerelease(version: str) -> bool:
    """Whether to publish ``version`` as a GitHub pre-release.

    Not before 1.0.0, although those are all betas: while a repository has only
    pre-releases, HACS ignores them and installs the default branch.
    """
    return "-" in version and not version.startswith("0.")


def _is_dated(rest: str) -> bool:
    match = _DATE.fullmatch(rest)
    if match is None:
        return False
    try:
        date.fromisoformat(match.group(1))
    except ValueError:
        return False
    return True


def section(version: str, text: str) -> str:
    """The body of ``version``'s section in ``text``, without its heading."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        heading = _HEADING.fullmatch(line)
        if heading is None or heading.group(1) != version:
            continue
        if not _is_dated(heading.group(2)):
            raise ReleaseError(f"CHANGELOG.md: {version} is not dated ({line!r})")
        body: list[str] = []
        for following in lines[index + 1 :]:
            if following.startswith("## ["):
                break
            if not _VERSION_LINK.match(following):
                body.append(following)
        notes = "\n".join(body).strip()
        if all(not line or line.startswith("### ") for line in notes.splitlines()):
            raise ReleaseError(f"CHANGELOG.md: the section of {version} is empty")
        return notes + "\n"
    raise ReleaseError(f"CHANGELOG.md has no section for {version}")


def main(argv: list[str], root: Path = ROOT) -> int:
    ask_prerelease = argv[:1] == ["--prerelease"]
    if ask_prerelease:
        argv = argv[1:]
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
    sys.stdout.write(f"{is_prerelease(version)}\n".lower() if ask_prerelease else notes)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
