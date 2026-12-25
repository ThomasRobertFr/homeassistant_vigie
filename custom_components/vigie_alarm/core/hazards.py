"""Fire, leaks and the house's own hazards: what follows from a detector going off. Pure.

A hazard is an incident of its own, beside the alarm: it never changes the alarm's state, and works in every one of
them. `Hazards` is fed the detectors' states (`detector`), someone having seen it (`seen`), the state of what it shuts
off (`step`) and its timers, and answers commands; `hazards.py` (the HA layer) carries them out.

- A detector going off starts, or starts again, its hazard's `Run`: who is told (`notify`), the spoken message and the
  sirens (`Config.hazards[key].warn(situation)`), each at its own time from the detection, and what is shut off. The
  situation (`hazard_situation`) is the one at the detection.
- Another detector going off during the warning adds its own times to it: what sounds goes on, the phones are told
  again, and the new place is said next (each message names one detector, in turn: those are ready without internet).
- The warning stops when someone has seen it, when all its detectors are clear, or when its steps are over; a detector
  going off again starts it again, unless it only flapped (clear for less than FLAP).
- Everything that warns shares one loop: when a message is due, the sirens pause, every run's message is said, and the
  sirens fill the time until the next one (`voice.every`).
- One record for all of them (`record`: the capture's folder), until each run's `record_for` is over.

Every change goes through `step()`, which does what is due now and sets one timer for what comes next: after a restart
(`restore`), the same call takes over where it was."""

from __future__ import annotations

import math
import time as _time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Iterable, Optional

from .commands import (CancelTimer, ChatPost, Command, HazardRecord, HazardSirens, Notify, Operate, RecordEvent,
                       StartTimer)
from .config import NOTIFY_GROUPS, NOTIFY_PHONES, Config, Hazard, HazardNotify
from .const import (ACTION_HAZARD_SEEN, ARMED_AWAY, ARMED_NIGHT, ARMED_VACATION, ARMING, DISARMED, HAZARD_PREFIX,
                    T_DETECTORS_LOST, T_HAZARD, UNKNOWN_STATES)
from .whatsapp import home_name

__all__ = ["Hazards", "Run", "Shut", "hazard_situation", "speech_seconds"]

FLAP = 60  # s: a detector clear for less than this and on again hasn't gone off again
SIREN_FIRST = 10  # s of sirens before the first message when both start together
SIREN_MIN = 5  # s of sirens at least between two messages, however long they are
LOST_AFTER = 600  # s: a detector unavailable for this long is told
CHARS_PER_S = 13  # a voice reads about this many characters a second
SPEECH_LEAD = 3  # s: the sirens stopping, the speaker starting


def hazard_situation(state: Optional[str], arm_mode: Optional[str], visitor: bool, residents: Optional[str]) -> str:
    """"home", "night" or "away" (config.HAZARD_SITUATIONS). `residents`: Engine.person_state (None: none set).
    Night: night mode. Away: armed away or vacation, or disarmed with every resident gone. A visit and the exit
    delay: someone is in the house."""
    if visitor or state == ARMING:
        return "home"
    if state in (None, DISARMED) or arm_mode is None:
        return "home" if residents in (None, "home", *UNKNOWN_STATES) else "away"
    return "night" if arm_mode == ARMED_NIGHT else "away" if arm_mode in (ARMED_AWAY, ARMED_VACATION) else "home"


def speech_seconds(text: str) -> float:
    """About how long the sirens are quiet for a message: estimated from its length."""
    return SPEECH_LEAD + len(text) / CHARS_PER_S


@dataclass
class Shut:
    """What a run shuts off, until it is done or given up."""
    entity: str
    to: str
    hazard: str
    left: int  # tries left
    tries: int
    every: float
    due: float
    sent: bool = False


@dataclass
class Run:
    """One hazard going on."""
    hazard: str
    started: float  # the detection that started this warning
    first: float  # its first detection in this incident
    situation: str
    entities: list[str]  # its detectors that went off in this incident
    seen: bool = False
    told: list[int] = field(default_factory=list)  # the `notify` entries sent
    next_voice: Optional[float] = None  # None: not said yet
    unseen_told: bool = False
    off_at: dict[str, float] = field(default_factory=dict)  # detector -> it cleared then
    detected: list[float] = field(default_factory=list)  # this warning's detections: its steps' times count from each
    turn: int = 0  # how many messages were said since the last detection

    def __post_init__(self) -> None:
        self.detected = self.detected or [self.started]


