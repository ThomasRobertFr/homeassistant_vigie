"""Vigie's entries in Home Assistant's Repairs (core/repairs.py says which): looked at again every 10 min, and removed once solved.

After a start, the first look waits (BOOT_GRACE): the other integrations are still bringing their entities. A refused
configuration has its own at once (`show_refused`): nothing of Vigie runs then."""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Any, Optional

from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later, async_track_time_interval

from .base import VigieBase
from .const import DOMAIN, TOOLS_PANEL_URL
from .core.repairs import repairs
from .core.setup import BOOT_GRACE

_LOGGER = logging.getLogger(__package__)

LOOK_EVERY = timedelta(minutes=10)
RELOAD_GRACE = 30  # s: Vigie alone starting again
REFUSED = "config_refused"


@callback
def show_repairs(hass: HomeAssistant, wanted: dict[str, dict], tab: str = "overview") -> None:
    """These entries and no other of Vigie's."""
    for (domain, issue_id) in list(ir.async_get(hass).issues):
        if domain == DOMAIN and issue_id not in wanted:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
    for issue_id, i in wanted.items():
        ir.async_create_issue(hass, DOMAIN, issue_id, is_fixable=False, translation_key=i["key"],
                              severity=ir.IssueSeverity.ERROR if i["error"] else ir.IssueSeverity.WARNING,
                              translation_placeholders=i["placeholders"], learn_more_url=f"homeassistant://{TOOLS_PANEL_URL}#{tab}")


def show_refused(hass: HomeAssistant, error: Optional[str]) -> None:
    """The configuration was refused, the alarm isn't running; None: it was accepted."""
    if error is not None:
        show_repairs(hass, {REFUSED: {"key": REFUSED, "error": True, "placeholders": {"error": error}}}, tab="settings")
    else:
        ir.async_delete_issue(hass, DOMAIN, REFUSED)


class RepairsMixin(VigieBase):
    """Home Assistant's Repairs. Mixed into Vigie (vigie.py)."""

    def _start_repairs(self) -> None:
        wait = RELOAD_GRACE if self.hass.state is CoreState.running else BOOT_GRACE

        @callback
        def _first(_now: Any) -> None:
            self.look_repairs()
            self._unsubs.append(async_track_time_interval(self.hass, self.look_repairs, LOOK_EVERY))

        self._cancel("repairs")
        self._timers["repairs"] = async_call_later(self.hass, wait, _first)

    @callback
    def look_repairs(self, _now: Any = None) -> None:
        from .panel import overview
        try:  # never in the way of the alarm
            view, states = overview(self.hass, self.cfg, self)
            show_repairs(self.hass, repairs(view, states, time.time()))
        except Exception:  # noqa: BLE001
            _LOGGER.exception("vigie_alarm: Repairs not updated")
