"""What the user should know or do, in Settings → Repairs. Each disappears once solved."""

from __future__ import annotations

from typing import Final

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN

# Their texts are under ``issues`` in translations/.
ISSUES: Final[dict[str, ir.IssueSeverity]] = {
    "other_software": ir.IssueSeverity.ERROR,
    "update_required": ir.IssueSeverity.ERROR,
    "outdated": ir.IssueSeverity.WARNING,
    "clock": ir.IssueSeverity.WARNING,
    "missing_entities": ir.IssueSeverity.WARNING,
    "not_recorded": ir.IssueSeverity.WARNING,
    "history": ir.IssueSeverity.ERROR,
    "wrong_unit": ir.IssueSeverity.WARNING,
}


@callback
def set_issue(
    hass: HomeAssistant, entry: ConfigEntry, issue: str, there: bool, **placeholders: str
) -> None:
    issue_id = f"{issue}_{entry.entry_id}"
    if not there:
        ir.async_delete_issue(hass, DOMAIN, issue_id)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ISSUES[issue],
        translation_key=issue,
        translation_placeholders={"name": entry.title, **placeholders},
    )


@callback
def clear_issues(hass: HomeAssistant, entry: ConfigEntry) -> None:
    for issue in ISSUES:
        set_issue(hass, entry, issue, False)