class Hazards:
    def __init__(self, cfg: Config, situation: Callable[[], str], state_of: Callable[[str], Optional[str]],
                 clock: Optional[Callable[[], float]] = None, name_of: Optional[Callable[[str], str]] = None) -> None:
        self.cfg, self.situation, self.state_of, self.clock = cfg, situation, state_of, clock or _time.time
        self.name_of = name_of or (lambda entity: entity)  # how an entity is called in the notifications
        self.detectors = cfg.detectors()
        self.known: dict[str, str] = {}  # detector -> its last on / off, kept while it is unavailable
        self.gone: dict[str, float] = {}  # detector -> unavailable since
        self.lost: set[str] = set()  # those told
        self.runs: dict[str, Run] = {}
        self.shuts: list[Shut] = []
        self.record: Optional[str] = None  # the incident's folder; set while there is one
        self.started = 0.0
        self.sirens_on = False
        self.sirens_at = 0.0
        self.quiet_until = 0.0  # the sirens pause until then, for a message
        self.last: Optional[dict] = None  # the incident that just ended: folder, hazards, labels, minutes
        self.events: list[tuple[str, dict]] = []  # public events, drained by the HA layer

    # ---- what the HA layer reads
    def on(self, key: str) -> bool:
        """A detector of this hazard is on now."""
        return any(d.hazard == key and self.known.get(e) == "on" for e, d in self.detectors.items())

    def warning(self) -> list[str]:
        """The hazards going on that nobody has seen, their detectors still on."""
        return [k for k, r in self.runs.items() if self._active(r)]

    def now(self) -> list[dict]:
        """The hazards with a detector on now, for the panel: {key, name, labels (their detectors), warning}."""
        warning = self.warning()
        return [{"key": key, "name": hz.name, "warning": key in warning,
                 "labels": [d.name for e, d in self.detectors.items() if d.hazard == key and self.known.get(e) == "on"]}
                for key, hz in self.cfg.hazards.items() if self.on(key)]

    def labels(self, run: Run) -> str:
        """Its detectors' names: those on now, else those that went off."""
        return ", ".join(reversed(self._names(run)))

    def _names(self, run: Run) -> list[str]:
        """`labels`, the last one that went off first."""
        on = [e for e in run.entities if self.known.get(e) == "on"] or run.entities
        names = list(dict.fromkeys(self.detectors[e].name for e in on if e in self.detectors))
        return names[::-1]

    # ---- inputs
    def detector(self, entity: str, state: Optional[str]) -> list[Command]:
        """A detector's state, as it is now (at a start too: one on that wasn't known on went off meanwhile)."""
        if entity not in self.detectors:
            return []
        now, before = self.clock(), self.known.get(entity)
        if state in (None, "unavailable"):
            if entity in self.gone:
                return []
            self.gone[entity] = now
            return self._lost_timer()
        out: list[Command] = []
        self.lost.discard(entity)  # also one told before a restart, which `gone` doesn't know
        if self.gone.pop(entity, None) is not None:
            out = self._lost_timer()
        if state not in ("on", "off") or state == before:
            return out
        self.known[entity] = state
        run = self.runs.get(self.detectors[entity].hazard)
        if state == "off":
            if run is None or entity not in run.entities:
                return out
            run.off_at[entity] = now
            return [*out, self._note(run, "cleared", entity=entity), *self.step()]
        return [*out, *self._went_off(entity, now)]

    def seen(self, by: str = "") -> list[Command]:
        """Someone has seen every hazard going on: nothing sounds any more, nobody else is told. The recording and
        what is being shut off go on."""
        out: list[Command] = []
        for run in self.runs.values():
            if not run.seen:
                run.seen = True
                self.events.append(("hazard_seen", {"hazard": run.hazard, "by": by or None}))
                out.append(self._note(run, "seen", by=by or None))
        return [*out, *self.step()] if out else []

    def timer_fired(self, name: str) -> list[Command]:
        return self._tell_lost() if name == T_DETECTORS_LOST else self.step() if name == T_HAZARD else []

    # ---- a detector goes off
    def _went_off(self, entity: str, now: float) -> list[Command]:
        det = self.detectors[entity]
        hz, run = self.cfg.hazards[det.hazard], self.runs.get(det.hazard)
        if run is not None and entity in run.entities and now - run.off_at.get(entity, -math.inf) < FLAP:
            return [self._note(run, "on_again", entity=entity), *self.step()]
        out: list[Command] = []
        if self.record is None:
            self.started = now
            self.record = HAZARD_PREFIX + _time.strftime("%Y%m%d_%H%M%S", _time.localtime(now))
            out.append(HazardRecord(self.record))
        entities = [*(e for e in (run.entities if run else ()) if e != entity), entity]
        old = run if run is not None and not run.seen and any(self.known.get(e) == "on" for e in run.entities if e != entity) else None
        run = self.runs[hz.key] = Run(hz.key, now, run.first if run else now, self.situation(), entities,
                                      off_at=run.off_at if run else {})
        if old is not None:  # the house is being warned already: that goes on, the new place said next
            run.started, run.detected = old.started, [*old.detected, now]
            run.next_voice = None if old.next_voice is None else now
        self.shuts = [s for s in self.shuts if s.hazard != hz.key]
        self.shuts += [Shut(x.entity, x.to, hz.key, x.tries, x.tries, x.retry_every, now) for x in hz.shut_off]
        self.events.append(("hazard", {"hazard": hz.key, "zone": det.zone, "entity": entity, "label": det.name,
                                       "situation": run.situation}))
        return [*out, self._note(run, "detected", entity=entity, situation=run.situation), *self.step()]

    def _note(self, run: Run, milestone: str, entity: str = "", **kw: Any) -> RecordEvent:
        """A line of the hazard's journal session."""
        det = self.detectors.get(entity)
        where = {"entity": entity, "room": det.zone, "label": det.name} if det else {}
        return RecordEvent({"kind": "hazard", "milestone": milestone, "hazard": run.hazard,
                            "name": self.cfg.hazards[run.hazard].name, **where, **kw})

    # ---- what is due
    def _active(self, run: Run) -> bool:
        return not run.seen and any(self.known.get(e) == "on" for e in run.entities)

    def _in_step(self, run: Run, step: Any, now: float) -> bool:
        return step is not None and any(t + step.after <= now < t + step.after + step.duration for t in run.detected)

    def step(self) -> list[Command]:
        """Everything that is due now, then the timer of what comes next."""
        now = self.clock()
        if self.record is None:
            return []
        out = self._shut_step(now)
        for run in self.runs.values():
            if self._active(run):
                out += [*self._notify_step(run, now), *self._unseen_step(run, now)]
        said = self._voice_step(now)
        out += [*self._sirens_step(now), *said]  # the sirens stop before the message is said
        if self._over(now):
            return [*out, *self._end(now), CancelTimer(T_HAZARD)]
        return [*out, StartTimer(T_HAZARD, max(0.5, self._next(now) - now))]

    def _shut_step(self, now: float) -> list[Command]:
        out: list[Command] = []
        for s in list(self.shuts):
            run = self.runs[s.hazard]
            if s.sent and self.state_of(s.entity) == s.to:
                self.shuts.remove(s)
                self.events.append(("hazard_shut_off", {"hazard": s.hazard, "entity": s.entity, "done": True}))
                out.append(self._note(run, "shut_off", shut=s.entity, to=s.to, tries=s.tries - s.left))
            elif now >= s.due and s.left > 0:
                s.left, s.sent, s.due = s.left - 1, True, now + s.every
                out.append(Operate(s.entity, s.to))
            elif now >= s.due:
                self.shuts.remove(s)
                self.events.append(("hazard_shut_off", {"hazard": s.hazard, "entity": s.entity, "done": False}))
                name = self.cfg.hazards[s.hazard].name
                out += [self._note(run, "shut_off_failed", shut=s.entity, to=s.to, tries=s.tries),
                        Notify(self.cfg.t("hazards.shut_title", hazard=name),
                               self.cfg.t("hazards.shut_body", name=self.name_of(s.entity), tries=s.tries),
                               {"tag": f"vigie_shut_{s.entity}", "level": "alarm"}, "shut_off_failed",
                               {"hazard": name, "name": self.name_of(s.entity)})]
        return out

    def _entry_after(self, n: HazardNotify, chat: bool) -> float:
        return n.after if n.after is not None else self.cfg.whatsapp.start_after if chat else 0

    def _entries(self, run: Run) -> Iterable[tuple[int, HazardNotify, bool, tuple]]:
        """What a run sends in its situation: (its id, the entry, to chats, who): an entry's phones and its chats
        apart, since their default times differ."""
        for i, n in enumerate(self.cfg.hazards[run.hazard].notify):
            if run.situation not in n.when:
                continue
            phones, chats = [], []
            for to in n.to:
                if to == NOTIFY_PHONES:
                    phones += self.cfg.notify.targets
                elif to == NOTIFY_GROUPS:
                    chats += self.cfg.whatsapp.alert_chats
                else:
                    (chats if "@" in to else phones).append(to)
            for j, who in enumerate((phones, chats)):
                if who:
                    yield 2 * i + j, n, bool(j), tuple(dict.fromkeys(who))

    def _notify_step(self, run: Run, now: float) -> list[Command]:
        out: list[Command] = []
        hz, label = self.cfg.hazards[run.hazard], self.labels(run)
        at = _time.strftime("%H:%M", _time.localtime(run.detected[-1]))
        for i, n, chat, who in self._entries(run):
            if i in run.told or now < run.started + self._entry_after(n, chat):
                continue
            run.told.append(i)
            if chat:
                out.append(ChatPost(who, self.cfg.t("hazards.chat", home=home_name(self.cfg), hazard=hz.name, label=label, time=at)))
                continue
            names = ", ".join(self.name_of(x.entity) for x in hz.shut_off)
            out.append(self._phones(run, hz, "hazard", self.cfg.t("hazards.title", hazard=hz.name, label=label),
                                    self.cfg.t("hazards.body_shut", time=at, names=names) if names
                                    else self.cfg.t("hazards.body", time=at), n.level or hz.level, who))
        return out

    def _unseen_step(self, run: Run, now: float) -> list[Command]:
        """The voice and the sirens are over and nobody has seen it: the phones already told hear it once more."""
        end = self._steps_end(run)
        if run.unseen_told or end == run.started or now < end:
            return []
        run.unseen_told = True
        hz = self.cfg.hazards[run.hazard]
        return [self._phones(run, hz, "hazard_unseen", self.cfg.t("hazards.unseen_title", hazard=hz.name),
                             self.cfg.t("hazards.unseen_body", label=self.labels(run), minutes=round((now - run.started) / 60)),
                             "alarm", who) for i, _n, chat, who in self._entries(run) if not chat and i in run.told]

    def _phones(self, run: Run, hz: Hazard, kind: str, title: str, body: str, level: str, who: tuple) -> Notify:
        zone = self.detectors[run.entities[-1]].zone
        return Notify(title, body, {"tag": f"vigie_hazard_{hz.key}", "level": level, "url": "/vigie_alarm", "zone": zone,
                                    "actions": [{"action": ACTION_HAZARD_SEEN, "title": self.cfg.t("hazards.button_seen")}]},
                      kind, {"hazard": hz.name, "label": self.labels(run)}, targets=who)

    def _voice_on(self, run: Run, now: float) -> bool:
        voice = self.cfg.hazards[run.hazard].warn(run.situation).voice
        return self._active(run) and self._in_step(run, voice, now) and run.next_voice != math.inf

    def _voice_due(self, run: Run) -> float:
        """When its message is said next (the first time: a little after the sirens, when they start together)."""
        warn = self.cfg.hazards[run.hazard].warn(run.situation)
        assert warn.voice is not None
        if run.next_voice is not None:
            return run.next_voice
        together = warn.sirens is not None and warn.sirens.after == warn.voice.after
        return run.started + warn.voice.after + (min(SIREN_FIRST, warn.voice.duration / 2) if together else 0)

    def _voice_step(self, now: float) -> list[Command]:
        speaking = [r for r in self.runs.values() if self._voice_on(r, now)]
        if not any(now >= self._voice_due(r) for r in speaking):
            return []
        out: list[Command] = []
        pause, longest = 0.0, {}
        for run in speaking:
            if run.next_voice is None and now < self._voice_due(run):
                continue  # its first message isn't due: the sirens first
            hz = self.cfg.hazards[run.hazard]
            names = self._names(run)
            say = self.cfg.say(hz.message, list(self.cfg.speakers), text=self.cfg.hazard_text(hz, names[run.turn % len(names)]))
            run.turn += 1
            if say:
                out += say
                pause += speech_seconds(say[0].text)
            voice = hz.warn(run.situation).voice
            every = voice.every if voice is not None else 0
            longest[run.hazard] = every if every else 0 if run.turn < len(names) else math.inf  # said once: each place
        for key, every in longest.items():
            self.runs[key].next_voice = now + max(every, pause + SIREN_MIN)
        self.quiet_until = now + pause
        return out

    def _sirens_step(self, now: float) -> list[Command]:
        want = now >= self.quiet_until and any(
            self._active(r) and self._in_step(r, self.cfg.hazards[r.hazard].warn(r.situation).sirens, now)
            for r in self.runs.values())
        if want == self.sirens_on and not (want and now - self.sirens_at >= self.cfg.triggered.siren_refresh):
            return []
        self.sirens_on, self.sirens_at = want, now
        return [HazardSirens(want)]

    def _steps_end(self, run: Run) -> float:
        """When its last step is over (its start: it has none)."""
        warn = self.cfg.hazards[run.hazard].warn(run.situation)
        return max([run.started, *(run.detected[-1] + s.after + s.duration for s in (warn.voice, warn.sirens) if s is not None)])

    def _over(self, now: float) -> bool:
        return not self.shuts and all(now >= self._ends(r) for r in self.runs.values())

    def _ends(self, run: Run) -> float:
        end = run.detected[-1] + self.cfg.hazards[run.hazard].record_for
        return max(end, self._steps_end(run)) if self._active(run) else end

    def _next(self, now: float) -> float:
        """When something is due next."""
        times = [s.due for s in self.shuts]
        for run in self.runs.values():
            times.append(self._ends(run))
            if not self._active(run):
                continue
            warn = self.cfg.hazards[run.hazard].warn(run.situation)
            times += [t + s.after + d for t in run.detected for s in (warn.voice, warn.sirens) if s is not None for d in (0, s.duration)]
            times += [run.started + self._entry_after(n, chat) for i, n, chat, _ in self._entries(run) if i not in run.told]
            if self._voice_on(run, now):
                times.append(self._voice_due(run))
        times.append(self.quiet_until)
        if self.sirens_on:
            times.append(self.sirens_at + self.cfg.triggered.siren_refresh)
        return min((t for t in times if t > now), default=now + 60)

    def _end(self, now: float) -> list[Command]:
        """Every run's recording is over: the incident ends."""
        runs = list(self.runs.values())
        names = [self.cfg.hazards[r.hazard].name for r in runs]
        self.last = {"folder": self.record, "hazards": [r.hazard for r in runs], "name": ", ".join(names),
                     "label": ", ".join(dict.fromkeys(self.labels(r) for r in runs)),
                     "minutes": round((now - self.started) / 60)}
        self.events.append(("hazard_over", {"hazards": self.last["hazards"], "minutes": self.last["minutes"],
                                            "ended": self.record}))
        self.runs, self.shuts, self.record, self.quiet_until = {}, [], None, 0.0
        return [HazardRecord(None)]

    # ---- detectors that don't answer
    def _lost_timer(self) -> list[Command]:
        due = [t + LOST_AFTER for e, t in self.gone.items() if e not in self.lost]
        return [StartTimer(T_DETECTORS_LOST, max(1.0, min(due) - self.clock())) if due else CancelTimer(T_DETECTORS_LOST)]

    def _tell_lost(self) -> list[Command]:
        now = self.clock()
        new = sorted(e for e, t in self.gone.items() if e not in self.lost and now >= t + LOST_AFTER)
        self.lost.update(new)
        if not new:
            return self._lost_timer()
        labels = ", ".join(f"{self.cfg.hazards[d.hazard].name} ({d.name})" for d in (self.detectors[e] for e in new))
        return [*self._lost_timer(), Notify(self.cfg.t("hazards.lost_title"), self.cfg.t("hazards.lost_body", labels=labels),
                                            {"tag": "vigie_detectors", "level": "important"}, "detector_lost", {"labels": labels})]

    # ---- a restart
    def dump(self) -> dict:
        return {"known": dict(self.known), "lost": sorted(self.lost), "record": self.record, "started": self.started,
                "runs": [asdict(r) for r in self.runs.values()], "shuts": [asdict(s) for s in self.shuts]}

    def restore(self, saved: Any) -> None:
        """What `dump` gave, before the detectors' states are fed: what is no longer in the configuration is dropped,
        and anything unreadable is a fresh start. `resume()` carries on."""
        if not isinstance(saved, dict):
            return
        try:
            self.known = {str(e): str(v) for e, v in (saved.get("known") or {}).items() if e in self.detectors}
            self.lost = {str(e) for e in saved.get("lost") or () if e in self.detectors}
            if not saved.get("record"):
                return
            runs = [Run(**r) for r in saved["runs"]]
            for run in runs:
                run.entities = [e for e in run.entities if (d := self.detectors.get(e)) and d.hazard == run.hazard]
            kept = {r.hazard: r for r in runs if r.hazard in self.cfg.hazards and r.entities}
            shuts = [Shut(**s) for s in saved["shuts"] if s.get("hazard") in kept]
            if kept:
                self.record, self.started, self.runs, self.shuts = str(saved["record"]), float(saved["started"]), kept, shuts
        except (TypeError, ValueError, KeyError, AttributeError):
            self.runs, self.shuts, self.record = {}, [], None

    def resume(self) -> list[Command]:
        """After a restart, once the detectors were fed: the recording goes on into the same folder, and the warning
        where it was."""
        return [HazardRecord(self.record), *self.step()] if self.record is not None else []
