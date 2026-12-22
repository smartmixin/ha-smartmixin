"""Upload keys: the same rules as the backend's apps/providers/push/keys.py."""

from __future__ import annotations

import pytest

from custom_components.smartmixin.keys import canonicalize_key, key_prefix

KEY = "abcd1234efgh5678jkmn90pq"


def test_the_canonical_key_is_unchanged():
    assert canonicalize_key(KEY) == KEY


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        (f"  {KEY}\n", KEY),
        (KEY.upper(), KEY),
        ("ilo" + KEY[3:], "110" + KEY[3:]),
        ("ILO" + KEY[3:], "110" + KEY[3:]),
    ],
)
def test_typing_variants_are_read_as_the_backend_does(typed, expected):
    assert canonicalize_key(typed) == expected


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "",
        "   ",
        KEY[:-1],
        KEY + "a",
        "u" + KEY[1:],  # not in the alphabet
        KEY[:12] + " " + KEY[13:],
        KEY[:12] + "-" + KEY[13:],
        "\u0661" + KEY[1:],  # an Arabic-Indic digit
        12345,
    ],
)
def test_what_cannot_be_a_key_is_refused(bad):
    assert canonicalize_key(bad) is None


def test_only_four_characters_are_shown():
    assert key_prefix(KEY) == "abcd"
