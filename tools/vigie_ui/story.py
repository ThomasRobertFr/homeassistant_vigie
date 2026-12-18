"""The demo week's events as one store: sessions (each with its events), door events (camera timelines, never in a
session), system events, vision model calls. A visit is a span of its arm session (its visit_started / visit_ended
events), like the alarm and the garden watch.

`Story.manager()` and `Story.timelines()` give what core/panel_state.py takes, as Vigie keeps it: its session
manager, and each zone's camera events, door events and area events (core/area.py).
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Iterable, Optional

VIGIE = Path(__file__).resolve().parents[2] / "custom_components" / "vigie_alarm"
sys.path.insert(0, str(VIGIE))
from core.area import area_entry, area_rooms  # noqa: E402  (core: no Home Assistant import)
from core.sessions import SessionManager, is_recording  # noqa: E402


class Story:
    def __init__(self, sessions: list[dict], loose: list[dict], system: list[dict], calls: list[dict],
                 prompts: dict[str, str], vigie_events: Optional[list[dict]] = None):
        self.sessions = sessions  # [{id, started, ended, mode, …, events: [...]}], oldest first
        self.loose = loose  # door events (each has `room`)
        self.system = system  # the journal's System tab
        self.calls = calls  # the vision model's calls (Monitoring tab, an event's "calls")
        self.prompts = prompts  # prompt id -> text
        self.vigie_events = vigie_events or []  # the public events (vigie_alarm_event), each stamped `t`: Monitoring tab

    def events(self) -> Iterable[dict]:
        """Every event: the sessions', the door events, the system ones."""
        for s in self.sessions:
            yield from s["events"]
        yield from self.loose
        yield from self.system

    def manager(self, now: float) -> SessionManager:
        """A session manager holding the week (its summaries, spans and counts are Vigie's own), clock at `now`."""
        mgr = SessionManager(clock=lambda: now, max_sessions=500, max_events_per_session=5000, max_system_events=5000)
        mgr.load({"sessions": copy.deepcopy(self.sessions), "system_events": copy.deepcopy(self.system)})
        return mgr

    def timelines(self, rooms: Iterable[str]) -> dict[str, tuple[list, list, list]]:
        """Each zone's (camera events, door events, area events), in time order."""
        out: dict[str, tuple[list, list, list]] = {r: ([], [], []) for r in rooms}
        seen: set[str] = set()
        for e in [*(e for s in self.sessions for e in s["events"]), *self.system]:
            for r in area_rooms(e, list(out)):  # a journal event in a zone (garden watch, sirens, lights…)
                out[r][2].append(area_entry(e, r))
            r = e.get("room")
            if r not in out or is_recording(e) or e.get("kind") not in ("camera", None):
                continue
            if e.get("id"):
                if e["id"] in seen:
                    continue
                seen.add(e["id"])
            out[r][0].append(e)
        for e in self.loose:
            if e.get("room") in out:
                out[e["room"]][1].append(e)
        for lists in out.values():
            for lst in lists:
                lst.sort(key=lambda e: e.get("t") or 0)
        return out
