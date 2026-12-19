"""Repairs issues: the problems EMS cannot fix itself, shown under Settings → Repairs.

Not ``repairs.py`` on purpose — Home Assistant reserves that module name for
fix flows, and none of these issues can be fixed by a flow: each one clears
by itself once the condition is gone.
"""
from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN

ISSUE_GRID_STALE = "grid_stale"
ISSUE_SOURCE_UNAVAILABLE = "source_unavailable"
ISSUE_WRITE_FAILED = "write_failed"
ISSUE_SWITCH_NOT_FOLLOWED = "switch_not_followed"
ISSUE_SETPOINT_NOT_FOLLOWED = "setpoint_not_followed"
ISSUE_OFF_PEAK_SINGLE_TARIFF = "off_peak_single_tariff"
ISSUE_BATTERY_NOT_FOLLOWED = "battery_not_followed"
ISSUE_NO_GRID_SENSOR = "no_grid_sensor"


class IssueReporter:
    """Keeps the issue registry in step with the problems of one config entry.

    ``sync`` takes the full set of problems that stand right now; it creates
    the new ones and deletes those that are gone. An issue that already stands
    with the same text is left alone, so the registry is not rewritten every
    control cycle.
    """

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._hass = hass
        self._entry_id = entry_id
        # issue id -> (translation key, placeholders) as last written.
        self._active: dict[str, tuple[str, dict[str, str]]] = {}

    @property
    def active(self) -> list[str]:
        """Ids of the issues that stand right now."""
        return list(self._active)

    @property
    def active_details(self) -> list[tuple[str, dict[str, str]]]:
        """(translation key, placeholders) of the issues that stand right now."""
        return list(self._active.values())

    def issue_id(self, key: str, subject: str | None = None) -> str:
        """Registry id of an issue; per entry, and per subject where given."""
        parts = [self._entry_id, key]
        if subject:
            parts.append(subject)
        return "_".join(parts)

    def sync(self, wanted: dict[str, tuple[str, dict[str, str]]]) -> None:
        for issue_id in set(self._active) - set(wanted):
            ir.async_delete_issue(self._hass, DOMAIN, issue_id)
            del self._active[issue_id]
        for issue_id, (key, placeholders) in wanted.items():
            if self._active.get(issue_id) == (key, placeholders):
                continue
            ir.async_create_issue(
                self._hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                # Not persistent: the conditions are re-detected within
                # minutes of a restart, and a stored issue would outlive an
                # entry that was removed while Home Assistant was down.
                is_persistent=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=key,
                translation_placeholders=placeholders,
            )
            self._active[issue_id] = (key, placeholders)

    def clear(self) -> None:
        """Drop every issue this entry raised (unload / reload)."""
        self.sync({})
