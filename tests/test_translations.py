"""Every text the integration can show exists in every language, with its placeholders."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

COMPONENT = Path(__file__).resolve().parent.parent / "custom_components" / "smartmixin"
LANGUAGES = sorted(p.stem for p in (COMPONENT / "translations").glob("*.json"))


def flat(node, prefix=""):
    if isinstance(node, str):
        return {prefix[1:]: node}
    return {k: v for key, child in node.items() for k, v in flat(child, f"{prefix}.{key}").items()}


def texts(language):
    return flat(json.loads((COMPONENT / "translations" / f"{language}.json").read_text("utf-8")))


def test_languages():
    assert {"en", "fr"} <= set(LANGUAGES)


@pytest.mark.parametrize("language", LANGUAGES)
def test_same_texts_and_placeholders_as_english(language):
    english, translated = texts("en"), texts(language)
    assert set(translated) == set(english)
    for key, text in translated.items():
        assert text.strip(), key
        assert set(re.findall(r"{(\w+)}", text)) == set(re.findall(r"{(\w+)}", english[key])), key


def test_every_error_of_the_forms_has_a_text():
    from custom_components.smartmixin.config_flow import ERRORS

    prefix = "config.error."
    assert {k.removeprefix(prefix) for k in texts("en") if k.startswith(prefix)} == set(ERRORS)


def test_every_end_of_the_forms_has_a_text():
    prefix = "config.abort."
    assert {k.removeprefix(prefix) for k in texts("en") if k.startswith(prefix)} == {
        "already_configured",
        "reauth_successful",
        "reconfigure_successful",
    }


def test_every_exception_has_a_text():
    from custom_components.smartmixin.refusals import NEEDS_THE_USER, REFUSALS

    texts_there = {k.split(".")[1] for k in texts("en") if k.startswith("exceptions.")}
    assert texts_there == {*REFUSALS, "other_station"}
    assert set(REFUSALS) > NEEDS_THE_USER


def test_the_options_say_the_same_as_the_setup():
    """The same screens, but Home Assistant reads their texts in two places."""
    for language in LANGUAGES:
        both = texts(language)
        options = {k: v for k, v in both.items() if k.startswith("options.")}
        assert options
        for key, text in options.items():
            assert both[key.replace("options.", "config.", 1)] == text


def test_every_choice_has_a_text():
    from custom_components.smartmixin import setup_screens as screens
    from custom_components.smartmixin.mapping import Place, Reason

    def options(group):
        prefix = f"selector.{group}.options."
        return {k.removeprefix(prefix) for k in texts("en") if k.startswith(prefix)}

    assert options("place") == {*Place, screens.NOT_SENT, screens.EACH}
    assert options("rain_reset") == {screens.MIDNIGHT, screens.OTHER}
    assert options("gauge") == {screens.NOT_SENT}
    assert options("reason") == {*Reason, "refused", "other_gauge", "other_sensor", "left_out"}
    assert options("summary") == {"public", "private", screens.NOT_SENT}


def test_every_issue_has_a_text():
    from custom_components.smartmixin.repairs import ISSUES

    keys = {k.split(".")[1] for k in texts("en") if k.startswith("issues.")}
    assert keys == set(ISSUES)
