"""Arm-session logging and generic event classification (no Home Assistant imports)."""

from __future__ import annotations

import time as _time
import uuid
from collections import deque
from collections.abc import Callable, Iterable
from typing import Any

from .const import (
    ARMED_STATES,
    ARMING,
    DISARMED,
    PENDING,
    TRIGGERED,
    UNKNOWN_STATES,
)

# Canonical camera event statuses (in display / severity order)
STATUS_HUMAN = "human"
STATUS_LIKELY_HUMAN = "likely_human"
STATUS_POSSIBLE_HUMAN = "possible_human"
STATUS_PET = "pet"
STATUS_FALSE_POSITIVE = "false_positive"
STATUS_TRACE = "trace"

CAMERA_STATUSES = (
    STATUS_HUMAN,
    STATUS_LIKELY_HUMAN,
    STATUS_POSSIBLE_HUMAN,
    STATUS_PET,
    STATUS_FALSE_POSITIVE,
    STATUS_TRACE,
)

IN_SESSION_STATES = (ARMING, *ARMED_STATES, PENDING, TRIGGERED)
ALARM_ALERT_MILESTONES = ("pending", "triggered")

CLOSE_GRACE = 30.0  # s: events right after a disarm (siren-off, cleanup logs) still belong to the closed session

COUNT_KEYS = (
    *CAMERA_STATUSES,
    "contact",
    "tamper",
    "garden",
    "alarm",
)


def classify_camera_event(
    mode: str,
    verdict: Any | None,
    confirm_threshold: float,
    *,
    error: str | None = None,
    has_images: bool = True,
) -> str:
    """Map (mode, verdict, outcome) into one of the 6 generic camera event statuses.

    - human: checked by LLM and confirmed human (>= confirm_threshold)
    - likely_human: unchecked by LLM, trusted alarm context (pending / triggered) or visitor mode
    - possible_human: detected by camera, LLM check failed or no image
    - pet: checked by LLM, no confirmed human, pet detected (a cat, a dog…)
    - possible_human also covers an LLM "human" below confirm_threshold (and no pet)
    - false_positive: checked by LLM, no human and no pet
    - trace: also evidence mode (LLM skipped: a very recent check already covers the situation)
    - trace: taken as a record with no idea if there is a human (e.g. failed alarm/garden check)
    """
    if mode in ("trusted", "visit"):  # visit: the camera trusted in visitor mode
        return STATUS_LIKELY_HUMAN
    if mode == "evidence":
        return STATUS_TRACE  # LLM skipped on purpose: a recent check already concluded, this is a record
    if verdict is None or error or not has_images:
        if mode == "llm":
            return STATUS_POSSIBLE_HUMAN
        return STATUS_TRACE
    if isinstance(verdict, dict):
        human = bool(verdict.get("human"))
        conf = float(verdict.get("confidence") or 0.0)
        pet = bool(verdict.get("pet"))
    else:
        human = bool(getattr(verdict, "human", False))
        conf = float(getattr(verdict, "confidence", 0.0) or 0.0)
        pet = bool(getattr(verdict, "pet", False))
    if human and conf >= confirm_threshold:
        return STATUS_HUMAN
    if human and not pet:
        return STATUS_POSSIBLE_HUMAN  # the LLM saw a human but was not sure enough to confirm
    if pet:
        return STATUS_PET
    return STATUS_FALSE_POSITIVE


def close_interrupted(entry: dict, confirm_threshold: float = 0.5) -> None:
    """A camera event still pending when loaded from storage was cut short by a restart."""
    if entry.get("kind") == "camera" and entry.get("pending"):
        entry["pending"] = False
        entry.setdefault("error", "interrupted")
        entry["status"] = classify_camera_event(
            entry.get("mode", ""), entry.get("verdict"), confirm_threshold,
            error=entry.get("error"), has_images=bool(entry.get("frames") or entry.get("hd")))


DETECTION_MATCH = 5.0  # s between a detection's time and its pictures' event


