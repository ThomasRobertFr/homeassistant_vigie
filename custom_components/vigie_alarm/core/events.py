"""Vigie's public events: what users' automations react to (docs/automations.md). Pure.

One HA bus event, `vigie_alarm_event`, and the `event.vigie` entity carry the same payload: `type`, the type's own
fields, then the context (`event_context`), the situation the event happened in. Four sources:

- the engine's decisions: `Engine.events`, appended next to the notification they come with and drained by the
  HA layer after it ran the commands (so an event is never muted, silenced or held back by a rehearsal): the
  alarm's states, the house left empty, an alarm resumed, the zone sensors' detections and their checks, the
  camera check rounds, the signs, tampering, a vision model down;
- state edges seen by the HA layer after each change (`state_events`): lockdown, the sirens, the garden watch;
- the hazards' (core/hazards.py: fire, leaks), beside the alarm's: detected, seen, shut off, over;
- the HA layer's own facts: summaries, visits, rehearsals, refused codes;
- `duress` (duress.py), on the bus only: never on `event.vigie` nor in the panel's list, which people in the house can see.

The types and their fields are an API: add, never rename.
"""

from __future__ import annotations

from collections import deque
from typing import Any, Callable, Optional

from .const import ARMED_AWAY, ARMED_VACATION, PRESENCE_PREFIX, TRIGGERED

__all__ = ["EVENT_TYPES", "HIDDEN_TYPES", "DETECTION_THEN", "CONTEXT_KEYS", "LOCKDOWN_MODES", "RECENT_EVENTS", "EventFeed", "is_lockdown", "event_context",
           "event_payload", "state_events", "zone_of"]

RECENT_EVENTS = 200  # kept for Vigie tools › Monitoring (and the Store)

EVENT_TYPES = (
    "arming", "armed", "disarmed", "countdown", "triggered", "alarm_over", "house_empty", "resumed", "lockdown",
    "detection", "check_result", "person_confirmed", "llm_unavailable", "round_person", "round_changes", "summary",
    "sign", "sirens", "garden_level", "tamper",
    "visit_started", "visit_ended", "rehearsal", "code_refused",
    "hazard", "hazard_seen", "hazard_shut_off", "hazard_over",
)
HIDDEN_TYPES = ("duress",)  # on the bus only: not among event.vigie's types, nor on the panel

# `detection`'s `then`: what Vigie does with a zone sensor's detection (the PersonCheck mode it starts).
DETECTION_THEN = {"llm": "check", "trusted": "trusted", "detect": "trusted", "record": "record", "visit": "visit",
                  "evidence": "pictures"}

CONTEXT_KEYS = ("state", "arm_mode", "visit", "visit_source", "silent", "sounds_on", "lockdown", "rehearsal",
                "session_id", "incident")

LOCKDOWN_MODES = (ARMED_AWAY, ARMED_VACATION)


def is_lockdown(state: Optional[str], arm_mode: Optional[str], silent: bool, home_alarm: bool = False) -> bool:
    """The house must not respond (wall buttons, scenes): an away or vacation alarm going off, not silent. A
    rehearsal counts (the engine is triggered then): it rehearses the house's reaction too. A visit is never
    triggered (one started during an alarm stops it). Never a `home_alarm` (vigie_alarm.trigger with people
    home: they need the lights)."""
    return state == TRIGGERED and arm_mode in LOCKDOWN_MODES and not silent and not home_alarm


def event_context(*, state: Optional[str], arm_mode: Optional[str], visit: bool, visit_source: str,
                  silent: bool, sounds_on: bool, rehearsal: bool, session_id: Optional[str],
                  incident: Optional[str], home_alarm: bool = False) -> dict:
    """The context of every event. `silent`: the silent alarm itself, never a visit (they are two flags, never
    both true)."""
    return {
        "state": state,
        "arm_mode": arm_mode if state not in (None, "disarmed") else None,
        "visit": visit,
        "visit_source": (visit_source or None) if visit else None,
        "silent": silent and not visit,
        "sounds_on": sounds_on,
        "lockdown": is_lockdown(state, arm_mode, silent and not visit, home_alarm),
        "rehearsal": rehearsal,
        "session_id": session_id,
        "incident": incident,
    }


def event_payload(etype: str, data: dict, context: dict) -> dict:
    """The payload fired: `type`, the event's fields, the context (a field never overrides the context)."""
    if etype not in (*EVENT_TYPES, *HIDDEN_TYPES):
        raise ValueError(f"unknown Vigie event type {etype!r}")
    return {"type": etype, **{k: v for k, v in data.items() if k not in CONTEXT_KEYS and k != "type"}, **context}


def state_events(before: Optional[dict], after: dict) -> list[tuple[str, dict]]:
    """The events of what changed between two looks at the state (`{"lockdown", "sirens", "sirens_reason",
    "garden"}`); none on the first look (a restart doesn't replay them)."""
    if before is None:
        return []
    out: list[tuple[str, dict]] = []
    if bool(after.get("lockdown")) != bool(before.get("lockdown")):
        out.append(("lockdown", {"on": bool(after.get("lockdown"))}))
    if bool(after.get("sirens")) != bool(before.get("sirens")):
        out.append(("sirens", {"on": bool(after.get("sirens")), "reason": after.get("sirens_reason")}))
    if int(after.get("garden") or 0) != int(before.get("garden") or 0):
        out.append(("garden_level", {"level": int(after.get("garden") or 0)}))
    return out


def zone_of(cfg: Any, entity: Optional[str]) -> Optional[str]:
    """The zone of an alarm sensor: a contact's zone, or a confirmed presence's (binary_sensor.vigie_presence_<zone>)."""
    if not entity:
        return None
    if entity.startswith(PRESENCE_PREFIX):
        return entity[len(PRESENCE_PREFIX):]
    return cfg.contact_rooms.get(entity)


class EventFeed:
    """What fires the events, apart from HA: builds each payload with the context of now, keeps the last ones
    (stamped `t`) for the panel, and turns state edges into events. The HA layer (bus.py) and the demo's
    simulator share it; `fire` is told how to send a payload."""

    def __init__(self, context: Callable[[], dict], send: Callable[[dict], None], clock: Callable[[], float]) -> None:
        self.context, self.send, self.clock = context, send, clock
        self.recent: deque[dict] = deque(maxlen=RECENT_EVENTS)
        self.seen: Optional[dict] = None

    def fire(self, etype: str, data: dict) -> dict:
        payload = event_payload(etype, data, self.context())
        self.recent.append({"t": self.clock(), **payload})
        self.send(payload)
        return payload

    def look(self, state: dict) -> None:
        """Lockdown, the sirens (and why) and the garden level as they are now: an event for each that changed."""
        for etype, data in state_events(self.seen, state):
            self.fire(etype, data)
        self.seen = dict(state)

    def load(self, saved: Any) -> None:
        if isinstance(saved, list):
            self.recent.extend(e for e in saved[-RECENT_EVENTS:] if isinstance(e, dict) and e.get("type") in EVENT_TYPES)
