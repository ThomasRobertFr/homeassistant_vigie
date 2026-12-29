"""The demo's week, made by Vigie's own logic: a scripted week (`script_week`) of inputs (doors, phones leaving and
coming home, camera detections, a visit, the night schedule, a code entered, a camera unplugged) fed to
core/engine.py and core/sessions.py with a fake clock. The engine's commands are carried out here as the HA layer
would, in short: its timers fire, its alarm states and events go to the session manager, its person checks,
camera checks, garden checks and summaries get an answer from the script's scene (what each camera sees at that
moment) and are written as Vigie writes them (camera events, vision model calls with Vigie's own prompts,
journal lines). The motion sensors pulse with the scenes, and now and then while someone is home.

    week = simulate(cfg, start, end, seed)   # -> Week: story (story.py), motion pulses, the state at `end`
    week.moments["alarm"]                    # the same week as it stood during the break-in's alarm

The script is written for the demo house (house/): its zones (LIVING, KITCHEN, the garden zone), its doors and
windows (FORCED: the window the intruder forces). The pictures are placeholder paths (camera, time):
generate.py gives each a picture of its camera for its hour.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import heapq
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

from story import Story, VIGIE  # noqa: F401  (story puts Vigie's core on sys.path)

from core.area import siren_rooms  # noqa: E402
from core.commands import (AlarmChanged, AllLightsOff, ArmAway, ArmNight, CameraLeds, CancelTimer,  # noqa: E402
                           CheckCameras, CheckGarden, Chime, ClearNotification, CloseBlinds, Disarm, GardenSiren,
                           GroupPost, LightOff, LightOn, Notify, PersonCheck, Presence, Privacy, RecordEvent, Say,
                           SirensOff, SirensOn, StartCapture, StartTimer, StopCapture, Summarize, TriggerAlarm,
                           UploadRecent)
from core.const import ARMED_STATES  # noqa: E402
from core.doors import door_joins  # noqa: E402
from core.engine import Engine  # noqa: E402
from core.events import EventFeed, event_context  # noqa: E402
from core.prompts import (ALARM_GOING_OFF, GARDEN_WATCH, RoomCheck, Verdict, frames_phrase,  # noqa: E402
                          household_part, room_check_prompt)
from core.sessions import SessionManager, classify_camera_event, detection_event  # noqa: E402
from core.summary import Picture, alarm_for, summary_prompt  # noqa: E402
from core.whatsapp import summary_text  # noqa: E402

import texts  # noqa: E402

LIVING, KITCHEN = "living_room", "kitchen"  # the demo house's zones the scenes happen in (the garden: cfg.garden.zone)
FORCED = "Kitchen window 1"  # the window the intruder forces (its label)
TRUSTED_HISTORY_EVERY = 15  # s (cameras.py): a trusted detection's timeline entry at most this often per camera
SUNRISE, SUNSET = 8.5, 17.0  # December, local hours: dark outside them


def stamp(t: float, fmt: str = "%Y%m%d_%H%M%S") -> str:
    return datetime.fromtimestamp(t).strftime(fmt)


@dataclass
class Week:
    story: Story
    motion: dict[str, list[dict]]  # entity -> history rows {"s", "lu"}
    contacts: dict[str, tuple[str, float]]  # door or window -> its last state ("on": open) and when it changed
    engine: dict  # Engine.snapshot() at the end
    alarm: dict  # vigie_alarm/state's "alarm" at the end
    last_summary: Optional[dict]
    llm_stats: dict
    start: float
    end: float  # the moment it stands at
    pings: dict[str, tuple[str, float]]  # camera -> its ping's last state ("on": answers) and when it changed
    offline: dict[str, list[list]]  # camera -> [[from, until or None]]: no picture then (unplugged)
    capture: Optional[dict]  # the capture to Drive running: {folder, started}
    last_check: Optional[dict]  # the last check round: {t, incident, rooms: {room: status}}
    sirens: tuple[bool, float]  # sounding, since
    moments: dict[str, "Week"] = field(default_factory=dict)  # name -> the week as it stood then


@dataclass
class Sim:
    cfg: Any
    t: float
    rng: random.Random

    def __post_init__(self) -> None:
        self.engine = Engine(self.cfg, clock=lambda: self.t)
        self.stamped = 0.0
        self.sm = SessionManager(clock=self.now, max_sessions=200, max_events_per_session=3000,
                                 max_system_events=3000)
        self.sm._new_event_id = lambda: f"{self.rng.getrandbits(40):010x}"  # type: ignore[method-assign]  # same seed, same ids
        self.queue: list = []
        self.seq = 0
        self.timers: dict[str, int] = {}
        self.calls: list[dict] = []
        self.prompts: dict[str, str] = {}
        self.doors: list[dict] = []  # door events (camera timelines, never in a session)
        self.motion: dict[str, list[dict]] = {}
        self.scenes: list[tuple[str, float, float, str]] = []  # (room, t0, t1, what)
        self.capture: Optional[dict] = None  # the incident's (or visit's) capture to Drive
        self.trusted_at: dict[str, float] = {}
        self.last_frame: dict[str, tuple[str, float]] = {}
        self.last_summary: Optional[dict] = None
        self.summary_i = 0
        self.after_seen: set[str] = set()
        self.last_privacy = (None, 0.0)
        self.door_last: dict[str, dict] = {}  # camera -> its latest door event
        self.contact_state: dict[str, tuple[str, float]] = {}  # door or window -> (state, since)
        self.ping_state: dict[str, tuple[str, float]] = {r: ("on", self.t) for r, c in self.cfg.cameras.items() if c.ping}
        self.offline: dict[str, list[list]] = {}
        self.last_check: Optional[dict] = None
        self.sirens = (False, self.t)
        self.moments: dict[str, Week] = {}
        self.start = self.t
        self.sensor = {k: next((s.entity for s in z.sensors if s.kind == "person"), "")
                       for k, z in self.cfg.zones.items()}
        self.contact_zone = {e: k for k, z in self.cfg.zones.items() for e in z.contacts}
        self.visit_source = ""
        self.feed = EventFeed(self.event_context, lambda _payload: None, lambda: self.t)
        self.handle(self.engine.restore_alarm(None))
        self.handle(self.engine.person_changed("home"))

    # ------------------------------------------------------------------ clock
    def now(self) -> float:
        """The time an event is stamped with: 1 ms past the fake clock and past the last stamp, as a real clock
        would have moved on (the panel tells a zone's events apart by their time)."""
        self.stamped = max(self.t, self.stamped) + 0.001
        return self.stamped

    def at(self, t: float, fn: Callable[[], None], timer: Optional[str] = None) -> None:
        self.seq += 1
        if timer:
            self.timers[timer] = self.seq
        heapq.heappush(self.queue, (t, self.seq, timer, fn))

    def run_until(self, end: float) -> None:
        while self.queue and self.queue[0][0] <= end:
            due, seq, timer, fn = heapq.heappop(self.queue)
            if timer is not None:
                if self.timers.get(timer) != seq:
                    continue  # cancelled, or started again since
                del self.timers[timer]
            self.t = max(self.t, due)
            self._dark()
            fn()
        self.t = max(self.t, end)

    def _dark(self) -> None:
        d = datetime.fromtimestamp(self.t)
        h = d.hour + d.minute / 60
        self.dark = h < SUNRISE or h >= SUNSET

    def later(self, lo: float, hi: float) -> float:
        return self.t + self.rng.uniform(lo, hi)

    # ------------------------------------------------------------------ journal
    def log(self, msg: str, detail: bool = True, rooms: Optional[list] = None, action: Optional[str] = None) -> None:
        ev: dict[str, Any] = {"kind": "action", "msg": msg, "detail": detail}
        if action:
            ev["action"] = action
        if rooms:
            ev["rooms"] = [r for r in rooms if r]
        self.sm.record_event(ev)

    def camera_event(self, room: str, entry: dict) -> dict:
        """journal._history_add: the camera's timeline and the session (or the system journal)."""
        entry.setdefault("t", self.now())
        entry.setdefault("alarm", self.engine.state)
        entry.setdefault("room", room)
        entry.setdefault("kind", "camera")
        entry.setdefault("burglary", False)
        for key, empty in (("frames", []), ("hd", None), ("verdict", None), ("first", None)):
            entry.setdefault(key, empty)
        entry["pending"] = False
        if "status" not in entry:
            entry["status"] = classify_camera_event(entry.get("mode", ""), entry.get("verdict"),
                                                    self.cfg.person_check.confirm, error=entry.get("error"),
                                                    has_images=bool(entry.get("frames") or entry.get("hd")))
        return self.sm.record_event(entry)

    # ------------------------------------------------------------------ pictures and model calls
    def cap(self, room: str, t: float, hd: bool = False) -> str:
        return (f"/media/vigie_alarm/capture/{stamp(t, '%Y-%m-%d')}/{room}/{room}_{stamp(t)}_{int(t * 1000) % 1000:03d}"
                + ("_hd" if hd else "") + ".jpg")

    def capturing(self) -> bool:
        return self.capture is not None

    def call(self, kind: str, room: Optional[str], model: str, prompt: str, images: list[str], answer: dict,
             duration: float) -> str:
        key = hashlib.sha1(prompt.encode()).hexdigest()[:10]
        self.prompts[key] = prompt
        cid = hashlib.sha1(f"{self.t}|{kind}|{room}|{len(self.calls)}".encode()).hexdigest()[:10]
        n_in = 600 + 1300 * len(images)
        self.calls.append({"id": cid, "t": self.t, "kind": kind, "room": room, "model": model, "prompt": key,
                           "images": list(images), "answer": answer, "error": None, "duration": round(duration, 1),
                           "usage": {"in": n_in, "out": self.rng.randint(60, 160),
                                     "thoughts": 0 if "lite" in model else self.rng.randint(150, 500)}})
        return cid

    def scene(self, room: str, t: Optional[float] = None) -> str:
        t = self.t if t is None else t
        hits = [w for r, t0, t1, w in self.scenes if r == room and t0 <= t <= t1]
        return hits[-1] if hits else "empty"

    def text(self, room: str, status: str, fallback: list[str]) -> str:
        """A recorded description of that camera and status, said in the light of the moment (night or day)."""
        night = ("night", "infrared", "dark")
        pool = [x for x in texts.RECORDED.get((room, status), ())
                if any(w in x.lower() for w in night) == self.dark] or fallback
        return self.rng.choice(pool)

    # ------------------------------------------------------------------ the engine's commands
    def handle(self, cmds: list) -> None:
        for cmd in cmds:
            self.execute(cmd)
        self.fire_events()

    # ------------------------------------------------------------------ the public events (bus.py)
    def event_context(self) -> dict:
        e, last = self.engine, (self.sm.sessions[-1] if self.sm.sessions else None)
        recent = last is not None and (last.get("ended") is None or self.t - float(last["ended"]) < 5)
        return event_context(state=e.state, arm_mode=e.arm_mode, visit=e.visitor, visit_source=self.visit_source,
                             test_mode=False, test_alarm=False,
                             session_id=last.get("id") if last is not None and recent else None,
                             incident=e.incident or e.capture)

    def fire_events(self) -> None:
        e = self.engine
        for etype, data in e.drain_events():
            self.feed.fire(etype, data)
        self.feed.look({"lockdown": self.event_context()["lockdown"], "sirens": e.sirens_on,
                        "sirens_reason": e.sirens_reason, "garden": e.garden_level})

    def execute(self, cmd: Any) -> None:  # noqa: C901 - one branch per command, as vigie.py's _execute
        cfg, e = self.cfg, self.engine
        if isinstance(cmd, StartTimer):
            self.at(self.t + cmd.seconds, lambda n=cmd.name: self.handle(e.timer_fired(n)), timer=cmd.name)
        elif isinstance(cmd, CancelTimer):
            self.timers.pop(cmd.name, None)
        elif isinstance(cmd, Say):
            self.log(f"🔊 {self.cfg.speaker_name(cmd.speaker)}: \"{cmd.text}\"")
        elif isinstance(cmd, Chime):
            siren = cfg.sirens.get(cmd.siren)
            self.log(f"🔔 chime {cmd.siren}", rooms=[siren.zone if siren else None])
        elif isinstance(cmd, SirensOn):
            if e.sirens_on and not self.sirens[0]:
                self.sirens = (True, self.t)
            if e.sirens_on:
                self.log(f"🚨 sirens ({cmd.group})", detail=False, rooms=siren_rooms(cfg, cmd.group))
        elif isinstance(cmd, CloseBlinds):
            self.log("🪟 closing all blinds")
        elif isinstance(cmd, CheckCameras):
            self.at(self.later(5, 9), lambda c=cmd: self.check_round(c))
        elif isinstance(cmd, CheckGarden):
            self.at(self.later(4, 7), self.garden_check)
        elif isinstance(cmd, GardenSiren):
            self.log(f"🌳 garden alarm sound ({cmd.seconds} s)", detail=False, rooms=[cfg.garden.zone])
        elif isinstance(cmd, LightOn):
            self.log(f"💡 turning on {cmd.entity}", rooms=[self.light_zone(cmd.entity)])
        elif isinstance(cmd, LightOff):
            self.log(f"💡 turning off {cmd.entity} (turned on by Vigie)", rooms=[self.light_zone(cmd.entity)])
        elif isinstance(cmd, AllLightsOff):
            self.log("💡 turning off every light (0 on)")
        elif isinstance(cmd, AlarmChanged):
            attrs = cmd.attrs or {}
            opened = list(attrs.get("open_sensors") or ())
            bypassed = list(attrs.get("bypassed_sensors") or ())
            touched = self.sm.on_alarm_state(cmd.old, cmd.new, attrs, open_labels=[cfg.label(x) for x in opened],
                                             bypass_labels=[cfg.label(x) for x in bypassed] if cmd.new in ARMED_STATES else None,
                                             trigger_reason=cmd.reason)
            if touched is not None and e.visitor:  # journal.py: a session opened during a visit carries it on
                self.sm.set_visit(True, record=e.visit_record)
        elif isinstance(cmd, (TriggerAlarm, Disarm, ArmAway, ArmNight)):
            self.log({TriggerAlarm: lambda c: f"🚨 triggering the alarm: {c.reason}",
                      Disarm: lambda c: "🔓 disarming",
                      ArmAway: lambda c: "🚶 arming away" + (" (\"Leaving\" button)" if c.notify else " (departure detected)"),
                      ArmNight: lambda c: "🌙 arming night mode"}[type(cmd)](cmd),
                     detail=not isinstance(cmd, TriggerAlarm))
            self.handle(e.request(cmd, by="Vigie"))  # vigie.py _alarm_requests
        elif isinstance(cmd, RecordEvent):
            ev = dict(cmd.event)
            if ev.get("event") == "camera_lost":  # vigie.py _execute: its last capture image
                gone = self.offline[ev["room"]][-1][0]
                ev.update(last_image=f"/media/demo/{ev['room']}/{datetime.fromtimestamp(gone).hour:02d}_0.jpg", last_image_t=gone - 3)
            self.sm.record_event(ev)
        elif isinstance(cmd, PersonCheck):
            self.at(self.later(3, 6), lambda c=cmd, t0=self.t: self.person_check(c, c.at or t0))
        elif isinstance(cmd, Presence):
            self.log(f"🧍 presence confirmed: {cmd.room}" + (f" ({cmd.reason})" if cmd.reason else ""), detail=False)
        elif isinstance(cmd, StartCapture):
            if self.capture is None or self.capture["folder"] != cmd.folder:
                self.capture = {"folder": cmd.folder, "started": self.t}
                self.log(f"🎞️ capture → {cmd.folder}: {len(cfg.capture.rooms)} cameras, every image to Drive")
        elif isinstance(cmd, StopCapture):
            if self.capture is not None:
                mins = (self.t - self.capture["started"]) / 60
                parts = [f"{r} {int(mins * 60 / cfg.capture.every)}+{int(mins * 60 / cfg.capture.hd_every)} HD"
                         for r in cfg.capture.rooms]
                self.log(f"🎞️ capture → {self.capture['folder']} ended after {mins:.1f} min: " + " · ".join(parts))
                self.capture = None
        elif isinstance(cmd, Privacy):
            what = f"👁️ cameras active ({cmd.situation})"
            if cmd.situation != "disarmed" and (self.last_privacy[0] != what or self.t - self.last_privacy[1] > 600):
                self.last_privacy = (what, self.t)
                self.log(what, action="privacy", rooms=[c.key for c in cfg.privacy])
        elif isinstance(cmd, Summarize):
            self.at(self.later(6, 10), lambda c=cmd: self.summarize(c.incident))
        elif isinstance(cmd, GroupPost):
            self.group_post(cmd.text, len(cmd.images))
        elif isinstance(cmd, UploadRecent):
            self.upload(cmd.folder, cmd.seconds)
        elif isinstance(cmd, SirensOff):
            if self.sirens[0]:
                self.sirens = (False, self.t)
        elif isinstance(cmd, (Notify, ClearNotification, CameraLeds)):
            pass  # the phone, the LEDs: nothing in the journal
        else:
            raise TypeError(f"no handler for {cmd}")

    def light_zone(self, entity: str) -> Optional[str]:
        if entity == self.cfg.garden.light:
            return self.cfg.garden.zone
        return LIVING if LIVING in entity or entity == self.cfg.garden.spots else None

    def group_post(self, text: str, n_images: int = 0) -> None:
        self.log(f"💬 alert group: {text[:120]}" + (f" (+ {n_images} pictures)" if n_images else ""))

    def upload(self, folder: str, seconds: int) -> None:
        n = self.rng.randint(1500, 1700) * seconds // 1800
        k = max(1, seconds // 300)
        self.log(f"☁️ incident {folder}: uploading the last {seconds // 60} min ({n} pictures in {k} archives, "
                 f"0 videos)")
        took = self.rng.uniform(40, 70)

        def done() -> None:
            self.log(f"☁️ incident {folder}: past {seconds // 60} min uploaded in {took / 60:.1f} min: {k}/{k} "
                     f"archives ({n} pictures, {n * 0.14:.0f} MB), 0/0 videos")
        self.at(self.t + took, done)

    # ------------------------------------------------------------------ person check (cameras.py)
    def person_check(self, cmd: PersonCheck, t0: float) -> None:
        cfg, room, mode = self.cfg, cmd.room, cmd.mode
        trig = {"sensor": cmd.sensor, "sensor_name": "Camera Person Detection", "sensor_kind": "person"} if cmd.sensor else {}
        if mode == "trusted":
            img = self.cap(room, self.t, hd=True)
            if self.t - self.trusted_at.get(room, 0) >= TRUSTED_HISTORY_EVERY:
                self.trusted_at[room] = self.t
                self.camera_event(room, {"t": t0, "mode": "trusted", "why": "sensor_alarm_active",
                                         "status": "likely_human", "frames": [img], "done": self.t, **trig})
            self.handle(self.engine.person_result(room, "trusted", None, 1, img))
            return
        n = cfg.person_check.frames
        if self.capturing():  # the capture's images around the detection
            frames = [self.cap(room, t0 + i * cfg.capture.every - 3, hd=(i % 3 == 0)) for i in range(n)]
            hd, borrowed = None, True
        else:
            base = f"/media/vigie_alarm/events/{stamp(t0, '%Y-%m-%d')}/{room}_{stamp(t0)}_{int(t0 * 1e6) % 1000000:06d}"
            frames = [f"{base}_{i}.jpg" for i in range(1, n + 1)]
            hd, borrowed = f"{base}_hd.jpg", False
        entry: dict[str, Any] = {"t": t0, "frames": frames, "hd": hd, **trig}
        shots = f"{len(frames)} images" + ("" if borrowed else " + HD")
        if mode == "evidence":
            entry.update(mode="evidence", why="sensor_cooldown", done=self.t)
            self.camera_event(room, entry)
            self.log(f"📷 {room}: evidence only ({shots})")
            return
        if mode == "visit":
            entry.update(mode="visit", why="sensor_visitor", done=self.t)
            self.camera_event(room, entry)
            self.log(f"👋 {room}: visitor mode, recorded ({shots})")
            self.handle(self.engine.person_result(room, "visit", None, len(frames) + (hd is not None),
                                                  hd or frames[-1]))
            return
        # llm: the fast model, then the strong one when it may be a person
        what = self.scene(room, t0)
        images = frames + ([hd] if hd else [])
        prompt = cfg.prompts.person.format(frames=frames_phrase(len(frames), bool(hd)),
                                           household=household_part(cfg.prompts.household))
        human = what in ("person", "intruder")
        pet = what == "pet"
        if human:
            desc = texts.GARDEN_PERSON if room == cfg.garden.zone else texts.INTRUDER[(room, 0)][0]
        elif pet:
            desc = self.text(room, "pet", texts.PET.get(room, texts.PET["living_room"]))
        elif room == cfg.garden.zone and self.dark:
            desc = self.rng.choice(texts.GARDEN_NIGHT)
        else:
            desc = self.text(room, "false_positive", texts.EMPTY[room])
        fast, strong = cfg.vision.fast[0], cfg.vision.strong[0]
        conf = round(self.rng.uniform(0.85, 0.95), 2) if human else 0.0
        first = Verdict(human, conf, pet, desc, fast)
        ids = [self.call("person", room, fast, prompt, images,
                         {"human_detected": human, "pet_detected": pet, "human_confidence": conf, "description": desc},
                         self.rng.uniform(1.4, 2.6))]
        verdict = first
        if self.engine.should_escalate(first):
            conf2 = round(self.rng.uniform(0.95, 1.0), 2)
            verdict = Verdict(human, conf2, pet, desc, strong)
            ids.append(self.call("person", room, strong, prompt, images,
                                 {"human_detected": human, "pet_detected": pet, "human_confidence": conf2,
                                  "description": desc}, self.rng.uniform(3, 6)))
        escalated = verdict is not first
        entry.update(mode="llm", why="sensor_llm", verdict=dataclasses.asdict(verdict),
                     first=dataclasses.asdict(first) if escalated else None, calls=ids, done=self.t)
        # checked once the lock is over (cameras.py): the event its pictures made then, completed
        made = detection_event((self.sm.active or {}).get("events", ()), cmd.sensor, cmd.at) if cmd.at is not None else None
        if made is not None:
            entry["frames"] = [*dict.fromkeys([*made["frames"], *([made["hd"]] if made["hd"] else ()), *frames])]
            made.update(entry, why="sensor_recheck", t=made["t"], status=classify_camera_event(
                "llm", entry["verdict"], cfg.person_check.confirm, has_images=True))
            self.sm.recompute(made.get("session_id"))
        else:
            self.camera_event(room, entry)
        models = (f"{first.model} → " if escalated else "") + verdict.model
        self.log(f"🔎 {room}: {len(frames)} images" + (" of the capture" if borrowed else " + HD yes") + " → "
                 + f"{'human' if verdict.human else 'nobody'} ({verdict.confidence:.2f}, {models})")
        self.handle(self.engine.person_result(room, "llm", verdict, len(images), hd or frames[-1],
                                              first if escalated else None))

    # ------------------------------------------------------------------ camera checks (cameras.py)
    def room_check(self, room: str, folder: str, mode: str, situation: str) -> tuple[Optional[RoomCheck], dict]:
        cfg = self.cfg
        if self.ping_state.get(room, ("on",))[0] == "off":  # cameras.py: no image at all -> a trace, no model call
            entry = {"t": self.now(), "mode": mode, "why": "garden_watch" if mode == "garden" else "alarm_check",
                     "incident": folder, "done": self.t + 8, "status": "trace"}
            self.camera_event(room, entry)
            return None, entry
        hd = self.rng.random() < 0.6
        image = self.cap(room, self.t - 1, hd=hd)
        prev = self.last_frame.get(room)
        self.last_frame[room] = (image, self.t)
        frames = ([prev[0]] if prev else []) + [image]
        gap = None if prev is None else round(self.t - prev[1])
        before = (prev is not None and self.engine.incident == folder and prev[1] < self.engine.incident_started)
        prompt = room_check_prompt(room, gap, before, room == cfg.garden.zone, situation, cfg.cameras[room].note,
                                   hd=tuple(p.endswith("_hd.jpg") for p in frames), template=cfg.prompts.camera_check,
                                   garden_note=cfg.prompts.garden_note, household=cfg.prompts.household)
        res = self.check_answer(room, mode)
        cid = self.call("check" if mode == "check" else "garden", room, res.model, prompt, frames,
                        {"human_detected": res.human, "human_confidence": res.confidence, "pet_detected": res.pet,
                         "burglary_signs": res.burglary, "changes": res.changes, "description": res.description},
                        self.rng.uniform(2.5, 5.5))
        entry = {"t": self.t - self.rng.uniform(4, 8), "mode": mode, "why": "garden_watch" if mode == "garden" else "alarm_check",
                 "incident": folder, "frames": frames, "source": "hd" if hd else "direct", "gap": gap,
                 "verdict": dataclasses.asdict(res), "calls": [cid], "done": self.t, "burglary": res.burglary,
                 "status": classify_camera_event(mode, res, cfg.person_check.confirm, has_images=True)}
        self.camera_event(room, entry)
        return res, entry

    def check_answer(self, room: str, mode: str) -> RoomCheck:
        what, strong = self.scene(room), self.cfg.vision.strong[0]
        if mode == "garden":
            if what == "person":
                return RoomCheck(True, round(self.rng.uniform(0.9, 0.98), 2), False, "", texts.GARDEN_CHECK_SEEN, strong)
            return RoomCheck(False, 0.0, False, texts.GARDEN_CHANGES_GONE, texts.GARDEN_CHECK_GONE, strong)
        if what.startswith("intruder"):
            phase = int(what.split(":")[1]) if ":" in what else 0
            desc, changes, burglary = texts.INTRUDER[(room, phase)]
            return RoomCheck(True, round(self.rng.uniform(0.93, 0.99), 2), burglary, changes, desc, strong)
        if what == "after" and room not in self.after_seen:  # the first check after the intruder left: the change
            self.after_seen.add(room)
            desc, changes = texts.AFTER[room]
            return RoomCheck(False, 0.0, True, changes, desc, strong)
        return RoomCheck(False, 0.0, False, "", texts.QUIET[room], strong)

    def check_round(self, cmd: CheckCameras) -> None:
        status: dict[str, str] = {}
        models = set()
        changes: dict[str, str] = {}
        for room in cmd.rooms:
            res, entry = self.room_check(room, cmd.incident, "check", ALARM_GOING_OFF)
            if any(r == room for r, _t, _s in cmd.seen):  # cameras.py: the sensor it answers
                entry.update(why="sensor_round", sensor_name="Camera Person Detection", sensor_kind="person")
            if res is None:
                status[room] = "no image"
                self.handle(self.engine.check_answered(room, None, cmd.incident))
                continue
            seen = res.human and res.confidence >= self.cfg.person_check.confirm
            status[room] = (f"human {res.confidence:.0%}" if seen else "nobody") + (" + changes" if res.burglary else "") + (
                " (SD)" if entry["source"] == "direct" else "")
            models.add(res.model)
            if seen:
                self.handle(self.engine.human_seen([room], f"{room} : {res.description}", cmd.incident,
                                                   image=entry["frames"][-1]))
            self.handle(self.engine.check_answered(room, seen, cmd.incident, entry["frames"][-1]))
            if res.burglary:
                changes[room] = res.changes or res.description
        self.log("📷 check: " + " · ".join(f"{r} {s}" for r, s in status.items()) + f" ({', '.join(sorted(models))})")
        self.last_check = {"t": self.t, "incident": cmd.incident, "rooms": status}
        self.handle(self.engine.changes_seen(changes, cmd.incident))

    def garden_check(self) -> None:
        room = self.cfg.garden.zone
        res, _entry = self.room_check(room, "garden_" + stamp(self.t, "%Y%m%d"), "garden", GARDEN_WATCH)
        if res is None:
            self.log("🌳 garden check failed (no image)")
            return
        seen = res.human and res.confidence >= self.cfg.person_check.confirm
        self.log(f"🌳 garden check ({res.model}): " + (f"someone there ({res.confidence:.0%})" if seen else "nobody"))
        self.handle(self.engine.garden_result(seen))

    # ------------------------------------------------------------------ incident summary (incident.py)
    def summarize(self, incident: str) -> None:
        cfg, e = self.cfg, self.engine
        if e.capture != incident:
            return
        same = (self.last_summary or {}).get("incident") == incident
        since = max(self.last_summary["t"] if same else self.capture["started"], self.t - 900)
        pics = []
        for room in cfg.capture.rooms:
            for i in range(4):
                t = since + (self.t - since) * (i + 1) / 4
                if self.down(room, t):
                    continue
                human = self.scene(room, t).startswith("intruder")
                pics.append(Picture(self.cap(room, t, hd=True), t, room, True, human,
                                    "camera check" + (", human" if human else "")))
        pics = sorted(pics, key=lambda p: (not p.human, p.t))[:cfg.summary.max_images]
        situation = alarm_for(self.t - self.engine.incident_started)
        prompt = summary_prompt(pics, situation, [], self.last_summary["text"] if same else "", {},
                                template=cfg.prompts.summary, household=cfg.prompts.household,
                                language=cfg.language_name)
        n, last = len(texts.SUMMARIES), len(texts.LATER)
        text, lk, humans = (texts.SUMMARIES[self.summary_i] if self.summary_i < n
                            else texts.LATER[(self.summary_i - n) % last])
        self.summary_i += 1
        model = cfg.vision.strong[0]
        key = next((i for i, p in enumerate(pics, 1) if p.human), 1)
        cid = self.call("summary", None, model, prompt, [p.path for p in pics],
                        {"summary": text, "burglary_likelihood": lk, "humans_seen": humans, "key_image": key},
                        self.rng.uniform(4, 9))
        self.last_summary = {"incident": incident, "t": self.t, "text": text, "likelihood": lk, "humans": humans,
                             "model": model, "image": pics[key - 1].path, "images": [p.path for p in pics],
                             "group_images": []}
        self.sm.record_event({"kind": "summary", **{k: v for k, v in self.last_summary.items() if k != "t"},
                              "calls": [cid], "pictures": [dataclasses.asdict(p) for p in pics]})
        self.log(f"🧠 summary ({model}, burglary {lk:.0%}): {text}", detail=False)
        self.feed.fire("summary", {"likelihood": lk, "text": text, "image": pics[key - 1].path})
        if e.group_incident and e.group_started:
            self.group_post(summary_text(lk, text, cfg.language), 1 + cfg.whatsapp.summary_collages)

    # ------------------------------------------------------------------ the house's inputs
    def pulse(self, entity: str, t: float, seconds: float) -> None:
        """A sensor on at `t` for `seconds` (its history rows)."""
        self.motion.setdefault(entity, []).extend([{"s": "on", "lu": t}, {"s": "off", "lu": t + seconds}])

    def motion_sensors(self, room: str) -> list[str]:
        """The zone's sensors that start no check: the cameras' motion detection, a motion sensor."""
        return [s.entity for s in self.cfg.zones[room].sensors if not s.check]

    def detect(self, room: str) -> None:
        """The zone's person sensor turns on (and off a few seconds later): the person check."""
        ent = self.sensor[room]
        self.pulse(ent, self.t, self.rng.uniform(8, 25))
        self.handle(self.engine.person_detected(room, kind="person", check="llm", sensor=ent))

    def motion_until(self, end: float) -> dict[str, list[dict]]:
        """The sensors' history rows up to `end`, in time order; none of a zone while its camera is unplugged."""
        zone = {s.entity: k for k, z in self.cfg.zones.items() for s in z.sensors}
        return {e: sorted((r for r in rows if r["lu"] <= end and not self.down(zone.get(e, ""), r["lu"])),
                          key=lambda r: r["lu"]) for e, rows in self.motion.items()}

    def keep(self, name: str) -> None:
        """Keep the week as it stands now, as moment `name`."""
        self.moments[name] = week_of(self, self.start, self.t)

    def down(self, room: str, t: Optional[float] = None) -> bool:
        """The camera gave no picture at `t` (now): unplugged."""
        t = self.t if t is None else t
        return any(a <= t and (b is None or t < b) for a, b in self.offline.get(room, ()))

    def ping(self, room: str, up: bool) -> None:
        """The camera's ping changes (unplugged, plugged back): listeners.py _on_ping. No picture while it's down."""
        self.ping_state[room] = ("on" if up else "off", self.t)
        if up and self.offline.get(room) and self.offline[room][-1][1] is None:
            self.offline[room][-1][1] = self.t
        elif not up:
            self.offline.setdefault(room, []).append([self.t, None])
        self.handle(self.engine.camera_ping(room, up))

    def contact(self, entity: str, opened_for: Optional[float] = None) -> None:
        """A door or window opens, then closes `opened_for` s later (None: a window 5 min later, a door a few
        seconds later; 0: left open, see close()). As listeners.py: the session's contact event (an opening), the
        engine, then the door event on its camera's timeline (doors.py)."""
        cfg, e = self.cfg, self.engine
        if opened_for is None:
            opened_for = 300 if "window" in cfg.label(entity).lower() else self.rng.uniform(3, 6)
        if self.sm.active is not None:
            self.sm.record_event({"kind": "contact", "entity": entity, "label": cfg.label(entity),
                                  "main": entity in cfg.main_doors, "bypassed": entity in e.bypassed, "alarm": e.state})
        self.handle(e.contact_changed(entity, "off", "on"))
        self.door_event(entity, "on")
        if opened_for:
            self.at(self.t + opened_for, lambda: self.close(entity))

    def close(self, entity: str) -> None:
        self.handle(self.engine.contact_changed(entity, "on", "off"))
        self.door_event(entity, "off")

    def door_event(self, entity: str, state: str) -> None:
        """doors.py _door_event: a contact's change joins its camera's latest door event when it comes within
        DOOR_MERGE s of its start (core.door_joins), else it is a new one with its burst of pictures."""
        cfg, room = self.cfg, self.contact_zone.get(entity)
        if room is None:
            return
        self.contact_state[entity] = (state, self.t)
        item = {"t": self.t, "entity": entity, "label": cfg.label(entity), "state": state}
        last = self.door_last.get(room)
        if door_joins(last["t"] if last else None, False, self.t):
            last["contacts"].append(item)
            return
        base = f"/media/vigie_alarm/events/{stamp(self.t, '%Y-%m-%d')}/{room}_{stamp(self.t)}_door"
        entry = {"t": self.t, "kind": "camera", "room": room, "mode": "contact", "why": "contact", "status": "trace",
                 "frames": [] if self.down(room) else [f"{base}_{i}{'_hd' if i % 2 == 0 else ''}.jpg" for i in range(1, 6)],
                 "hd": None,
                 "verdict": None, "first": None, "burglary": False, "alarm": self.engine.state, "contacts": [item],
                 "done": self.t + 9, "shots": "" if self.down(room) else "3 SD + 2 HD",
                 "id": hashlib.sha1(f"door{self.t}{entity}{state}".encode()).hexdigest()[:10]}
        self.doors.append(entry)
        self.door_last[room] = entry

    def visit(self, on: bool, source: str, exit_delay: bool = False) -> None:
        """journal.set_quiet for a visit: the engine's visitor mode, then its span in the arm session going on
        (visit_started / visit_ended, with its record), its journal line."""
        e = self.engine
        alarm_before, started = e.state, e.visit_started
        cmds = e.set_visitor(on, exit_delay=exit_delay)
        self.sm.set_visit(on, by=source, record=e.visit_record)
        if on:
            self.visit_source = source
            self.feed.fire("visit_started", {"source": source, "until": None,
                                             "stopped_alarm": alarm_before in ("pending", "triggered")})
        else:
            self.feed.fire("visit_ended", {"reason": source, "exit_delay": exit_delay,
                                           "minutes": round((self.t - started) / 60) if started else None})
            self.visit_source = ""
        if on:
            self.log(f"🤫 visit on: the alarm stays armed and records it ({e.visit_record or 'no capture'}), no countdown, "
                     "LLM check or alert; a person is notified at most once per room per minute", detail=False)
        else:
            self.log(f"🤫 visit off ({source})" + (" — exit delay" if exit_delay else ""), detail=False)
        self.handle(cmds)


# ---------------------------------------------------------------------- the week's script
def script_week(sim: Sim, start: float, end: float) -> None:
    """Every input of the week, scheduled on the simulator's clock (sim.at). Days from `start` to `end`:
    night mode 21:00 -> 07:00 every day (0 to 4 garden false alarms a night); away every other day 08:30 -> 19:00
    (pets and false alarms indoors); the last away day: a visit 12:00 -> 13:00, a garden watch at dusk then a break-in
    ten minutes later; another away day ends with a countdown and the code; doors and windows when home."""
    cfg, rng = sim.cfg, sim.rng
    main = next(iter(cfg.main_doors))
    windows = [e for e in cfg.other_contacts]
    day0 = datetime.fromtimestamp(start).replace(hour=0, minute=0, second=0, microsecond=0)
    days = []
    d = day0
    while d.timestamp() < end:
        days.append(d)
        d += timedelta(days=1)
    away_days = [x for x in days[1:] if (x - days[1]).days % 2 == 0 and x.timestamp() + 19 * 3600 < end + 86400]
    last_away, countdown_day = away_days[-1], away_days[-2]
    T = lambda day, h, m=0, s=0: (day + timedelta(hours=h, minutes=m, seconds=s)).timestamp()  # noqa: E731

    def when(t: float, fn: Callable[[], None]) -> None:
        if start <= t <= end:
            sim.at(t, fn)

    def scene(room: str, t0: float, t1: float, what: str) -> None:
        sim.scenes.append((room, t0, t1, what))

    def detection(room: str, t: float, what: str) -> None:
        scene(room, t - 5, t + 40, what)
        when(t, lambda: sim.detect(room))

    def spread(n: int, lo: float, hi: float, gap: float = 120) -> list[float]:
        out: list[float] = []
        while len(out) < n:
            t = rng.uniform(lo, hi)
            if all(abs(t - x) > gap for x in out):
                out.append(t)
        return sorted(out)

    home: list[tuple[float, float]] = []  # someone up and about at home: the motion sensors pulse now and then
    for i, day in enumerate(days):
        away = day in away_days
        home += [(T(day, 6, 45), T(day, 8, 29)), (T(day, 19), T(day, 22, 30))] if away else [(T(day, 7), T(day, 22, 30))]
        if i:  # the morning: night mode ends
            when(T(day, 7), lambda: sim.handle(sim.engine.wake_time()))
        if away:
            for t in spread(rng.randint(1, 2), T(day, 7, 10), T(day, 8, 15)):
                when(t, lambda w=rng.choice(windows): sim.contact(w))
            when(T(day, 8, 29, 5), lambda: sim.contact(main))
            when(T(day, 8, 29, 40), lambda: sim.handle(sim.engine.person_changed("not_home")))
            busy = []  # the day's own scenes: no random detection there
            if day == last_away:
                busy = [(T(day, 11, 55), T(day, 13, 10)), (T(day, 17, 36), T(day, 18, 40))]
            pets = spread(rng.randint(3, 12), T(day, 9), T(day, 18, 20), gap=300)
            fps = [(r, t) for r in cfg.capture.rooms for t in spread(rng.randint(2, 4), T(day, 9), T(day, 18, 20))]
            for t in pets:
                if not any(a <= t <= b for a, b in busy):
                    detection(rng.choice([LIVING, KITCHEN]), t, "pet")
            for r, t in fps:
                if not any(a <= t <= b for a, b in busy) and sim.scene(r, t) == "empty":
                    detection(r, t, "empty")
            if day == last_away:
                script_visit(sim, day, T, when, scene, detection, main)
                script_break_in(sim, day, T, when, scene, detection, main, windows)
            elif day == countdown_day:  # home before the phone is seen: the countdown, then the code
                when(T(day, 19, 0, 0), lambda: sim.contact(main))
                scene(LIVING, T(day, 19), T(day, 19, 2), "person")
                when(T(day, 19, 0, 9), lambda: sim.detect(LIVING))
                when(T(day, 19, 0, 31), lambda: sim.handle(sim.engine.disarm(by="Thomas")))
                when(T(day, 19, 0, 55), lambda: sim.handle(sim.engine.person_changed("home")))
            else:
                when(T(day, 18, 59, 30), lambda: sim.handle(sim.engine.person_changed("home")))
                when(T(day, 19, 0, 15), lambda: sim.contact(main))
            for t in spread(rng.randint(1, 3), T(day, 19, 45), T(day, 20, 45)):
                when(t, lambda w=rng.choice(windows): sim.contact(w))
        else:
            for t in spread(rng.randint(2, 5), T(day, 7, 30), T(day, 20, 40), gap=600):
                when(t, lambda w=rng.choice([main, *windows]): sim.contact(w))
        when(T(day, 21), lambda: sim.handle(sim.engine.night_time()))
        for t in spread(rng.randint(0, 4), T(day, 21, 15), T(day, 30, 45), gap=900):  # until 06:45 next day
            detection(cfg.garden.zone, t, "empty")
        for t in spread(rng.randint(1, 5), T(day, 21, 15), T(day, 30, 45), gap=600):  # wind, a cat: no detection
            sim.pulse(rng.choice(sim.motion_sensors(cfg.garden.zone)), t, rng.uniform(10, 40))
    script_motion(sim, [(max(a, start), b) for a, b in home if b > start])


def script_motion(sim: Sim, home: list[tuple[float, float]]) -> None:
    """The motion sensors: with every scene (a person, a pet, an intruder: all of its zone's; a false alarm: one),
    and indoors now and then while someone is home."""
    rng = sim.rng
    for room, t0, t1, what in sim.scenes:
        if what == "after":
            continue
        sensors = sim.motion_sensors(room)
        for ent in (sensors if what != "empty" else rng.sample(sensors, min(1, len(sensors)))):
            sim.pulse(ent, t0 + rng.uniform(1, 6), max(8.0, min(t1 - t0, 90) - rng.uniform(0, 6)))
    for a, b in home:
        for room in (LIVING, KITCHEN):
            t = a + rng.uniform(60, 900)
            while t < b:
                sim.pulse(rng.choice(sim.motion_sensors(room)), t, rng.uniform(15, 150))
                t += rng.uniform(240, 1500)


def script_visit(sim: Sim, day, T, when, scene, detection, main) -> None:
    """12:00 -> 13:00: a visitor (the visitor card) comes in by the front door, stays in the living room, goes to
    the kitchen, comes back to the living room, then leaves with the card: the exit delay, armed again. 23
    detections, a little irregularly spaced over the hour."""
    rng = sim.rng
    when(T(day, 11, 59, 40), lambda: sim.visit(True, "visitor card"))
    when(T(day, 12, 0, 5), lambda: sim.contact(main))
    n, t0, t1 = 23, T(day, 12, 1), T(day, 12, 57)
    step = (t1 - t0) / n
    times = [t0 + (i + rng.uniform(0.15, 0.85)) * step for i in range(n)]  # one per slot: spread, not regular
    first, second = rng.randint(6, 9), rng.randint(6, 9)  # living room, then kitchen, then living room again
    for i, t in enumerate(times):
        room = LIVING if i < first or i >= first + second else KITCHEN
        scene(room, t - 5, t + 30, "person")
        when(t, lambda r=room: sim.detect(r))
    when(T(day, 12, 58), lambda: sim.contact(main))
    when(T(day, 12, 58, 30), lambda: sim.visit(False, "visitor card", exit_delay=True))


def script_break_in(sim: Sim, day, T, when, scene, detection, main, windows) -> None:
    """After dark (17:46) someone walks into the garden and leaves: the garden watch, ended without the siren. At
    18:06, a quarter of an hour after it ends, a kitchen window is forced: the alarm at once, the intruder searches the kitchen, crosses
    the living room, turns back at the sirens, unplugs the living room camera on the way and runs out through the
    garden: a minute later Vigie finds the camera unreachable (an alert, a strong sign: the sirens go on). Nobody
    disarms it: at the end of alarm.trigger_time it is armed again on its own. The owner comes home at 19:00 as on
    any away day (the phone disarms, then the front door), closes the window and plugs the camera back in. The
    moment "alarm" is the week at 18:10, the alarm going off."""
    garden = sim.cfg.garden.zone
    kitchen_window = next(w for w in windows if sim.cfg.label(w) == FORCED)
    g0 = T(day, 17, 46)
    scene(garden, g0 - 10, g0 + 75, "person")
    when(g0, lambda: sim.detect(garden))
    b0 = T(day, 18, 6)
    scene(KITCHEN, b0 - 5, b0 + 35, "intruder:0")
    scene(KITCHEN, b0 + 35, b0 + 75, "intruder:1")
    scene(LIVING, b0 + 60, b0 + 85, "intruder:0")
    scene(LIVING, b0 + 85, b0 + 105, "intruder:1")
    scene(KITCHEN, b0 + 105, b0 + 125, "intruder:1")
    scene(garden, b0 + 125, b0 + 150, "intruder:0")
    for room in (LIVING, KITCHEN, garden):
        scene(room, b0 + 150, b0 + 1800, "after" if room != garden else "empty")
    when(b0, lambda: sim.contact(kitchen_window, 0))  # forced open, left open
    for dt, room in ((12, KITCHEN), (48, KITCHEN), (70, LIVING), (112, KITCHEN), (135, garden)):
        when(b0 + dt, lambda r=room: sim.detect(r))
    when(b0 + 92, lambda: sim.ping(LIVING, False))  # unplugged: its sensor and its pictures stop
    when(b0 + 240, lambda: sim.keep("alarm"))
    back = T(day, 19)
    when(back - 30, lambda: sim.handle(sim.engine.person_changed("home")))
    when(back + 15, lambda: sim.contact(main))
    when(back + 200, lambda: sim.close(kitchen_window))
    when(back + 260, lambda: sim.ping(LIVING, True))


# ---------------------------------------------------------------------- run
def simulate(cfg: Any, start: float, end: float, seed: int) -> Week:
    """The week from `start` to `end`, with the moments the script kept (sim.keep) as they stood then."""
    sim = Sim(cfg, start, random.Random(seed))
    script_week(sim, start, end)
    sim.run_until(end)
    week = week_of(sim, start, end)
    week.moments = sim.moments
    return week


def week_of(sim: Sim, start: float, end: float) -> Week:
    """What the simulator has made so far, as it stands at `end` (a copy: the simulator may go on)."""
    e = sim.engine
    loose = list(sim.doors)
    system = list(sim.sm.system_events)
    calls = sorted(sim.calls, key=lambda c: c["t"])
    today = datetime.fromtimestamp(end).strftime("%Y-%m-%d")
    day_calls = [c for c in calls if datetime.fromtimestamp(c["t"]).strftime("%Y-%m-%d") == today]
    models: dict = {}
    for c in day_calls:
        m = models.setdefault(c["model"], {"calls": 0, "errors": 0, "in": 0, "out": 0})
        m["calls"] += 1
        m["in"] += c["usage"]["in"]
        m["out"] += c["usage"]["out"] + c["usage"]["thoughts"]
    last_change = max((ev["t"] for s in sim.sm.sessions for ev in s["events"] if ev.get("kind") == "alarm"), default=end)
    return copy.deepcopy(Week(
        story=Story([dict(s) for s in sim.sm.sessions], loose, system, calls, dict(sim.prompts), list(sim.feed.recent)),
        motion=sim.motion_until(end),
        contacts=dict(sim.contact_state),
        engine=e.snapshot(),
        alarm={"state": e.state, "since": last_change, "delay": e.delay, "bypassed_sensors": e.bypassed or None,
               "changed_by": e.changed_by},
        last_summary=sim.last_summary,
        llm_stats={"day": today, "models": models, "last_error": None},
        start=start, end=end,
        pings=dict(sim.ping_state),
        offline=sim.offline,
        capture=sim.capture,
        last_check=sim.last_check,
        sirens=sim.sirens,
    ))