def detection_event(events: Iterable[dict], sensor: str, at: float) -> dict | None:
    """The pictures-only event (`evidence`) of a detection of `sensor` at `at`, made during person_check.lock: its
    check, once the lock is over, completes that event instead of making another. None: no such event."""
    found = [e for e in events if e.get("mode") == "evidence" and e.get("sensor") == sensor
             and abs(float(e.get("t") or 0) - at) <= DETECTION_MATCH]
    return min(found, key=lambda e: abs(float(e.get("t") or 0) - at), default=None)


FOOTAGE = "footage"  # the type (`mode`, `why`) of a camera's own clip that is no event


def is_recording(ev: dict) -> bool:
    """A camera's own recording (camera.recordings): in the arm session for the incident report only, never
    in the panel's journal, its band or the session's counts."""
    return ev.get("why") in ("recording", FOOTAGE)


def is_footage(ev: dict) -> bool:
    """A clip kept as footage only (`recordings.events: false`): played on its camera's timeline, never shown as an
    event nor in a session or an incident report."""
    return ev.get("mode") == FOOTAGE


def recompute_counts(session: dict) -> dict[str, int]:
    """Recompute summary counts from session['events'] so counts never drift."""
    session["counts"] = count_events(session.get("events", ()))
    return session["counts"]


def count_events(events: Iterable[dict]) -> dict[str, int]:
    """The summary counts of some events (a session's, or those of one of its spans)."""
    counts = {k: 0 for k in COUNT_KEYS}
    for ev in events:
        if is_recording(ev):
            continue
        kind = ev.get("kind")
        if kind == "camera":
            if ev.get("pending"):
                continue
            st = ev.get("status")
            if st in counts:
                counts[st] += 1
        elif kind == "contact":
            counts["contact"] += 1
        elif kind == "tamper":
            # a reconnection (camera_back, siren_back, internet_back) closes the incident its loss opened:
            # one incident, one count
            if not str(ev.get("event") or "").endswith("_back"):
                counts["tamper"] += 1
        elif kind == "garden":
            if ev.get("milestone") != "ended":
                counts["garden"] += 1
        elif kind == "alarm":
            if ev.get("milestone") in ALARM_ALERT_MILESTONES:
                counts["alarm"] += 1
    return counts


def span_summaries(session: dict, now: float) -> list[dict]:
    """A session's incident spans (incident_spans), each with the counts and the number of its events (those
    from its start to its end, or now): the journal's span cards."""
    events = session.get("events") or ()
    out = []
    for sp in incident_spans(session):
        t1 = sp["t1"] if sp["t1"] is not None else now
        evs = [e for e in events if sp["t0"] <= float(e.get("t") or 0) <= t1 and not is_recording(e)]
        out.append({**sp, "counts": count_events(evs),
                    "event_count": sum(1 for e in evs if not (e.get("kind") == "action" and e.get("detail")))})
    return out


INCIDENT_STATES = (PENDING, TRIGGERED)
CALM_MILESTONES = ("disarmed", "rearmed", "armed", "arming", "closed_on_startup")


VISIT_MILESTONES = ("visit_started", "visit_ended")


def is_hazard(session: dict) -> bool:
    """A fire's, a leak's… session (core/hazards.py): beside the arm sessions, whatever the alarm does."""
    return session.get("kind") == "hazard"


def hazard_summary(session: dict) -> dict:
    """What the panel's card says of a hazard's session: what went off, where, whether it was seen, what didn't shut off."""
    evs = [e for e in session.get("events") or () if e.get("kind") == "hazard"]
    return {"kind": "hazard", "name": session.get("name"), "hazards": list(session.get("hazards") or ()),
            "labels": list(dict.fromkeys(e["label"] for e in evs if e.get("milestone") == "detected" and e.get("label"))),
            "seen": any(e.get("milestone") == "seen" for e in evs),
            "failed": [e.get("shut") for e in evs if e.get("milestone") == "shut_off_failed"]}


