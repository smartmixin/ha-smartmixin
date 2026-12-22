"""tools/release_notes.py: the tag check and the notes of the release workflow."""

from __future__ import annotations

import json

import pytest

from tools import release_notes

CHANGELOG = """# Changelog

## [0.2.0-beta.1] - Unreleased

Second beta.

## [0.1.0] - 2027-01-10

First release.

### Added

- Diagnostics.

## [0.1.0-beta.2] - 2027-01-05

History.

## [0.1.0-beta.1] - 2026-12-28

Live uploads.

[0.1.0-beta.1]: https://example.test/v0.1.0-beta.1
"""


def test_section_is_the_body_up_to_the_next_version():
    assert release_notes.section("0.1.0", CHANGELOG) == (
        "First release.\n\n### Added\n\n- Diagnostics.\n"
    )


def test_a_beta_has_its_own_section():
    assert release_notes.section("0.1.0-beta.2", CHANGELOG) == "History.\n"


def test_link_definitions_are_left_out():
    assert release_notes.section("0.1.0-beta.1", CHANGELOG) == "Live uploads.\n"


def test_undated_version_is_refused():
    with pytest.raises(release_notes.ReleaseError, match=r"0\.2\.0-beta\.1 is not dated"):
        release_notes.section("0.2.0-beta.1", CHANGELOG)


@pytest.mark.parametrize("version", ["9.9.9", "0.1", "0.2.0", "0.1.0-beta"])
def test_missing_version_is_refused(version):
    """Neither a prefix nor the release of a beta matches another section."""
    with pytest.raises(release_notes.ReleaseError, match="no section"):
        release_notes.section(version, CHANGELOG)


@pytest.mark.parametrize("body", ["", "### Added\n\n"])
def test_an_empty_section_is_refused(body):
    text = f"## [1.0.0] - 2027-01-01\n\n{body}## [0.9.0] - 2026-12-01\n\nOld.\n"
    with pytest.raises(release_notes.ReleaseError, match="empty"):
        release_notes.section("1.0.0", text)


def test_an_impossible_date_is_refused():
    with pytest.raises(release_notes.ReleaseError, match="not dated"):
        release_notes.section("1.0.0", "## [1.0.0] - 2027-13-45\n\nFirst.\n")


def test_a_comment_in_a_code_block_does_not_end_the_section():
    text = "## [1.0.0] - 2027-01-01\n\n```sh\n## stop first\nha core stop\n```\n"
    assert release_notes.section("1.0.0", text) == "```sh\n## stop first\nha core stop\n```\n"


def test_only_version_links_are_left_out():
    text = (
        "## [1.0.0] - 2027-01-01\n\nSee [the docs].\n\n[the docs]: https://example.test/docs\n"
        "[1.0.0]: https://example.test/v1.0.0\n[Unreleased]: https://example.test/compare\n"
    )
    assert release_notes.section("1.0.0", text) == (
        "See [the docs].\n\n[the docs]: https://example.test/docs\n"
    )


@pytest.mark.parametrize(
    ("version", "expected"),
    [("0.1.0-beta.1", False), ("0.9.0", False), ("1.0.0", False), ("1.1.0-beta.1", True)],
)
def test_which_versions_are_prereleases(version, expected):
    """HACS installs the default branch while a repository has only pre-releases."""
    assert release_notes.is_prerelease(version) is expected


@pytest.fixture
def repo(tmp_path):
    manifest = tmp_path / "custom_components" / "smartmixin" / "manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"version": "0.1.0-beta.1"}))
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    return tmp_path


def test_matching_tag_prints_the_notes(repo, capsys):
    assert release_notes.main(["v0.1.0-beta.1"], root=repo) == 0
    assert capsys.readouterr().out == "Live uploads.\n"


def test_prerelease_question_for_the_workflow(repo, capsys):
    assert release_notes.main(["--prerelease", "v0.1.0-beta.1"], root=repo) == 0
    assert capsys.readouterr().out == "false\n"


@pytest.mark.parametrize("tag", ["v0.1.0", "v0.1.0-beta.2", "0.1.0-beta.1", "v0.1.0-beta.10"])
def test_tag_that_is_not_the_manifest_version_is_refused(repo, capsys, tag):
    assert release_notes.main([tag], root=repo) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "0.1.0-beta.1" in err


def test_the_repository_changelog_documents_the_manifest_version():
    """The section exists; it is dated in the release PR."""
    version = release_notes.manifest_version(release_notes.ROOT)
    text = (release_notes.ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## [{version}] - " in text
