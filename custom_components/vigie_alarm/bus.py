"""Vigie's public events (core/events.py), fired for users' automations. Mixed into Vigie.

Each one goes on HA's bus as `vigie_alarm_event` and to `event.vigie` (event.py), with the same payload: its type,
its fields, the context. Fired from `refresh()`, after every change Vigie makes: the engine's events
(`Engine.drain_events`), then the edges of lockdown, the sirens and the garden watch. The HA layer's own
facts (summaries, visits, rehearsals, refused codes) call `_emit` where they happen. Docs: docs/automations.md.
"""

from __future__ import annotations

import logging
import time

from homeassistant.helpers.dispatcher import async_dispatcher_send

from .base import VigieBase
from .const import EVENT_PUBLIC, SIGNAL_EVENT
from .core import QUIET_SILENT, EventFeed, event_context, is_lockdown

_LOGGER = logging.getLogger(__name__)

SESSION_GRACE = 5  # s: a session closed this recently is still the one an event belongs to (a disarm's)


class EventsMixin(VigieBase):
    events_feed: EventFeed  # set in Vigie.__init__ (feed() below)

    def feed(self) -> EventFeed:
        return EventFeed(self.event_context, self._send_event, time.time)

    def event_context(self) -> dict:
        e = self.engine
        # The session going on; a disarm closes it before its event is fired: then the one that just ended
        last = self.sessions.sessions[-1] if self.sessions.sessions else None
        recent = last is not None and (last.get("ended") is None or time.time() - float(last["ended"]) < SESSION_GRACE)
        return event_context(state=e.state, arm_mode=e.arm_mode, visit=self.quiet.visit,
                             visit_source=self.quiet.source, silent=self.quiet.mode == QUIET_SILENT,
                             sounds_on=self.sounds_on, rehearsal=self.drill is not None,
                             session_id=last.get("id") if last is not None and recent else None,
                             incident=e.incident or e.capture, home_alarm=e.home_alarm)

    @property
    def lockdown(self) -> bool:
        return is_lockdown(self.engine.state, self.engine.arm_mode, self.quiet.mode == QUIET_SILENT,
                           self.engine.home_alarm)

    def _send_event(self, payload: dict) -> None:
        self.hass.bus.async_fire(EVENT_PUBLIC, payload)
        async_dispatcher_send(self.hass, SIGNAL_EVENT, payload["type"], payload)

    def _emit(self, etype: str, data: dict) -> None:
        """Fire one public event, with the context of now."""
        try:
            self.events_feed.fire(etype, data)
        except ValueError:
            _LOGGER.exception("vigie_alarm: bad event %s", etype)
            return
        self._save()

    def _fire_events(self) -> None:
        """The engine's events, then what changed in the state (called from refresh)."""
        for etype, data in self.engine.drain_events():
            self._emit(etype, data)
        self.events_feed.look({"lockdown": self.lockdown, "sirens": self.engine.sirens_on,
                               "sirens_reason": self.engine.sirens_reason, "garden": self.engine.garden_level})