def incident_spans(session: dict) -> list[dict]:
    """When something was going on in a session (the panel's period bar and timelines, the purge), by time:
    {"t0", "t1", "kind", ...}; t1 None: still running.

    - kind "alarm" (and "level"): from a countdown (the entry delay, Vigie's bypass countdown) or the alarm
      going off, to its end (back to armed, disarmed). Level 3 if it went off, else 1. A countdown that ends
      with the disarm (someone came home: the session's normal end) isn't one.
    - kind "garden" (and "level"): the garden watch, one span per level (1: warning, 2: siren), from its start
      to its end; the alarm going off ends it (its level 3 is the alarm).
    - kind "visit" (and "by": who started it, "record": its capture folder): a visit, from its `visit_started`
      event to its `visit_ended` one, or the session's end (a disarm ends it). One that lasted no time isn't
      one (a session that ended as a visit started).
    - kind "hazard" (and "record"): a hazard's session, whole."""
    if is_hazard(session):
        return [{"t0": session["started"], "t1": session.get("ended"), "kind": "hazard", "record": session.get("record")}]
    out: list[dict] = []
    alarm: dict | None = None
    garden: dict | None = None
    visit: dict | None = None

    def close_garden(t: float) -> None:
        nonlocal garden
        if garden is not None:
            garden["t1"] = t
            out.append(garden)
            garden = None

    for ev in sorted(session.get("events") or (), key=lambda e: e.get("t", 0)):
        kind, m, t = ev.get("kind"), ev.get("milestone"), float(ev.get("t") or 0)
        if kind == "alarm" and m in VISIT_MILESTONES:
            if m == "visit_started" and visit is None:
                visit = {"t0": t, "t1": None, "kind": "visit", "by": ev.get("by"), "record": ev.get("record")}
            elif m == "visit_ended" and visit is not None:
                visit["t1"] = t
                out.append(visit)
                visit = None
        elif kind == "alarm":
            alert = m in ALARM_ALERT_MILESTONES or (m == "resumed" and ev.get("state") in INCIDENT_STATES)
            if alert:
                close_garden(t)
                if alarm is None:
                    alarm = {"t0": t, "t1": None, "kind": "alarm", "level": 1}
                if (m == "triggered" or ev.get("state") == TRIGGERED) and alarm["level"] < 3:
                    alarm["level"] = 3
            elif alarm is not None and (m in CALM_MILESTONES or m == "resumed"):
                alarm["t1"] = t
                if not (m in ("disarmed", "closed_on_startup") and alarm["level"] < 3):
                    out.append(alarm)
                alarm = None
        elif kind == "garden":
            level = int(ev.get("level") or 1)
            if m == "ended":
                close_garden(t)
            elif garden is None or level > garden["level"]:
                close_garden(t)
                if level < 3:
                    garden = {"t0": t, "t1": None, "kind": "garden", "level": max(1, level)}
    end = session.get("ended")
    if garden is not None:
        garden["t1"] = end
        out.append(garden)
    if visit is not None:
        visit["t1"] = end
        out.append(visit)
    if alarm is not None:
        alarm["t1"] = end
        if end is None or alarm["level"] >= 3:
            out.append(alarm)
    out = [sp for sp in out if not (sp["kind"] == "visit" and sp["t1"] is not None and sp["t1"] <= sp["t0"])]
    return sorted(out, key=lambda x: x["t0"])


def open_visit(session: dict | None) -> dict | None:
    """The visit going on in a session (its incident span, t1 None), if any."""
    if not session:
        return None
    return next((sp for sp in incident_spans(session) if sp["kind"] == "visit" and sp["t1"] is None), None)



class SessionManager:
    """Tracks arm sessions (disarmed -> armed -> disarmed) and outside-session events."""

    def __init__(
        self,
        clock: Callable[[], float] | None = None,
        max_sessions: int = 50,
        max_events_per_session: int = 500,
        max_system_events: int = 200,
    ) -> None:
        self.clock = clock or _time.time
        self.max_sessions = max_sessions
        self.max_events_per_session = max_events_per_session
        self.sessions: deque[dict] = deque(maxlen=max_sessions)
        self.system_events: deque[dict] = deque(maxlen=max_system_events)
        self.on_record: Callable[[dict], None] | None = None  # called with each event recorded (the area timelines)

    @property
    def active(self) -> dict | None:
        """The currently open arm session, or None when disarmed."""
        last = self.last
        return last if last is not None and last.get("ended") is None else None

    @property
    def last(self) -> dict | None:
        """The latest arm session, open or not."""
        return next((s for s in reversed(self.sessions) if not is_hazard(s)), None)

    def open_hazard(self, record: str, now: float | None = None) -> dict:
        """A hazard's session: the one of this record if it is still open (a restart), else a new one."""
        for s in self.sessions:
            if is_hazard(s) and s.get("ended") is None:
                if s.get("record") == record:
                    return s
                s["ended"] = max([float(e.get("t") or 0) for e in s["events"]] or [s["started"]])  # its end was missed
        s = {"id": record, "kind": "hazard", "record": record, "started": self.clock() if now is None else now, "ended": None,
             "mode": None, "hazards": [], "name": "", "peak_level": 0, "triggered": False,
             "counts": {k: 0 for k in COUNT_KEYS}, "events": []}
        self.sessions.append(s)
        return s

    def close_hazard(self, now: float | None = None) -> None:
        """The hazard going on is over."""
        for s in self.sessions:
            if is_hazard(s) and s.get("ended") is None:
                s["ended"] = self.clock() if now is None else now

    def get_session(self, session_id: str | None) -> dict | None:
        if not session_id:
            return None
        for s in reversed(self.sessions):
            if s.get("id") == session_id:
                return s
        return None

    def _new_id(self, now: float) -> str:
        base = "session_" + _time.strftime("%Y%m%d_%H%M%S", _time.localtime(now))
        existing = {s.get("id") for s in self.sessions}
        if base not in existing:
            return base
        n = 2
        while f"{base}_{n}" in existing:
            n += 1
        return f"{base}_{n}"

    @staticmethod
    def _new_event_id() -> str:
        return uuid.uuid4().hex[:10]

    def _append_session_event(self, session: dict, ev: dict) -> dict:
        events = session.setdefault("events", [])
        events.append(ev)
        if len(events) > self.max_events_per_session:
            # Prefer dropping oldest detail action logs before primary events.
            idx = next((i for i, e in enumerate(events) if e.get("kind") == "action" and e.get("detail")), None)
            if idx is None:  # then the least valuable events: pictures with nothing in them
                idx = next((i for i, e in enumerate(events) if e.get("kind") == "camera" and e.get("status") == "trace"), 0)
            events.pop(idx)
        recompute_counts(session)
        return ev

    def on_alarm_state(
        self,
        old: str | None,
        new: str | None,
        attrs: dict,
        now: float | None = None,
        *,
        bypass_labels: list[str] | None = None,
        open_labels: list[str] | None = None,
        trigger_reason: str = "",
    ) -> dict | None:
        """Handle an alarm state transition (or initial startup state).

        Returns the active/closed session touched, if any.
        """
        if new in (None, *UNKNOWN_STATES):
            return None
        t = self.clock() if now is None else now
        arm_mode = attrs.get("arm_mode") or (new if new in ARMED_STATES else None)
        changed_by = attrs.get("changed_by")

        if new == DISARMED:
            s = self.active
            if s is None:
                return None
            s["ended"] = t
            s["end_reason"] = "cancelled" if old == ARMING else "over" if attrs.get("over") else "disarmed"
            if changed_by:
                s["disarmed_by"] = changed_by
            self._append_session_event(s, {
                "id": self._new_event_id(),
                "t": t,
                "kind": "alarm",
                "milestone": "disarmed",
                "state": DISARMED,
                "by": changed_by,
                "end_reason": s["end_reason"],
            })
            return s

        if new not in IN_SESSION_STATES:
            return None

        resumed = old in (None, *UNKNOWN_STATES)
        s = self.active
        started_now = False
        if s is None:
            s = {
                "id": self._new_id(t),
                "started": t,
                "ended": None,
                "mode": arm_mode,
                "initial_state": new,
                "end_reason": None,
                "by": changed_by,
                "disarmed_by": None,
                "bypassed": list(bypass_labels or []),
                "peak_level": 0,
                "triggered": False,
                "resumed": resumed,
                "counts": {k: 0 for k in COUNT_KEYS},
                "events": [],
            }
            self.sessions.append(s)
            started_now = True
        else:
            if arm_mode:
                s["mode"] = arm_mode
            if bypass_labels is not None and new in ARMED_STATES and old in (DISARMED, ARMING, None, *UNKNOWN_STATES):
                s["bypassed"] = list(bypass_labels)
            if changed_by and not s.get("by") and new in (*ARMED_STATES, ARMING):
                s["by"] = changed_by

        lvl = 3 if new == TRIGGERED else 1 if new == PENDING else s.get("peak_level", 0)
        s["peak_level"] = max(s.get("peak_level", 0), lvl)
        if new == TRIGGERED:
            s["triggered"] = True

        # Avoid duplicate milestone when the alarm comes back mid-session in the same state (a restart).
        last_alarm = next((e for e in reversed(s["events"]) if e.get("kind") == "alarm"), None)
        if started_now:
            milestone = "resumed" if resumed else ("armed" if new in ARMED_STATES else new)
            ev: dict[str, Any] = {
                "id": self._new_event_id(),
                "t": t,
                "kind": "alarm",
                "milestone": milestone,
                "state": new,
                "mode": s["mode"],
                "by": changed_by,
            }
            if bypass_labels:
                ev["bypassed"] = list(bypass_labels)
            if open_labels:
                ev["sensors"] = list(open_labels)
            if new == PENDING and attrs.get("delay"):
                ev["delay"] = float(attrs["delay"])
            if trigger_reason:
                ev["reason"] = trigger_reason
            if attrs.get("home"):
                ev["home"] = True  # vigie_alarm.trigger with people home: the alert groups are told whatever the mode
            self._append_session_event(s, ev)
        elif old == new == TRIGGERED and attrs.get("home"):  # a night alarm, then vigie_alarm.trigger
            self._append_session_event(s, {"id": self._new_event_id(), "t": t, "kind": "alarm", "milestone": "triggered",
                                           "state": TRIGGERED, "mode": s["mode"], "reason": trigger_reason or None,
                                           "home": True})
        elif old != new and not (resumed and last_alarm and last_alarm.get("state") == new):
            if new == PENDING:
                self._append_session_event(s, {
                    "id": self._new_event_id(),
                    "t": t,
                    "kind": "alarm",
                    "milestone": "pending",
                    "state": PENDING,
                    "mode": s["mode"],
                    "sensors": list(open_labels or []),
                    "delay": float(attrs["delay"]) if attrs.get("delay") else None,
                })
            elif new == TRIGGERED:
                self._append_session_event(s, {
                    "id": self._new_event_id(),
                    "t": t,
                    "kind": "alarm",
                    "milestone": "triggered",
                    "state": TRIGGERED,
                    "mode": s["mode"],
                    "reason": trigger_reason or None,
                    **({"home": True} if attrs.get("home") else {}),
                })
            elif new in ARMED_STATES:
                milestone = "rearmed" if old in (PENDING, TRIGGERED) else "armed"
                ev = {
                    "id": self._new_event_id(),
                    "t": t,
                    "kind": "alarm",
                    "milestone": milestone,
                    "state": new,
                    "mode": s["mode"],
                    "by": changed_by,
                }
                if bypass_labels:
                    ev["bypassed"] = list(bypass_labels)
                self._append_session_event(s, ev)
            elif new == ARMING:
                self._append_session_event(s, {
                    "id": self._new_event_id(),
                    "t": t,
                    "kind": "alarm",
                    "milestone": "arming",
                    "state": ARMING,
                    "mode": s["mode"],
                    "by": changed_by,
                })
        return s

    def close_stale(self, now: float | None = None) -> dict | None:
        """Close an unclosed session left in storage when startup finds the alarm disarmed."""
        s = self.active
        if s is None:
            return None
        t = self.clock() if now is None else now
        s["ended"] = t
        s["end_reason"] = "closed_on_startup"
        self._append_session_event(s, {
            "id": self._new_event_id(),
            "t": t,
            "kind": "alarm",
            "milestone": "closed_on_startup",
            "state": DISARMED,
        })
        return s

    def record_event(self, event: dict, *, session_id: str | None = None, now: float | None = None) -> dict:
        """Attach an event to the specified/active session, or to system_events if disarmed."""
        event.setdefault("id", self._new_event_id())
        event.setdefault("t", self.clock() if now is None else now)
        target = self.get_session(session_id) if session_id else self.active
        if target is None and not session_id and self.sessions:
            last = self.last
            ended = last.get("ended") if last is not None else None
            if last is not None and ended is not None and event["t"] - ended <= CLOSE_GRACE and event.get("kind") in ("action", "camera"):
                target = last
        if target is not None:
            event["session_id"] = target["id"]
            if event.get("kind") == "garden":
                lvl = int(event.get("level") or 2)
                target["peak_level"] = max(target.get("peak_level", 0), 2 if lvl >= 1 else 0)
            if is_hazard(target) and event.get("hazard") and event["hazard"] not in target["hazards"]:
                target["hazards"].append(event["hazard"])
                target["name"] = ", ".join(x for x in (target["name"], event.get("name")) if x)
            self._append_session_event(target, event)
        else:
            event["session_id"] = None
            self.system_events.append(event)
        if self.on_record is not None:
            self.on_record(event)
        return event

    def set_visit(self, on: bool, now: float | None = None, by: str = "", record: str | None = None) -> bool:
        """A visit started or ended: a `visit_started` / `visit_ended` event in the arm session going on (its
        incident span, see incident_spans; `by`: who started or ended it, `record`: its capture folder). Also
        how startup makes the session agree with the visit state (one ended while HA was down). No session
        (disarmed): nothing, a visit only runs while armed and the disarm closes its span. True if recorded."""
        s = self.active
        if s is None or (open_visit(s) is not None) == on:
            return False
        ev: dict[str, Any] = {"id": self._new_event_id(), "t": self.clock() if now is None else now,
                              "kind": "alarm", "milestone": "visit_started" if on else "visit_ended",
                              "by": by or None}
        if on and record:
            ev["record"] = record
        self.record_event(ev)
        return True

    def recompute(self, session_id: str | None) -> None:
        s = self.get_session(session_id)
        if s is not None:
            recompute_counts(s)

    def summaries(self) -> list[dict]:
        """Session metadata and event counts (without the full events array), oldest-last."""
        out = []
        for s in self.sessions:
            out.append({
                "id": s["id"],
                **(hazard_summary(s) if is_hazard(s) else {}),
                "started": s["started"],
                "ended": s.get("ended"),
                "mode": s.get("mode"),
                "initial_state": s.get("initial_state"),
                "end_reason": s.get("end_reason"),
                "by": s.get("by"),
                "disarmed_by": s.get("disarmed_by"),
                "bypassed": list(s.get("bypassed") or ()),
                "peak_level": s.get("peak_level", 0),
                "triggered": bool(s.get("triggered")),
                "resumed": bool(s.get("resumed")),
                "counts": dict(s.get("counts") or {}),
                "incidents": [] if is_hazard(s) else span_summaries(s, self.clock()),
                "event_count": sum(1 for e in (s.get("events") or ()) if not is_recording(e)),
                "primary_count": sum(
                    1 for e in (s.get("events") or ())
                    if not is_recording(e) and not (e.get("kind") == "action" and e.get("detail"))
                ),
            })
        return out

    def load(self, data: dict, confirm_threshold: float = 0.5) -> None:
        self.sessions.clear()
        self.system_events.clear()
        raw_sessions = data.get("sessions")
        if isinstance(raw_sessions, list):
            for s in raw_sessions[-self.max_sessions:]:
                if not isinstance(s, dict) or "id" not in s:
                    continue
                s = dict(s)
                evs = [e for e in (s.get("events") or ()) if isinstance(e, dict)]
                for e in evs:
                    close_interrupted(e, confirm_threshold)
                s["events"] = evs[-self.max_events_per_session:]
                recompute_counts(s)
                self.sessions.append(s)
        raw_sys = data.get("system_events")
        if isinstance(raw_sys, list):
            for e in raw_sys:
                if isinstance(e, dict):
                    close_interrupted(e, confirm_threshold)
                    self.system_events.append(e)

    def prune(self, before: float) -> int:
        """Drop the sessions that ended before `before`, and the events outside sessions older than it
        (retention.keep). A session still open is kept whole. How many were dropped."""
        n = 0
        keep = [s for s in self.sessions if s.get("ended") is None or float(s["ended"]) >= before]
        if len(keep) != len(self.sessions):
            n += len(self.sessions) - len(keep)
            self.sessions.clear()
            self.sessions.extend(keep)
        sys_keep = [e for e in self.system_events if float(e.get("t") or 0) >= before]
        if len(sys_keep) != len(self.system_events):
            n += len(self.system_events) - len(sys_keep)
            self.system_events.clear()
            self.system_events.extend(sys_keep)
        return n

    def dump(self) -> dict:
        return {
            "sessions": list(self.sessions),
            "system_events": list(self.system_events),
        }


INCIDENT_WINDOW = 300.0  # s: an incident this recent makes its camera, contact or siren glow orange on the panel


def recent_incidents(session: dict | None, now: float, window: float = INCIDENT_WINDOW) -> dict[str, dict[str, list]]:
    """What happened to each camera and contact in the last `window` s of an arm session (the panel's
    orange glow): {"cameras": {room: [{"what", "t"}...]}, "contacts": {entity: [...]}, "sirens": {key: [...]}},
    newest first; each glows on its own item (a door's dot, a siren's icon, a camera's picture).

    Counted: a contact opened (not during the exit delay: that's someone leaving), a person on a
    camera (detected and trusted, or confirmed by Gemini), a camera that stopped answering, a siren
    unreachable (alerted)."""
    out: dict[str, dict[str, list]] = {"cameras": {}, "contacts": {}, "sirens": {}}
    if not session:
        return out
    for ev in reversed(session.get("events") or ()):
        t = float(ev.get("t") or 0)
        if not 0 <= now - t <= window:
            continue  # not strictly in time order (a recording is dated from its clip's start)
        kind = ev.get("kind")
        if kind == "contact" and ev.get("entity") and ev.get("alarm") != ARMING:
            out["contacts"].setdefault(ev["entity"], []).append({"what": "opened", "t": t})
        elif kind == "camera" and ev.get("room") and ev.get("status") in (STATUS_HUMAN, STATUS_LIKELY_HUMAN):
            out["cameras"].setdefault(ev["room"], []).append({"what": "person", "t": t})
        elif kind == "tamper" and ev.get("event") == "camera_lost" and ev.get("room"):
            out["cameras"].setdefault(ev["room"], []).append({"what": "lost", "t": t})
        elif kind == "tamper" and ev.get("event") == "siren_lost" and ev.get("siren"):
            out["sirens"].setdefault(ev["siren"], []).append({"what": "lost", "t": t})
    return out
