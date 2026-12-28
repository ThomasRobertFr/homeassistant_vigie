"""Vigie engine: the alarm's deterrence logic, with no Home Assistant imports.

The HA layer (`vigie.py` and its mixins) feeds it events (alarm state changes, contact
changes, person detections, pings, lights, timers firing) and executes the commands it
returns. Everything here is deterministic and unit-tested (`tests/vigie/test_engine.py`).

It is also the alarm itself: `arm`, `disarm` and `trigger` requests, the exit and entry delays, the
trigger time, the contacts and confirmed presences as alarm sensors, auto-bypass, and `restore_alarm` after
a restart. A state change sets the fields that go with it (arm_mode, bypassed, open_sensors, the delay), then
goes through `_go` (announced) and `enter` (what follows from it, read from those fields); the rehearsal calls
`enter` alone. The HA layer routes the engine's own TriggerAlarm / Disarm / ArmAway / ArmNight back to it (`request`).

What it covers: the entry countdown (courtesy messages, chime, notification with
buttons), immediate alarm for the other contacts when away, bypassed sensors, the
alarm going off (sirens sustained by human signs, blinds, messages, camera checks,
snapshots from the countdown on) and its resumption after a restart, the person check, the garden escalation,
tampering signs, lights, automatic arming and camera privacy. Behaviour: docs/how-it-works.md.
"""

from __future__ import annotations

import math

import time as _time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional, cast

from .commands import (
    AlarmChanged,
    AllLightsOff,
    ArmAway,
    ArmNight,
    CameraLeds,
    CancelTimer,
    CheckCameras,
    CheckGarden,
    Chime,
    ClearNotification,
    CloseBlinds,
    Command,
    Disarm,
    GardenSiren,
    GroupPost,
    LightOff,
    LightOn,
    Notify,
    PersonCheck,
    Presence,
    Privacy,
    RecordEvent,
    SirensOff,
    SirensOn,
    StartCapture,
    StartTimer,
    StopCapture,
    Summarize,
    TriggerAlarm,
    UploadRecent,
)
from .config import Config, light_watched
from .events import DETECTION_THEN, zone_of
from .lang import CATALOGUE
from .offline import OfflineRules, sensor_rule
from .whatsapp import disarmed_text, group_start_text, state_text
from .const import (
    ACTION_ARM_AWAY,
    ACTION_DISARM,
    ACTION_FALSE_ALARM,
    ACTION_ITS_ME,
    ACTION_SILENCE,
    ACTION_TELL_GROUPS,
    ACTION_TRIGGER,
    ARM_MODES,
    ARMED_AWAY,
    ARMED_HOME,
    ARMED_NIGHT,
    ARMED_STATES,
    ARMING,
    AWAY_MODES,
    COUNTDOWN_TAG,
    DISARMED,
    FULL_AWAY,
    GARDEN_SPEAKER,
    FULL_NIGHT,
    LOST_PREFIX,
    SIREN_LOST_PREFIX,
    NIGHT_MODES,
    PENDING,
    PRESENCE_PREFIX,
    T_ENTRY,
    T_EXIT,
    T_TRIGGER_END,
    T_GARDEN,
    T_GARDEN_WARN,
    T_INTERNET,
    T_OFFLINE,
    T_WARNING_PREFIX,
    T_ARMING_PREFIX,
    T_LEAVE,
    T_CONTACTS_LOST,
    T_MESSAGE,
    T_NIGHT_STOP,
    T_GROUP_START,
    T_HELD_PREFIX,
    T_SUMMARY,
    T_TICK,
    T_CHECK,
    T_RECHECK_PREFIX,
    TRIGGERED,
    VISIT_PREFIX,
)
from .privacy import watch_situation
from .prompts import Verdict


VISIT_NOTIFY_EVERY = 60  # s: visitor mode notifies a person at most this often per room
SIREN_TICK = 30  # s: while the alarm goes off, the sirens' sustain and refresh are looked at this often
HUMAN_NOTIFY_EVERY = 25  # s: a person seen by the camera checks is notified at most this often per room
CHANGES_NOTIFY_EVERY = 120  # s: burglary signs (changes between images) are notified at most this often
LIGHTS_MESSAGE_EVERY = 60  # s: "lights off" is said at most this often while lights are switched on
RESUME_WINDOW = 3600  # s: an incident saved before a restart is resumed if it started less than this ago
RESUME_MIN_COUNTDOWN = 30.0  # s: a countdown resumed after a restart gets at least this much
RESUME_MIN_LEAVE = 30.0  # s: and the leave delay (arming.leave_after): the trackers have time to speak
CHANGES_TEXT_MAX = 400  # characters of the burglary signs in one notification
TAMPER_TAGS = {"camera": "vigie_cam_", "siren": "vigie_siren_"}  # notification tag + camera zone / siren key; grouped: + "lost"
QUIET_UPDATE = {"level": "low", "alert_once": True}  # a notification updated without a sound (alert_once: Android)
STILL_GONE = 300  # s: a loss told without a sound (it came and went before) is told aloud when it lasts this long
ALERT_LOCK = 10  # s: during the countdown or the alarm, a zone's camera is checked at most this often for its detections
CHECK_LASTS = 100  # s: a camera's check has answered, or never will (the HA layer gives it up after CHECK_TOTAL)
OTHER_CAMERAS_DELAY = 30  # s: someone seen on one camera: the others are looked at within this (they miss people too)
ROUND_JOIN = 2  # s: a camera whose check is due this soon joins the round starting now
CHANGES_ROOM_EVERY = 600  # s: the same camera's burglary signs, compared with before the alarm, are told again after this
GARDEN_SEEN_MARGIN = 15  # s: a garden person counts as still there up to check_every + this after a sighting


def siren_reachable(state: Optional[str]) -> Optional[bool]:
    """A siren entity's state -> reachable (True), unreachable (False), or nothing to say (None: no entity).

    Only `unavailable` is unreachable. `unknown` is reachable: the entity is available, its state not sent yet.
    At an HA restart a Zigbee2MQTT siren reads `unavailable`, then `unknown` a second later (its availability
    is back), and its on/off ~40 s later: counting `unknown` keeps that gap under `tamper.lost_after`."""
    if state is None:
        return None
    return state != "unavailable"


@dataclass(frozen=True)
class Detection:
    """A zone sensor's detection that its camera's next check is for, while the alarm goes off."""
    t: float
    kind: str  # person or motion
    sensor: str


@dataclass
class Loss:
    """A camera or siren in the losses' notification: its last loss, and how many it had."""
    since: float
    until: Optional[float] = None  # None: still gone
    times: int = 1


class Engine:
    def __init__(self, cfg: Config, clock: Optional[Callable[[], float]] = None):
        self.cfg = cfg
        self.clock = clock or _time.time
        self.state: Optional[str] = None
        self.arm_mode: Optional[str] = None
        self.bypassed: list[str] = []
        # alarm going off
        self.incident: Optional[str] = None  # set while triggered
        self.incident_night = False
        # The alarm set off by `vigie_alarm.trigger` with people home (disarmed, the exit delay, the night, a visit): every
        # siren, the capture and the alert groups, but no speech, no blinds, no light touched. arm_mode None: the
        # house was disarmed (or arming), and is again once the trigger time is over.
        self.home_alarm = False
        self.incident_started = 0.0
        self.capture: Optional[str] = None  # folder of the snapshots, from the countdown on (= the incident id)
        self.saved_incident: Optional[dict] = None  # from the Store at startup; used by the first resume
        self.last_sign = 0.0
        self.strong_until = 0.0
        self.sirens_on = False
        self.sirens_reason: Optional[str] = None  # why the sirens last started or stopped (the `sirens` event)
        self.sirens_sent_at = 0.0
        self.last_changes_notify = 0.0
        self.check_steps: dict[str, int] = {}  # camera -> its checks since the last person seen (triggered.check_backoff)
        self.check_dues: dict[str, float] = {}  # camera -> when its next check starts
        self.check_from: dict[str, float] = {}  # camera -> when its last check started
        self.check_runs: set[str] = set()  # cameras whose check hasn't answered yet (check_answered)
        self.check_for: dict[str, Detection] = {}  # camera -> the detection its check in progress is for
        self.check_next: dict[str, Detection] = {}  # camera -> the one its next check is for
        self.changes_told: dict[str, float] = {}  # camera -> its burglary signs were last notified
        # garden
        self.garden_first: Optional[float] = None  # watch active while set
        self.garden_last = 0.0
        self.garden_level = 0
        self.garden_spots = False  # garden.spots turned on by the garden watch (turned off when it ends)
        # tampering
        self.cam_up: dict[str, bool] = {}  # last known ping state per room
        self.watched = {r for r, c in cfg.cameras.items() if c.ping or (c.host and c.ping is not False)}  # pinged; ping.py adds those it finds
        self.monitored: set[str] = set()  # cameras seen alive since arming
        self.lost: set[str] = set()
        self.siren_up: dict[str, bool] = {}  # Zigbee siren key -> available in HA (Zigbee2MQTT availability)
        self.sirens_monitored: set[str] = set()  # sirens seen alive since arming
        self.sirens_lost: set[str] = set()
        self.link_down: dict[tuple[str, str], float] = {}  # (camera / siren, key) -> since when it doesn't answer
        self.losses: dict[str, dict[str, Loss]] = {"camera": {}, "siren": {}}  # the losses told in one notification (group_for)
        self.restarting: set[str] = set()  # cameras gone during tamper.camera_restarts: told if still gone after it
        self.case_open: dict[str, bool] = {}  # contact -> its tamper switch's last word
        self.main_ping: Optional[bool] = None  # tamper.internet_ping's last word; None: none yet
        self.other_ping: Optional[bool] = None  # offline.ping's
        self.internet_down_since: Optional[float] = None  # since when no link reaches the internet (`offline`)
        self.internet_reported = False  # "internet lost" was notified (its return goes to the journal)
        self.last_lights_message = 0.0
        # person check
        self.pc_locks: dict[str, float] = {}
        self.came_home = False  # a resident came home while the alarm goes off: disarmed once it is over
        self.pc_missed: dict[str, tuple[float, str, str]] = {}  # zone -> (time, kind, sensor) of its last detection during the lock
        self.pc_person: set[str] = set()  # zones whose check in progress comes from a person sensor
        self.person_state: Optional[str] = None
        self.pc_trusted_notified: dict[str, float] = {}
        self.alert_rooms: set[str] = set()  # rooms whose person was already notified in this incident
        self.human_notified: dict[str, float] = {}  # room -> last "Personne vue" (camera check) of this incident
        self.zones_spoken: set[str] = set()  # zones whose person_seen message was said, this incident
        self.disarm_how = ""  # what asked for the last disarm (engine.how_<how>; "": a code or a user)
        self.last_incident: Optional[dict] = None  # the incident that just ended by itself: id, zones, minutes
        self.pc_asked: dict[str, tuple[float, str]] = {}  # zone -> (time, sensor) of the detection last sent to the model
        # without internet (core/offline.py). Not kept over a restart.
        self.offline_rules = OfflineRules(cfg)
        self.offline_used = False  # the detections started a countdown already, in this outage
        self.offline_alarm = False  # they started the countdown or the alarm going on: one alone is no sign then
        self.pc_locked = False  # the last detection was inside person_check.lock (the `detection` event)
        self.pc_round = False  # it brought its camera's next check round forward
        # the WhatsApp alert groups: this incident is posted there (away, whatsapp configured)
        self.id_prefix = "incident_"  # "drill_" during an alarm rehearsal (its folders and journal stand apart)
        self.group_incident: Optional[str] = None  # incident id
        self.group_started = False  # its start message was posted (start_after s after the trigger)
        self.leds = False  # camera LEDs on
        # A visit (visitor mode, set by the HA layer, only while armed): someone expected is in the house. The
        # alarm stays armed but nothing sets it off: doors and indoor person detections are recorded and count
        # as activity (the HA layer ends the visit `visit.idle` s after the last one). No Gemini, no garden
        # watch; the capture runs for the whole visit into its record (visit_record, its Drive folder); a person
        # is notified at most once per room per VISIT_NOTIFY_EVERY. Shown as armed_custom_bypass "Visite".
        self.visitor = False
        self.visit_notified: dict[str, float] = {}  # room -> last "👋 Visite" notification
        self.visit_record: Optional[str] = None  # the visit's capture folder: visit_<date>_<time>, or the incident_
        #   folder of the countdown (or alarm) it took over
        self.visit_started: Optional[float] = None
        self.visit_last = 0.0  # last activity: a door or window, an indoor person detection
        # the alarm itself
        self.contacts_on: set[str] = set()  # contacts open now (auto-bypass at the end of the exit delay)
        self.contact_known: dict[str, str] = {}  # contact -> its last "on" / "off", kept while it is unavailable
        self.contacts_gone: dict[str, float] = {}  # contact -> since when it has been unavailable
        self.contacts_lost: set[str] = set()  # those the user was told about since the arming
        self.leave_at: Optional[float] = None  # the house was left: armed away then (T_LEAVE), also after a restart
        self.changed_by: Optional[str] = None  # who armed or disarmed last (a code's name, an HA user)
        self.events: list[tuple[str, dict]] = []  # public events (core/events.py), drained by the HA layer
        self.trigger_reason = ""  # why the alarm went off last (cleared at the disarm and back to armed)
        self.trigger_zone: Optional[str] = None  # the zone that set it off, if known
        self.deadline: Optional[float] = None  # end of the running delay (exit, entry, trigger time)
        self.delay: Optional[float] = None  # its length
        self.open_sensors: dict[str, str] = {}  # what started the countdown

    # ---- helpers
    def _away(self) -> bool:
        return self.arm_mode in AWAY_MODES

    def _night(self) -> bool:
        return self.arm_mode in NIGHT_MODES

    def _awake(self) -> bool:
        """Home mode: the night's rules for people who are up. Every siren rings, what is said is said in the entry
        zone, the garden isn't watched (it may be them), and night.at / wake_at leave it alone."""
        return self.arm_mode == ARMED_HOME

    def _home_zone(self) -> str:
        """Where the people at home are told: the entry zone, the night zone at night."""
        return self.cfg.entry.zone if self._awake() else self.cfg.night.zone

    def siren_group(self) -> str:
        """The full alarm's sirens: every zone's, or at night those with `night: full`."""
        return FULL_NIGHT if self.incident_night and not self._awake() else FULL_AWAY

    def _counting(self) -> bool:
        """The entry countdown runs."""
        return self.state == PENDING

    def _entry_courtesy(self, delay: float) -> list[Command]:
        cfg = self.cfg
        out: list[Command] = [*cfg.say("welcome", [cfg.entry.zone], seconds_left=int(delay)), *[Chime(k) for k in cfg.entry_sirens()]]
        warning = cfg.spoken("entry_warning")
        for i, w in enumerate(warning.before if warning.enabled else (), 1):  # those that still fit in this countdown
            if delay - w.before > 0:
                out.append(StartTimer(f"{T_WARNING_PREFIX}{i}", delay - w.before))
        return out

    def _cancel_all(self) -> list[Command]:
        return [CancelTimer(f"{T_WARNING_PREFIX}{i}") for i in range(1, len(self.cfg.spoken("entry_warning").before) + 1)]

    def _cancel_incident(self) -> list[Command]:
        return [CancelTimer(T_TICK), CancelTimer(T_CHECK), CancelTimer(T_MESSAGE), CancelTimer(T_NIGHT_STOP), CancelTimer(T_SUMMARY),
                CancelTimer(T_GROUP_START)]

    def _check_rooms(self) -> tuple:
        rooms = [k for k, c in self.cfg.cameras.items() if c.check and not (self.incident_night and c.night == "off")]
        return tuple(rooms)

    def _sirens_on(self, now: float, reason: Optional[str] = None) -> list[Command]:
        """The sirens on, or sent again (no `reason`: a refresh keeps the last one)."""
        self.sirens_on = True
        if reason:
            self.sirens_reason = reason
        self.sirens_sent_at = now
        return [SirensOn(self.siren_group())]

    def _sustained(self, now: float) -> bool:
        return now - self.last_sign < self.cfg.triggered.sustain or now < self.strong_until

    def _new_id(self, now: float) -> str:
        return self.id_prefix + _time.strftime("%Y%m%d_%H%M%S", _time.localtime(now))

    def _summaries(self) -> bool:
        return bool(self.cfg.summary.every and self.cfg.llm)

    # ---- the WhatsApp alert groups (away, or asked for by vigie_alarm.trigger: else at night the occupants are home)
    def _group_started(self) -> list[Command]:
        if not self.group_incident or self.group_started or self.state != TRIGGERED:
            return []
        self.group_started = True
        return [GroupPost(group_start_text(self.cfg, self.home_alarm, self.trigger_reason), kind="start",
                          incident=self.group_incident)]

    def _group_disarmed(self) -> list[Command]:
        """Disarmed by someone after the alert groups were told: they hear it is over. Back to armed at the
        end of the trigger time: nothing (nobody turned it off)."""
        out: list[Command] = ([GroupPost(disarmed_text(self.cfg), kind="disarmed", incident=self.group_incident)]
               if self.group_incident and self.group_started else [])
        self.group_incident, self.group_started = None, False
        return out

    def _group_timer(self, saved: Optional[dict] = None) -> list[Command]:
        """The alarm went off: the alert groups are told `whatsapp.start_after` s later (T_GROUP_START), if it
        is still going off, so a legitimate person who set it off can disarm it before they hear of it. After a
        restart (`saved`): the groups already told stay told; otherwise the message comes when it was due."""
        wa = self.cfg.whatsapp
        self.group_incident = self.incident if wa.enabled and not self.incident_night else None
        self.group_started = bool(self.group_incident and isinstance(saved, dict) and saved.get("group_started")
                                  and str(saved.get("id")) == self.incident)
        if not self.group_incident or self.group_started:
            return []
        return [StartTimer(T_GROUP_START, max(1.0, wa.start_after - (self.clock() - self.incident_started)))]

    def _alert_on(self, folder: str) -> list[Command]:
        """From the countdown on (the cameras first: before any siren): the capture to the incident's
        Drive folder (one folder for the countdown and the alarm that follows it), the last
        drive.backfill of images to that folder, and the cameras' LEDs. The summaries start at the
        trigger (`_summary_timer`). Safe to call again."""
        out: list[Command] = []
        if self.capture is None and self.cfg.capture.rooms:
            self.capture = folder  # alert_rooms is kept: the room whose confirmed person started it is notified
            out.append(StartCapture(folder))
            if self.cfg.drive.folder and self.cfg.drive.backfill:
                out.append(UploadRecent(folder, self.cfg.drive.backfill))
        # a camera gone in its restart window: now it counts (its timer finds the countdown or the alarm)
        waiting, self.restarting = sorted(self.restarting), set()
        return out + self._leds_on() + [StartTimer(LOST_PREFIX + r, 1) for r in waiting]

    def _alert_off(self) -> list[Command]:
        """The countdown or the alarm is over (disarmed, or back to armed)."""
        out: list[Command] = []
        self.alert_rooms = set()
        self.pc_trusted_notified = {}
        self.human_notified = {}
        self.zones_spoken = set()
        if self.capture is not None and self.capture != self.visit_record:  # a visit's capture runs on
            self.capture = None
            out.append(StopCapture())
        return out + self._leds_off()

    def _summary_timer(self) -> list[Command]:
        """The Gemini summaries run while the alarm goes off (not during the countdown): the first one
        `summary.first_after` s after the trigger (the first camera checks have answered by then), then
        every `summary.every` s."""
        s = self.cfg.summary
        return [StartTimer(T_SUMMARY, min(s.first_after, s.every))] if self._summaries() and self.capture else []

    def _new_alert_rooms(self, rooms: list[str]) -> list[str]:
        """Rooms whose person isn't notified yet in this incident (and marks them notified). With
        summaries off, every room again after `trusted_notify_every` (the old behaviour)."""
        now = self.clock()
        if not self._summaries():
            every = self.cfg.person_check.trusted_notify_every
            new = [r for r in rooms if now - self.pc_trusted_notified.get(r, 0) >= every]
            for r in new:
                self.pc_trusted_notified[r] = now
            return new
        new = [r for r in rooms if r not in self.alert_rooms]
        self.alert_rooms.update(new)
        return new

    def _leds_on(self) -> list[Command]:
        if self.leds or not self.cfg.leds_for():
            return []  # already on (pending, then triggered), or no camera has a LED
        self.leds = True
        return [CameraLeds(True)]

    def _leds_off(self) -> list[Command]:
        if not self.leds:
            return []
        self.leds = False
        return [CameraLeds(False)]

    def _begin_incident(self, resumed: bool = False, saved: Optional[dict] = None) -> list[Command]:
        """The alarm goes off, or (`resumed`) is still going off when Vigie starts. `saved`: the incident in
        progress before the restart (same id, so the Drive folder continues); nothing usable (or older than
        1 h): a new one, as if just triggered. The sirens sound at night for what is left of night.sirens_for,
        away while sustained (always, at the trigger)."""
        cfg, now = self.cfg, self.clock()
        if resumed:
            self.capture = None  # a capture of before the restart is gone with it
        if not (resumed and self._load_incident(saved, now)):
            self.incident = self.capture or self._new_id(now)  # the countdown's folder, if there was one
            self.incident_night = self._night() and not self.home_alarm
            self.incident_started = self.last_sign = now
            self.strong_until = 0.0
        self.last_changes_notify = 0.0
        self.changes_told = {}
        self.came_home = False
        self.sirens_on = False
        night_left = cfg.night.sirens_for - (now - self.incident_started)
        out: list[Command] = self._alert_on(cast(str, self.incident))  # the cameras first (set just above)
        if resumed:
            out.append(Notify(cfg.t("engine.resume_title"), cfg.t("engine.resume_body"),
                              {"tag": "vigie_resume", "level": "alarm"}, "resume"))
        if night_left > 0 if self.incident_night else self._sustained(now):
            out += self._sirens_on(now, "resumed" if resumed else "triggered")
        out += [*self._summary_timer(), *self._group_timer(saved)]
        if self.home_alarm:  # people are home, maybe on their way out: nothing said, no blind or light touched
            return out + self._rounds_start()
        if cfg.blinds:
            out.append(CloseBlinds())
        if self.incident_night:
            if not resumed:
                out += cfg.say("night_intrusion", [self._home_zone()])
            if night_left > 0:
                out.append(StartTimer(T_NIGHT_STOP, night_left))
        else:
            out += [*self._intrusion_messages(), StartTimer(T_MESSAGE, cfg.triggered.message_every),
                    AllLightsOff()]  # no light to work by (at night the occupants are home: untouched)
        return out + self._rounds_start()

    def _load_incident(self, saved: Optional[dict], now: float) -> bool:
        """The incident saved before a restart, if usable: less than RESUME_WINDOW s old, readable."""
        if saved is None:
            return False
        try:
            if now - float(saved["started"]) > RESUME_WINDOW:
                return False
            self.incident = str(saved["id"])
            self.incident_night = bool(saved.get("night"))
            self.incident_started = float(saved.get("started") or now)
            self.last_sign = float(saved.get("last_sign") or now)
            self.strong_until = float(saved.get("strong_until") or 0)
        except (TypeError, KeyError, ValueError):
            return False
        return True

    def _intrusion_messages(self) -> list[Command]:
        return self.cfg.say("intrusion", list(self.cfg.speakers))

    def _end_incident(self) -> list[Command]:
        self.incident = None
        self.sirens_on, self.sirens_reason = False, "alarm_over"
        self.group_incident, self.group_started = None, False  # nothing told: nobody turned it off
        return [SirensOff(), *self._cancel_incident(), *self._alert_off()]

    def sign(self, what: str, strong: bool = False, kind: str = "person", zone: Optional[str] = None,
             entity: Optional[str] = None) -> list[Command]:
        """A human sign while the alarm is going off (away): keeps (or puts back) the sirens on. `what`: its words
        in the notification; `kind`, `zone`, `entity`: the public `sign` event's fields."""
        if self.state != TRIGGERED or self.incident is None or self.incident_night:
            return []
        self._emit("sign", {"what": kind, "zone": zone, "entity": entity, "strong": strong})
        now = self.clock()
        self.last_sign = now
        if strong:
            self.strong_until = max(self.strong_until, now + self.cfg.triggered.strong_sustain)
        if not self.sirens_on:
            return [Notify(self.cfg.t("engine.sustain_title"), self.cfg.t("engine.sustain_body", what=what),
                           {"tag": "vigie_sustain"}, "sirens_restarted", {"what": what}),
                    *self._sirens_on(now, "sign")]
        return []

    # ---- camera check rounds while the alarm goes off
    def _rounds_start(self) -> list[Command]:
        """The alarm goes off (or resumes): the sirens' 30 s tick (their sustain and refresh) and, with cameras
        and a vision model, a check round now, the next ones following triggered.check_backoff (the alarm going
        off counts as a person seen: 10 s, 15 s, 30 s…)."""
        tick = StartTimer(T_TICK, SIREN_TICK)
        if not (self.cfg.cameras and self.cfg.llm):
            return [tick]
        self.check_steps, self.check_dues, self.check_from = {}, {}, {}
        self.check_runs, self.check_for, self.check_next = set(), {}, {}
        return [*self._check_round(), tick]

    def _check_round(self) -> list[Command]:
        """The cameras whose check is due, checked now (none in visitor mode: an expected visit; the rounds go on in
        case it ends). Each one's next check comes check_backoff[its checks since the last person seen] later."""
        now, backoff = self.clock(), self.cfg.triggered.check_backoff
        rooms = tuple(r for r in self._check_rooms() if self.check_dues.get(r, 0.0) <= now + ROUND_JOIN)
        for r in rooms:
            step = self.check_steps.get(r, 0)
            self.check_steps[r] = step + 1
            self.check_dues[r] = now + backoff[min(step, len(backoff) - 1)]
        delay = self._next_check(now)
        if self.visitor or not rooms:
            return [StartTimer(T_CHECK, delay)]
        for r in rooms:
            if not self._being_checked(r):  # else the HA layer lets it finish, and skips it this time
                self.check_from[r] = now
                self.check_runs.add(r)
                self.check_for.pop(r, None)
                if r in self.check_next:
                    self.check_for[r] = self.check_next.pop(r)
        return [CheckCameras(rooms, self.incident or "", next_in=delay,
                             seen=tuple((r, self.check_for[r].t, self.check_for[r].sensor) for r in rooms if r in self.check_for)),
                StartTimer(T_CHECK, delay)]

    def _being_checked(self, room: str) -> bool:
        return room in self.check_runs and self.clock() - self.check_from.get(room, -math.inf) < CHECK_LASTS

    def _check_sooner(self, room: str, kind: str, sensor: str, at: Optional[float] = None) -> list[Command]:
        """A detection in this zone while the alarm goes off: its camera's next check comes now, or ALERT_LOCK s after
        the last one started; with one in progress, once it has answered (`check_answered`)."""
        now, waiting = self.clock(), self.check_next.get(room)
        if waiting is not None and waiting.kind == "person":  # a motion since doesn't make it less of a person
            kind, sensor = "person", sensor if kind == "person" else waiting.sensor
        self.check_next[room] = Detection(now if at is None else at, kind, sensor)
        self.pc_round = self.pc_locked = True
        if self._being_checked(room):
            return []
        due = self.check_from.get(room, -math.inf) + ALERT_LOCK
        self.pc_locked = due > now
        return self._check_at(room, max(now, due))

    def _check_at(self, room: str, due: float) -> list[Command]:
        """This camera's next check at `due`, unless one comes sooner."""
        now, before = self.clock(), min(self.check_dues.values(), default=math.inf)
        if self.check_dues.get(room, math.inf) <= due and due > now:
            return []
        self.check_dues[room] = due
        if due <= now:
            return self._check_round()
        return [StartTimer(T_CHECK, max(1.0, due - now))] if due < before else []

    def check_answered(self, room: str, seen: Optional[bool], incident: str, image: str = "") -> list[Command]:
        """A camera's check is over (after human_seen, if someone is there). `seen`: None when nothing could be told: no
        image, or no model answered. The detection it was for is then believed when a person sensor made it, as the
        person check does; one made meanwhile gets its own check."""
        self.check_runs.discard(room)
        if self.state != TRIGGERED or self.incident is None:
            return []
        made, out = self.check_for.pop(room, None), []
        if made is not None and incident != self.incident:  # another check ran (a test's), and this one's was skipped
            self.check_next.setdefault(room, made)
        elif made is not None and seen is False:
            self.offline_rules.forget(room, made.t)
        elif made is not None and seen is None and made.kind == "person" and (
                not self.offline() or self._offline_believed("person", made.sensor, room)):
            out = self.person_result(room, "trusted", None, 1 if image else 0, image)
        if room in self.check_next:
            out += self._check_at(room, max(self.clock(), self.check_from.get(room, -math.inf) + ALERT_LOCK))
        return out

    def _next_check(self, now: float) -> float:
        dues = [self.check_dues[r] for r in self._check_rooms() if r in self.check_dues]
        return max(1.0, min(dues) - now) if dues else self.cfg.triggered.check_backoff[-1]

    def _look_again(self, rooms: Iterable[str]) -> list[Command]:
        """Something is going on in these zones while the alarm goes off (a person seen, a burglary sign): their
        cameras start their backoff again (check_backoff[0] s from now at the latest). The person moves, and a
        camera can miss them: the others are looked at within OTHER_CAMERAS_DELAY s, then back off from there."""
        if self.state != TRIGGERED or self.incident is None or not (self.cfg.cameras and self.cfg.llm):
            return []
        now, backoff, hot = self.clock(), self.cfg.triggered.check_backoff, set(rooms)
        others = next((i for i, d in enumerate(backoff) if d >= OTHER_CAMERAS_DELAY), len(backoff) - 1)
        before = min(self.check_dues.values(), default=math.inf)
        for r in self._check_rooms():
            step, delay = (0, backoff[0]) if r in hot else (others, max(backoff[0], OTHER_CAMERAS_DELAY))
            self.check_steps[r] = min(self.check_steps.get(r, 0), step)
            if self.check_dues.get(r, math.inf) > now + delay:
                self.check_dues[r] = now + delay
                self.check_steps[r] = step + 1  # this check is the backoff's first
        due = min(self.check_dues.values(), default=math.inf)
        return [StartTimer(T_CHECK, max(1.0, due - now))] if due < before else []

    def human_seen(self, rooms: list[str], description: str = "", incident: Optional[str] = None,
                   image: str = "") -> list[Command]:
        """Result of a camera check (HA layer, after Gemini). `incident`: the check's incident;
        a result arriving for another one (finished, or a test check) is ignored.

        Each room where a person is seen is notified with the check's picture, at most once per
        HUMAN_NOTIFY_EVERY s per room. Each notification has its own tag, so they pile up on the phone
        instead of replacing each other. The check rounds start their backoff again (`_look_again`)."""
        if not rooms or self.incident is None or (incident is not None and incident != self.incident):
            return []
        if self.visitor:
            return []  # a check started before visitor mode: its result isn't news
        self._emit("round_person", {"zones": list(rooms), "description": description or None, "image": image or None})
        out: list[Command] = [Presence(r, f"LLM check: {description}") for r in rooms
                              if r in self.check_for and r != self.cfg.garden.zone]  # as the person check: its sensor's history
        now = self.clock()
        for room in rooms:
            if now - self.human_notified.get(room, -math.inf) < HUMAN_NOTIFY_EVERY:
                continue
            self.human_notified[room] = now
            self.alert_rooms.add(room)  # the camera's own detection won't send its first alert again
            data = {"tag": f"vigie_human_{room}_{int(now)}", "level": "alarm"}
            if image:
                data["image"] = image
            out.append(Notify(self.cfg.t("engine.human_title", room=room),
                              description or self.cfg.t("engine.human_default"), data, "person_seen",
                              {"zone": room, "description": description}))
        out += self._person_seen_message(rooms)
        return out + self.sign(self.cfg.t("engine.sign_person_seen", rooms=", ".join(rooms)),
                                     zone=rooms[0]) + self._look_again(rooms)

    def changes_seen(self, rooms: dict[str, str], incident: Optional[str] = None) -> list[Command]:
        """Signs of a burglary between two images of a camera check (room -> what changed).
        Reported only: the house itself changes during an alarm (blinds, lights, night vision),
        so it never keeps the sirens on."""
        if not rooms or self.incident is None or (incident is not None and incident != self.incident):
            return []
        if self.visitor:
            return []
        self._emit("round_changes", {"zones": dict(rooms)})
        now = self.clock()
        # Compared with before the alarm, a sign stays: news once per camera, then at most every CHANGES_ROOM_EVERY s.
        rooms = {r: txt for r, txt in rooms.items() if now - self.changes_told.get(r, -math.inf) >= CHANGES_ROOM_EVERY}
        if not rooms or now - self.last_changes_notify < CHANGES_NOTIFY_EVERY:
            return []
        self.last_changes_notify = now
        self.changes_told.update(dict.fromkeys(rooms, now))
        t = self.cfg.t
        return [*self._look_again(rooms), Notify(t("engine.changes_title", rooms=", ".join(rooms)),
                       t("engine.changes_sep").join(t("engine.changes_item", room=r, text=txt)
                                                    for r, txt in rooms.items())[:CHANGES_TEXT_MAX],
                       {"tag": "vigie_changes", "level": "alarm"}, "changes_seen",
                       {"zones": ", ".join(rooms), "changes": "; ".join(rooms.values())})]

    # ---- visits (visitor mode)
    def set_visitor(self, on: bool, exit_delay: bool = False) -> list[Command]:
        """A visit starts or ends (the HA layer decides when; it only starts one while armed).

        Start: armed (or arming), the capture starts into a new record (visit_<date>_<time>) with the last
        drive.backfill before it; during the countdown or the alarm (the visitor set it off), that stops (the
        sirens, the delays, the countdown notification; the alert groups hear it is over) and the countdown's
        capture becomes the visit's record. The garden watch ends.
        End: the record's capture stops. Still armed: with `exit_delay` (the visitor leaving: their code, Google,
        WhatsApp 'fin') the exit delay runs again, then armed with what is still open bypassed; without
        (nobody seen for a while, the Wi-Fi, a resident), armed at once, what is open bypassed."""
        if on == self.visitor:
            return []
        before = self.watch_situation()
        out = self._visit_start() if on else self._visit_end(exit_delay)
        return [*self._privacy_from(before), *out]

    def watch_situation(self) -> str:
        """The alarm's situation for the cameras' privacy (core/privacy.py)."""
        return watch_situation(self.state, self.arm_mode, self.visitor)

    def _privacy_from(self, before: str) -> list[Command]:
        """A new look at the cameras' privacy when the situation changed since `before`."""
        now = self.watch_situation()
        return [Privacy(now)] if self.cfg.privacy and now != before else []

    def _visit_start(self) -> list[Command]:
        now = self.clock()
        self.visitor = True
        self.visit_notified = {}
        self.visit_started = self.visit_last = now
        out: list[Command] = self._end_garden(spots_off=True)
        if self.state in (PENDING, TRIGGERED):
            self.visit_record = self.capture  # kept by _alert_off: one record, from the countdown on
            if self.state == PENDING:
                out.append(ClearNotification(COUNTDOWN_TAG))
            out += self._group_disarmed()
            out += self._stop_delays()
            self.open_sensors = {}
            out += self._go(self.arm_mode or ARMED_AWAY)  # the countdown or the alarm ends (sirens off)
            self.sirens_on, self.sirens_reason = False, "visit"
        if self.visit_record is None and self.state in (*ARMED_STATES, ARMING):
            out += self._visit_capture(self.capture or self._visit_id(now), backfill=self.capture is None)
        return out

    def _visit_id(self, now: float) -> str:
        return VISIT_PREFIX + _time.strftime("%Y%m%d_%H%M%S", _time.localtime(now))

    def _visit_capture(self, folder: str, backfill: bool) -> list[Command]:
        """The visit's record: the capture into `folder` (no LEDs, nothing seen in the house)."""
        if not self.cfg.capture.rooms:
            return []
        self.visit_record = self.capture = folder
        out: list[Command] = [StartCapture(folder)]
        if backfill and self.cfg.drive.folder and self.cfg.drive.backfill:
            out.append(UploadRecent(folder, self.cfg.drive.backfill))
        return out

    def _visit_stop_record(self) -> list[Command]:
        record, self.visit_record = self.visit_record, None
        if record is not None and self.capture == record:
            self.capture = None
            return [StopCapture()]
        return []

    def _visit_end(self, exit_delay: bool) -> list[Command]:
        self.visitor = False
        self.visit_started = None
        out = self._visit_stop_record()
        if self.state in ARMED_STATES:
            seconds = self.cfg.alarm.exit.get(self.arm_mode or "", 0) if exit_delay else 0
            if seconds > 0:
                timer = self._start_delay(T_EXIT, seconds)
                return [*out, *self._go(ARMING), timer]  # _armed() bypasses what is still open
            return out + self._bypass_open()
        return out

    def _bypass_open(self) -> list[Command]:
        """Armed again after a visit: the contacts still open are bypassed (as at the end of an exit delay)."""
        cfg = self.cfg
        opened = sorted(e for e in self.contacts_on
                        if (e in cfg.main_doors or e in cfg.other_contacts) and e not in self.bypassed)
        if not opened:
            return []
        self.bypassed = sorted({*self.bypassed, *opened})
        labels = ", ".join(cfg.label(e) for e in opened)
        return [Notify(cfg.t("engine.bypass_title"), cfg.t("engine.bypass_body", labels=labels),
                       {"tag": "vigie_bypass", "level": "important"}, "bypassed", {"labels": labels})]

    def _visit_activity(self) -> None:
        if self.visitor:
            self.visit_last = self.clock()

    def visit_state(self) -> Optional[dict]:
        """What survives a restart of the visit in progress (saved by the HA layer)."""
        if not self.visitor:
            return None
        return {"record": self.visit_record, "started": self.visit_started, "last": self.visit_last}

    def resume_visit(self, saved: Optional[dict]) -> list[Command]:
        """Vigie (re)starts with a visit going on (`visitor` set from the Store, the alarm restored): its times,
        and its capture into the same record (the Drive folder continues)."""
        if not self.visitor:
            return []
        saved = saved if isinstance(saved, dict) else {}
        now = self.clock()
        try:
            self.visit_started = float(saved.get("started") or now)
            self.visit_last = float(saved.get("last") or now)
        except (TypeError, ValueError):
            self.visit_started = self.visit_last = now
        record = saved.get("record")
        if self.state in (*ARMED_STATES, ARMING) and self.visit_record is None:
            if isinstance(record, str) and record:
                return self._visit_capture(record, backfill=False)
            return self._visit_capture(self._visit_id(now), backfill=True)
        return []

    def _visit_notify(self, room: str, image: str = "") -> list[Command]:
        """A person in visitor mode: notified at most once per room per VISIT_NOTIFY_EVERY s, one
        notification per room (its tag), replaced by the next one."""
        now = self.clock()
        if now - self.visit_notified.get(room, -math.inf) < VISIT_NOTIFY_EVERY:
            return []
        self.visit_notified[room] = now
        data: dict = {"tag": f"vigie_visit_{room}", "level": "important"}
        if image:
            data["image"] = image
        return [Notify(self.cfg.t("engine.visit_title", room=room), self.cfg.t("engine.visit_body"), data,
                       "visit_person", {"zone": room})]

    # ---- countdown notification
    def _sensor_label(self, entity: str) -> str:
        """An alarm sensor as said to people: a contact's name, or the zone of a presence."""
        if not entity.startswith(PRESENCE_PREFIX):
            return self.cfg.label(entity)
        key = zone_of(self.cfg, entity) or ""
        return self.cfg.t("engine.presence_label", zone=self.cfg.zones[key].name if key in self.cfg.zones else key)

    def _countdown_notify(self, labels: list[str], delay: float, night: bool, no_door: str = "",
                          presence: bool = False) -> Notify:
        """`no_door`: the zone where someone is though no door opened. `presence`: someone is there, nothing opened just now."""
        t = self.cfg.t
        actions = [{"action": ACTION_DISARM, "title": t("engine.button_disarm")}]
        if night:
            actions.append({"action": ACTION_ARM_AWAY, "title": t("engine.button_leaving")})
        actions.append({"action": ACTION_TRIGGER, "title": t("engine.button_trigger")})  # last: away from Disarm
        what = ", ".join(labels) if labels else t("engine.countdown_sensor")
        return Notify(t("engine.countdown_title"),
                      t("engine.countdown_no_door", zone=no_door, delay=int(delay)) if no_door
                      else t("engine.countdown_presence" if presence else "engine.countdown_body", what=what, delay=int(delay)),
                      {"tag": COUNTDOWN_TAG, "level": "alarm",
                       "timeout": int(delay), "actions": actions}, "countdown", {"labels": what, "seconds": int(delay)})

    def alarm_buttons(self) -> list[dict]:
        """The buttons of the alarm's notifications (triggered, summaries): disarm (no code: the phone's lock is
        the protection, as for the countdown's; only while the alarm counts down or goes off), silence the house (the silent alarm), and, before the alert
        groups are told, tell them now. Android shows three."""
        t = self.cfg.t
        out = [{"action": ACTION_FALSE_ALARM, "title": t("engine.button_false_alarm")},
               {"action": ACTION_SILENCE, "title": t("engine.button_silence")}]
        if self.group_incident and not self.group_started:
            out.append({"action": ACTION_TELL_GROUPS, "title": t("engine.button_tell_groups")})
        return out

    def notification_action(self, action: str) -> list[Command]:
        """A button of a notification was pressed (the silence and visit buttons: the HA layer)."""
        if action == ACTION_DISARM:
            return [Disarm("notification")] if self.state not in (DISARMED, None) else []
        if action == ACTION_ARM_AWAY:
            return [ArmAway()]
        if action == ACTION_FALSE_ALARM:  # an old summary's button must never disarm an armed house
            return [Disarm("notification")] if self.state in (PENDING, TRIGGERED) else []
        if action == ACTION_TRIGGER:  # the countdown only: an old notification must never set off an armed house
            return [TriggerAlarm(self.cfg.t("engine.trigger_button"))] if self.state == PENDING else []
        if action == ACTION_TELL_GROUPS and self.state == TRIGGERED:
            return [CancelTimer(T_GROUP_START), *self._group_started()]
        return []

    # ---- introspection (panel, entities)
    def level(self) -> int:
        """Deterrence level: 0 quiet, 1 courtesy (countdown), 2 local deterrence (garden), 3 full alarm."""
        if self.state == TRIGGERED:
            return 3
        if self.garden_first is not None:
            return 2
        if self._counting():
            return 1
        return 0

    def contacts_watched(self) -> list[str]:
        """The contacts whose opening would do something now (the panel's glow): start the countdown or set the alarm
        off while armed, count as a human sign while it goes off (away). Not during a visit, nor one bypassed or
        unavailable."""
        if not (self.state in ARMED_STATES or (self.state == TRIGGERED and not self.incident_night)) or self.visitor:
            return []
        return [e for e in (*self.cfg.main_doors, *self.cfg.other_contacts)
                if e not in self.bypassed and e not in self.contacts_gone]

    def snapshot(self) -> dict:
        """Everything the engine knows, JSON-friendly (times are epoch seconds)."""
        now = self.clock()
        sustain_until = None
        if self.incident and not self.incident_night:
            sustain_until = max(self.last_sign + self.cfg.triggered.sustain, self.strong_until)
        return {
            "now": now,
            "state": self.state,
            "arm_mode": self.arm_mode,
            "level": self.level(),
            "countdown": "entry" if self.state == PENDING else None,
            "bypassed": list(self.bypassed),
            "opened": [self._sensor_label(e) for e in self.open_sensors] if self.state == PENDING else [],  # what started the countdown, in words
            "contacts_watched": self.contacts_watched(),
            "incident": self.incident,
            "incident_night": self.incident_night,
            "home_alarm": self.home_alarm,
            "capture": self.capture,
            "leds": self.leds,
            "sirens_on": self.sirens_on,
            "last_sign": self.last_sign or None,
            "strong_until": self.strong_until or None,
            "sustain_until": sustain_until,
            "garden": {"active": self.garden_first is not None, "first": self.garden_first,
                       "last": self.garden_last or None, "level": self.garden_level,
                       "level2_at": (self.garden_first + self.cfg.garden.level2_after) if self.garden_first else None,
                       "alarm_at": (self.garden_first + self.cfg.garden.alarm_after) if self.garden_first else None},
            "cameras_up": dict(self.cam_up),
            "monitored": sorted(self.monitored),
            "lost": sorted(self.lost),
            "sirens_up": dict(self.siren_up),
            "sirens_lost": sorted(self.sirens_lost),
            "contacts_lost": sorted(self.contacts_lost),
            "internet_up": self.internet_up,
            "online": self.online(),
            "offline": self.offline(),
            "person": self.person_state,
            "pc_locks": {r: t for r, t in self.pc_locks.items() if now - t < self.cfg.person_check.lock},
            "visitor": self.visitor,
            "visit": self.visit_state(),
        }

    # ---- the alarm itself
    def alarm_attributes(self) -> dict:
        """The panel's attributes (the rest of Vigie reads them too)."""
        return {"arm_mode": self.arm_mode if self.state not in (DISARMED, None) else None,
                "delay": self.delay, "expires_at": self.deadline,
                "open_sensors": dict(self.open_sensors) or None, "bypassed_sensors": list(self.bypassed) or None,
                "changed_by": self.changed_by,
                "trigger_reason": self.trigger_reason or None if self.state == TRIGGERED else None,
                "trigger_zone": self.trigger_zone if self.state == TRIGGERED else None}

    def alarm_state(self) -> dict:
        """What survives a restart (the HA layer's Store). Never a rehearsal's state: the HA layer saves
        `disarmed` while one runs."""
        return {"state": self.state, "arm_mode": self.arm_mode, "bypassed": list(self.bypassed),
                "changed_by": self.changed_by, "deadline": self.deadline, "open_sensors": dict(self.open_sensors),
                "trigger_reason": self.trigger_reason, "trigger_zone": self.trigger_zone, "leave_at": self.leave_at,
                "home_alarm": self.home_alarm}

    def request(self, cmd: Command, by: Optional[str] = None) -> list[Command]:
        """One of the engine's own alarm commands, carried out by the engine itself when it is the alarm."""
        if isinstance(cmd, TriggerAlarm):
            return self.trigger(cmd.reason, cmd.zone or None)
        if isinstance(cmd, Disarm):
            return self.disarm(by, cmd.how)
        if isinstance(cmd, ArmAway):
            return self.arm(ARMED_AWAY, by)
        if isinstance(cmd, ArmNight):
            return self.arm(ARMED_NIGHT, by)
        return []

    def _go(self, new: str, reason: str = "") -> list[Command]:
        """The alarm's state changes: announced (AlarmChanged, with the attributes once it has), then what follows
        from it (`enter`)."""
        old = self.state or DISARMED
        out = self.enter(new)
        return [AlarmChanged(old, new, self.alarm_attributes(), reason), *out]

    def _start_delay(self, name: str, seconds: float) -> StartTimer:
        self.deadline, self.delay = self.clock() + seconds, seconds
        return StartTimer(name, seconds)

    def _stop_delays(self) -> list[Command]:
        self.deadline = self.delay = None
        return [CancelTimer(T_EXIT), CancelTimer(T_ENTRY), CancelTimer(T_TRIGGER_END)]

    def arm(self, mode: str, by: Optional[str] = None) -> list[Command]:
        """Arm in `mode` (the code, if any, was checked by the HA layer). Already armed in another mode (night,
        even mid-countdown or going off, to away): disarmed first, then armed. The same mode during its exit
        delay: the delay is skipped, armed now (the dashboard keypad's 'skip'). The same mode otherwise:
        nothing. No exit delay: armed at once."""
        if mode not in ARM_MODES:
            return []
        if self.state is None:
            self.state = DISARMED
        out: list[Command] = []
        if self.state != DISARMED:
            if self.arm_mode == mode:
                if self.state != ARMING:
                    return []
                self.changed_by = by
                return self._stop_delays() + self._armed()
            out += self.disarm(by)
        self.changed_by = by
        self.arm_mode = mode
        self.bypassed, self.open_sensors = [], {}
        seconds = self.cfg.alarm.exit[mode]
        if seconds > 0:
            timer = self._start_delay(T_EXIT, seconds)
            return [*out, *self._go(ARMING), timer]
        return out + self._armed()

    def _armed(self) -> list[Command]:
        """The exit delay is over (or there is none): armed, every contact still open bypassed."""
        self._stop_delays()
        self.bypassed = sorted(e for e in self.contacts_on if e in self.cfg.main_doors or e in self.cfg.other_contacts)
        return self._go(self.arm_mode or ARMED_AWAY)

    def disarm(self, by: Optional[str] = None, how: str = "") -> list[Command]:
        """`by`: who (a code's name, an HA user, "Vigie"); `how`: what asked for it (engine.how_<how>)."""
        if self.state in (DISARMED, None):
            return []
        self.changed_by, self.disarm_how = by, how
        out = self._stop_delays()
        self.open_sensors = {}
        return out + self._go(DISARMED)

    def trigger(self, reason: str, zone: Optional[str] = None, anytime: bool = False,
                visited: bool = False) -> list[Command]:
        """The alarm goes off (armed or counting down), for the trigger time, notified with its cause. Never
        during a visit: whoever asks for the alarm then ends the visit first (the HA layer's set_quiet).
        `zone`: what set it off, when no alarm sensor did (the garden watch); else the last sensor tripped.
        `anytime` (vigie_alarm.trigger: a panic button): also while disarmed or during the exit delay, back to
        disarmed after; then, at night, in home mode and just after a visit (`visited`: it was ended for this), people are home
        (`home_alarm`). A night alarm going off already becomes one (`_night_to_home`)."""
        if anytime and self.state == TRIGGERED and self.incident_night:
            return self._night_to_home(reason)
        unarmed = anytime and self.state in (DISARMED, ARMING)
        if self.visitor or not (unarmed or self.state in (*ARMED_STATES, PENDING)):
            return []
        self.home_alarm = unarmed or (anytime and (self._night() or visited))
        leaving: list[Command] = []
        if unarmed:
            if self.state == ARMING and self.person_state not in (None, "home", "unknown", "unavailable"):
                # nobody home any more: the house is armed again once the alarm is over (_left)
                self.leave_at = self.clock() + self.cfg.arming.leave_after
                leaving = [StartTimer(T_LEAVE, self.cfg.arming.leave_after)]
            self.arm_mode = None
            self.bypassed, self.open_sensors = [], {}
            self._monitor()
        self.trigger_reason = reason
        self.trigger_zone = zone or zone_of(self.cfg, next(reversed(self.open_sensors), None))
        out = [*self._stop_delays(), *leaving]
        timer = self._start_delay(T_TRIGGER_END, self.cfg.alarm.trigger_time)
        out += self._go(TRIGGERED, reason)
        return [*out, self._triggered_notify(), timer]

    def _triggered_notify(self) -> Notify:
        reason = self.trigger_reason
        return Notify(self.cfg.t("engine.triggered_title"), reason,
                      {"tag": "vigie_triggered", "level": "alarm", "actions": self.alarm_buttons()},
                      "triggered", {"reason": reason})

    def _night_to_home(self, reason: str) -> list[Command]:
        """vigie_alarm.trigger while a night alarm goes off: the same incident, now with every siren for a new
        trigger time, and the alert groups told start_after s from now (time to call off a mistake)."""
        self.home_alarm, self.incident_night = True, False
        self.trigger_reason, self.trigger_zone = reason, None
        now = self.last_sign = self.clock()
        out = self._stop_delays()
        timer = self._start_delay(T_TRIGGER_END, self.cfg.alarm.trigger_time)
        out += [AlarmChanged(TRIGGERED, TRIGGERED, self.alarm_attributes(), reason), CancelTimer(T_NIGHT_STOP),
                *self._sirens_on(now, "triggered")]
        if self.cfg.whatsapp.enabled:
            self.group_incident, self.group_started = self.incident, False
            out.append(StartTimer(T_GROUP_START, self.cfg.whatsapp.start_after))
        self._emit("triggered", {"reason": reason, "zone": None})
        return [*out, self._triggered_notify(), timer]

    def _tripped(self, entity: str) -> list[Command]:
        """An alarm sensor went active while armed (a presence only when away). Away, a contact that isn't a
        main door: the alarm at once, also during the countdown. Otherwise the entry countdown. During the
        exit delay, otherwise during the countdown, and while the alarm goes off: nothing new."""
        cfg = self.cfg
        if self.visitor:
            return []  # a visit: recorded (doors, presence), never a countdown
        if self.state == PENDING and self._away() and entity in cfg.other_contacts:
            self.open_sensors[entity] = "on"  # a window during the countdown: no need to wait
            return self.trigger(cfg.t("engine.trigger_away_open", label=cfg.label(entity)))
        if self.state not in ARMED_STATES:
            return []
        if entity.startswith(PRESENCE_PREFIX) and not self._away():
            return []
        self.open_sensors = {entity: "on"}
        if self._away() and entity in cfg.other_contacts:
            return self.trigger(cfg.t("engine.trigger_away_open", label=cfg.label(entity)))
        delay = min(cfg.alarm.entry, cfg.alarm.entry_no_door) if self._no_door(entity) else cfg.alarm.entry_for(self.arm_mode)
        timer = self._start_delay(T_ENTRY, delay)
        return [timer, *self._go(PENDING)]

    def _no_door(self, entity: Optional[str]) -> bool:
        """The countdown comes from someone indoors though no main door opened: they didn't come in like someone
        who lives here. Not when a main door is open or bypassed (they may have used it), nor without main doors."""
        doors = self.cfg.main_doors
        return bool(entity and entity.startswith(PRESENCE_PREFIX) and doors
                    and not any(d in self.contacts_on or d in self.bypassed for d in doors))

    def _presence(self, room: str, reason: str) -> list[Command]:
        """A confirmed presence: its sensor's pulse (the history), and an alarm sensor."""
        return [Presence(room, reason), *self._tripped(PRESENCE_PREFIX + room)]

    def _delay_over(self, name: str) -> list[Command]:
        if name == T_EXIT and self.state == ARMING:
            return self._armed()
        if name == T_ENTRY and self.state == PENDING:
            labels = ", ".join(self._sensor_label(e) for e in self.open_sensors) or self.cfg.t("engine.countdown_sensor")
            return self.trigger(self.cfg.t("engine.trigger_entry_timeout", labels=labels))
        if name == T_TRIGGER_END and self.state == TRIGGERED:
            self._stop_delays()
            self.open_sensors = {}
            if self.home_alarm and self.arm_mode is None:  # it went off while disarmed: disarmed again, by nobody
                self.changed_by, self.disarm_how = None, "over"
                out = self._go(DISARMED, "over")
                self.disarm_how = ""
                return out
            home = self.came_home and self.person_state == "home"
            out = self._go(self.arm_mode or ARMED_AWAY)
            return [*out, Disarm("home")] if home else out
        return []

    def restore_alarm(self, saved: Optional[dict]) -> list[Command]:
        """Vigie (re)starts: the alarm's state saved by `alarm_state`, its delay going on from where it
        was. A delay over during the stop: arming -> armed (open contacts bypassed); triggered -> back to
        armed. A countdown always gets at least 30 s (the welcome and the code still work). Nothing usable:
        disarmed."""
        now = self.clock()
        saved = saved if isinstance(saved, dict) else {}
        state, mode = saved.get("state"), saved.get("arm_mode")
        self.home_alarm = state == TRIGGERED and saved.get("home_alarm") is True
        unarmed = self.home_alarm and mode is None
        if state not in (DISARMED, ARMING, PENDING, TRIGGERED, *ARM_MODES) or (
                state != DISARMED and mode not in ARM_MODES and not unarmed):
            state, self.home_alarm = DISARMED, False
        self.changed_by = saved.get("changed_by") or None
        self.trigger_reason = str(saved.get("trigger_reason") or "") if state == TRIGGERED else ""
        self.trigger_zone = (str(saved["trigger_zone"]) if saved.get("trigger_zone") else None) if state == TRIGGERED else None
        # Only what is still open: a contact that closed while Vigie was stopped is watched again, as if
        # its closing had been seen (contact_changed has read the contacts' states before this).
        self.bypassed = [str(e) for e in (saved.get("bypassed") or ()) if str(e) in self.contacts_on]
        self.open_sensors = {str(k): str(v) for k, v in (saved.get("open_sensors") or {}).items()}
        try:
            left = float(saved["deadline"]) - now
        except (KeyError, TypeError, ValueError):
            left = 0.0
        try:
            self.leave_at = float(saved["leave_at"])  # goes on once the residents' states are read (resume_leave)
        except (KeyError, TypeError, ValueError):
            self.leave_at = None
        self.deadline = self.delay = None
        self.arm_mode = mode if state != DISARMED else self.arm_mode
        if state == DISARMED:
            self.bypassed, self.open_sensors = [], {}
            return self._resume(DISARMED)
        if state == ARMING:
            if left <= 0:
                self.state = ARMING
                return self._armed()
            timer = self._start_delay(T_EXIT, left)
            return [*self._resume(ARMING), timer]
        if state == PENDING:
            timer = self._start_delay(T_ENTRY, max(RESUME_MIN_COUNTDOWN, left))
            return [*self._resume(PENDING), timer]
        if state == TRIGGERED and left > 0:
            timer = self._start_delay(T_TRIGGER_END, left)
            return [*self._resume(TRIGGERED), timer]
        self.open_sensors = {}
        self.saved_incident = None  # the trigger time ran out during the stop: no incident to resume
        self.home_alarm = False
        if unarmed:
            self.bypassed = []
            return self._resume(DISARMED)
        return self._resume(cast(str, mode))  # one of ARM_MODES, checked above

    # ---- automatic arming
    def person_changed(self, new: Optional[str]) -> list[Command]:
        """The household's state (core.household: "home" while any resident is home)."""
        if new in (None, "unknown", "unavailable"):
            return []  # tracker glitch: keep the last known position
        old = self.person_state
        self.person_state = new
        if old == new:
            return []
        if old is None and new != "home":
            return self.resume_leave()  # known at last after a restart
        if new == "home":
            self.leave_at = None
            out: list[Command] = [CancelTimer(T_LEAVE)]
            if old is not None and self.state == TRIGGERED:
                # Someone may be inside: only a person's own action stops an alarm going off, never a phone's position.
                # Once it is over, being home disarms again (_delay_over).
                self.came_home = True
                out.append(Notify(self.cfg.t("engine.home_alarm_title"), self.cfg.t("engine.home_alarm_body"),
                                  {"tag": "vigie_home_alarm", "level": "alarm", "actions": self.alarm_buttons()},
                                  "home_during_alarm"))
            elif old is not None and self.state not in (DISARMED, None):
                out.append(Disarm("home"))
            return out
        if old == "home":
            self._emit("house_empty", {"arms_in": self.cfg.arming.leave_after if self._will_arm() else None,
                                       "open": [self.cfg.label(e) for e in sorted(self.contacts_on)
                                                if e in self.cfg.main_doors or e in self.cfg.other_contacts]})
            self.leave_at = self.clock() + self.cfg.arming.leave_after
            return [StartTimer(T_LEAVE, self.cfg.arming.leave_after)]
        return []

    def resume_leave(self) -> list[Command]:
        """After a restart during the leave delay: it goes on, if the house is still empty. Residents not known yet:
        nothing now, `person_changed` calls this once they are. No delay was running: nothing (a house disarmed on
        purpose while away stays disarmed)."""
        if self.leave_at is None or self.person_state is None:
            return []
        if self.person_state == "home":
            self.leave_at = None
            return []
        return [StartTimer(T_LEAVE, max(RESUME_MIN_LEAVE, self.leave_at - self.clock()))]

    def _will_arm(self) -> bool:
        """The house left empty now would be armed away at the end of leave_after (`_left`). Not while an alarm
        set off with people home goes on: arming would stop it."""
        if self.home_alarm:
            return False
        return self.state in (DISARMED, *NIGHT_MODES) or (self.state in (PENDING, TRIGGERED)
                                                          and self.arm_mode in NIGHT_MODES)

    def _left(self) -> list[Command]:
        self.leave_at = None
        if self.person_state in (None, "home", "unknown", "unavailable"):
            return []
        if self.home_alarm:  # everyone fled: armed once the alarm is over
            self.leave_at = self.clock() + self.cfg.arming.leave_after
            return [StartTimer(T_LEAVE, self.cfg.arming.leave_after)]
        return [ArmAway(notify=False)] if self._will_arm() else []

    def night_time(self) -> list[Command]:
        if self.person_state == "home" and self.state == DISARMED:
            return [ArmNight()]
        return []

    def wake_time(self) -> list[Command]:
        if self.state == ARMED_NIGHT:  # never armed_home: armed by hand, disarmed by hand
            return [Disarm()]
        return []

    # ---- person check
    def person_detected(self, room: str, kind: str = "person", check: str = "llm", sensor: str = "") -> list[Command]:
        """A zone sensor turned on (see `_person_detected`), and the public `detection` event when Vigie acts on it:
        a check, a trusted detection, a record, a visit's pictures, or pictures only (`locked`: the zone was checked
        less than person_check.lock ago). While the alarm goes off, a check is its camera's next round, brought forward
        (`locked`: not at once)."""
        self.pc_locked = self.pc_round = False
        held = self._offline_note(room, check, sensor)
        out = self._person_detected(room, kind, check, sensor)
        pc = next((c for c in out if isinstance(c, PersonCheck)), None)
        if pc is not None or self.pc_round:
            self._emit("detection", {"zone": room, "sensor": sensor or None, "kind": kind,
                                     "then": "check" if pc is None else DETECTION_THEN.get(pc.mode, pc.mode), "locked": self.pc_locked})
        return [*out, *held, *self._offline_look()]

    def sensor_cleared(self, sensor: str) -> list[Command]:
        """A zone sensor turned off."""
        return [CancelTimer(T_HELD_PREFIX + sensor)] if self.offline_rules.cleared(sensor) else []

    # ---- without internet: the detections the model can't check (core/offline.py)
    def offline(self) -> bool:
        """The vision model can't be asked: no link has reached the internet for Config.offline_after (1 s of margin:
        the timer that says so may fire a little early). The main link alone being cut is not it."""
        return (self.cfg.offline.enabled and self.cfg.llm and self.internet_down_since is not None
                and self.clock() - self.internet_down_since >= self.cfg.offline_after - 1)

    def _offline_note(self, room: str, check: str, sensor: str) -> list[Command]:
        """A detection the model checks, or would: noted, online too (the outage is known some time after it started)."""
        if check != "llm" or room not in self.cfg.cameras or self.visitor or not self.cfg.offline.enabled:
            return []
        if not (self.state in AWAY_MODES or self.state in (PENDING, TRIGGERED)):
            return []
        after = self.offline_rules.detected(sensor or room, room, self.clock())
        return [] if after is None else [StartTimer(T_HELD_PREFIX + (sensor or room), after)]

    def _t_held(self, name: str) -> list[Command]:
        """The sensor is still on after its rule's `on_for`: its detection counts now."""
        sensor = name[len(T_HELD_PREFIX):]
        zone = self.offline_rules.on.get(sensor, ("", 0.0))[0]
        if not self.offline_rules.held(sensor, self.clock()):
            return []
        if self.state in (PENDING, TRIGGERED):
            if self.offline() and self._offline_believed("motion", sensor):  # by its rule only: it was heard when it turned on
                return [PersonCheck(zone, "trusted", sensor)]
            return []
        return self._offline_look()

    def _offline_look(self) -> list[Command]:
        """Armed away without internet: the detections noted meet a rule -> the countdown, once per outage (or until
        the next disarm). In the garden, the watch's warning."""
        if not self.offline() or self.visitor or self.state not in AWAY_MODES:
            return []
        now, out = self.clock(), []
        if self.offline_rules.take(now, garden=True) is not None:
            if self.garden_first is None:
                out += self.garden_human()
            else:
                self.garden_last = now  # still there; no next level without the model (_t_garden)
        met = None if self.offline_used else self.offline_rules.take(now)
        if met is None:
            return out
        cfg, zone = self.cfg, met.zone
        self.offline_used = self.offline_alarm = True
        self.alert_rooms.add(zone)
        return [*out, *self._emit("person_confirmed", {"zone": zone, "confidence": None, "source": "offline", "image": None}),
                *self._presence(zone, f"no internet, no LLM check: detections {met.detections}, within {met.seconds} s "
                                      f"({', '.join(met.zones)})"),
                Notify(cfg.t("engine.person_title", room=zone),
                       cfg.t("engine.offline_body", count=met.detections, seconds=met.seconds) if met.detections > 1
                       else cfg.t("engine.offline_body_one"), {"level": "alarm"},
                       "person_detected", {"zone": zone})]

    def _offline_believed(self, kind: str, sensor: str, room: str = "") -> bool:
        """During a countdown or the alarm without internet: is this detection a sign that someone is there? A person
        sensor's is, unless it only records; in an alarm the detections set off themselves, and for a motion sensor,
        only when a rule is met (again): a cat must not keep it ringing."""
        mode, _rule, _joint = sensor_rule(self.cfg, sensor, room)
        if mode == "record":
            return False
        if mode == "trust" or (kind == "person" and not self.offline_alarm):
            return True
        return self.offline_rules.take(self.clock(), garden=room == self.cfg.garden.zone and bool(room)) is not None

    def _person_detected(self, room: str, kind: str = "person", check: str = "llm", sensor: str = "") -> list[Command]:
        """A zone sensor with `check` turned on (`kind`: person, e.g. a camera's own person detection, or
        motion): the person check of the zone's camera. During the countdown, a sensor with an LLM check keeps it (one
        per room every ALERT_LOCK s); while the alarm goes off, it brings its camera's next check round forward
        (`_check_sooner`), if the rounds look at it. A person sensor without a check is trusted.
        `check` (the sensor's): "llm" as above; "trust": the detection is believed without an LLM ("detect":
        pictures, then an alarm indoors, the garden watch outside); "record": pictures and a notification."""
        cfg = self.cfg
        if room not in cfg.cameras:
            return []
        state = self.state
        light: list[Command] = []
        if room == cfg.garden.zone and cfg.garden.light and state in (*ARMED_STATES, PENDING, TRIGGERED):
            light = [LightOn(cfg.garden.light)]  # at once, whatever the LLM says: someone may be coming home
        if state in (PENDING, TRIGGERED) and (self.visitor or check == "trust" or (
                kind == "person" and (check != "llm" or not cfg.llm))):
            return [*light, PersonCheck(room, "trusted", sensor)]
        if state in (PENDING, TRIGGERED):  # checked: a camera takes pets for people; a confirmed person is a sign
            if check != "llm":
                return [*light, PersonCheck(room, "evidence", sensor)]
            if self.offline():  # at once: the model would only be waited for
                return [*light, PersonCheck(room, "trusted" if self._offline_believed(kind, sensor, room) else "evidence", sensor)]
            if state == PENDING:
                return [*light, *self._locked_check(room, kind, sensor, ALERT_LOCK)]
            if room in self._check_rooms():
                return [*light, *self._check_sooner(room, kind, sensor)]
            return [*light, PersonCheck(room, "evidence", sensor)]  # left out of the rounds: no check of it at all
        # Watched while armed: away, and the garden at night (indoors at night, and home mode: nothing, the occupants
        # are home).
        if not (state in AWAY_MODES or (state == ARMED_NIGHT and room == cfg.garden.zone)):
            return []
        if self.visitor:  # recorded, trusted, never sent to Gemini
            return [*light, PersonCheck(room, "visit", sensor)]
        now = self.clock()
        if check == "trust" and room == cfg.garden.zone and self.garden_first:
            return [*light, PersonCheck(room, "detect", sensor)]  # no LLM watch: each detection keeps the watch going
        if room == cfg.garden.zone and self.garden_first:
            self.pc_locked = now - self.pc_locks.get(room, 0) < cfg.person_check.lock
            return [*light, PersonCheck(room, "evidence", sensor)]
        if check == "llm" and self.offline():
            return [*light, PersonCheck(room, "evidence", sensor)]  # then `_offline_look`
        if check == "llm":
            return [*light, *self._locked_check(room, kind, sensor, cfg.person_check.lock)]
        if now - self.pc_locks.get(room, 0) < cfg.person_check.lock:
            self.pc_locked = True
            return [*light, PersonCheck(room, "evidence", sensor)]
        self.pc_locks[room] = now
        return [*light, PersonCheck(room, "detect" if check == "trust" else "record", sensor)]

    def _locked_check(self, room: str, kind: str, sensor: str, lock: float) -> list[Command]:
        """A model check of this zone, at most one every `lock` s. A detection sooner only adds its pictures now, and
        the last one is checked when the lock ends (`_t_recheck`): the first may have been a cat, this one not."""
        now = self.clock()
        left = self.pc_locks.get(room, -math.inf) + lock - now
        if left > 0:
            self.pc_locked = True
            self.pc_missed[room] = (now, kind, sensor)
            return [PersonCheck(room, "evidence", sensor), StartTimer(T_RECHECK_PREFIX + room, left)]
        self.pc_locks[room] = now
        self.pc_missed.pop(room, None)
        self.pc_asked[room] = (now, sensor)
        (self.pc_person.add if kind == "person" else self.pc_person.discard)(room)
        return [PersonCheck(room, "llm", sensor)]

    def _t_recheck(self, name: str) -> list[Command]:
        """The zone's lock is over: its last detection meanwhile, checked on the pictures of its moment, if the zone
        is still watched (not disarmed, no visit, no garden watch looking already)."""
        room = name[len(T_RECHECK_PREFIX):]
        missed = self.pc_missed.pop(room, None)
        garden = room == self.cfg.garden.zone
        watched = self.state in (*AWAY_MODES, PENDING, TRIGGERED) or (self.state == ARMED_NIGHT and garden)
        if missed is None or not watched or self.visitor or (garden and self.garden_first):
            return []
        if self.offline():
            return []  # noted when it was made (_offline_note)
        at, kind, sensor = missed
        if self.state == TRIGGERED:  # the alarm went off meanwhile: the rounds look at its camera
            return self._check_sooner(room, kind, sensor, at) if room in self._check_rooms() else []
        self.pc_locks[room] = self.clock()
        self.pc_asked[room] = (at, sensor)
        (self.pc_person.add if kind == "person" else self.pc_person.discard)(room)
        return [PersonCheck(room, "llm", sensor, at)]

    def sees(self, v: Verdict) -> bool:
        """The model's answer confirms a person."""
        return v.human and v.confidence >= self.cfg.person_check.confirm

    def should_escalate(self, v: Verdict) -> bool:
        return v.human or v.confidence >= self.cfg.person_check.escalate

    def person_result(self, room: str, mode: str, verdict: Optional[Verdict], n_images: int,
                      image: str = "", first: Optional[Verdict] = None) -> list[Command]:
        """Result of the pipeline. `verdict` is the final one (after escalation), None if every model failed."""
        cfg = self.cfg
        data: dict[str, Any] = {"level": "alarm"}
        if image:
            data["image"] = image
        if self.state == PENDING:  # someone who should be there set the countdown off: a visit stops it
            data["actions"] = [{"action": ACTION_ITS_ME, "title": cfg.t("engine.button_its_me")},
                               {"action": ACTION_TRIGGER, "title": cfg.t("engine.button_trigger")}]
        if mode == "visit":
            # Visitor mode while armed: the camera is trusted. Indoors (away) it is an alarm sensor, so a new silent
            # incident starts and the capture records the visit; the garden is only recorded.
            out: list[Command] = []
            if room != cfg.garden.zone and cfg.cameras[room].check and self.state in AWAY_MODES:
                self._visit_activity()  # the garden is not: passers-by, animals
                out += self._presence(room, "visit: the camera's own person detection, trusted without an LLM "
                                            "check (recorded, no countdown)")
            return out + self._visit_notify(room, image)
        if mode == "trusted":
            # The camera's own detection while the alarm goes off is a human sign (keeps the sirens on).
            sign = self.sign(cfg.t("engine.sign_camera_person", room=room), zone=room)
            if self.visitor:
                out = [] if room == cfg.garden.zone else self._presence(
                    room, f"visitor mode: the camera's own person detection (alarm {self.state})")
                return out + self._visit_notify(room, image) + sign
            # The garden is no alarm sensor (no pulse), but once the countdown or the alarm runs it counts
            # like the indoors: closed to anyone but the occupants, a person there is likely carrying things out.
            out = [] if room == cfg.garden.zone else self._presence(
                room, f"the camera's own person detection, believed without an LLM check while the alarm is {self.state}")
            if self._new_alert_rooms([room]):
                self._emit("person_confirmed", {"zone": room, "confidence": None, "source": "trusted",
                                                "image": image or None})
                more = (cfg.t("engine.summary_every", minutes=cfg.summary.every // 60 or 1)
                        if self._summaries() else "")
                out.append(self._person_notify(room, cfg.t("engine.camera_detection_body", state=self.state, more=more),
                                               {**data, "tag": "vigie_human"}))
            return out + sign + self._look_again([room])
        if mode == "record":  # check: record: the user is told, nothing else
            return [Notify(cfg.t("engine.person_title", room=room), cfg.t("engine.record_body", state=self.state),
                           {**data, "level": "info", "tag": f"vigie_record_{room}"}, "person_detected", {"zone": room})]
        if mode == "detect":  # check: trust, while armed: the camera's own detection is believed
            if self.state in (PENDING, TRIGGERED):
                return self.sign(cfg.t("engine.sign_camera_person", room=room), zone=room) + self._look_again([room])
            if room == cfg.garden.zone:
                return self.garden_human()
            if self.state not in AWAY_MODES:
                return []
            self.alert_rooms.add(room)
            return [*self._emit("person_confirmed", {"zone": room, "confidence": None, "source": "trusted", "image": image or None}),
                    *self._presence(room, "the camera's own person detection (check: trust, no LLM)"),
                    Notify(cfg.t("engine.person_title", room=room), cfg.t("engine.detect_body"), data, "person_detected",
                           {"zone": room})]
        if mode != "llm":
            return []
        asked_at, asked = self.pc_asked.get(room, (0.0, ""))
        if n_images and verdict is not None and not self.sees(verdict):
            self.offline_rules.forget(room, asked_at)
        if ((n_images == 0 or verdict is None) and self.state in (PENDING, TRIGGERED) and room in self.pc_person
                and (not self.offline() or self._offline_believed("person", asked, room))):
            # Nobody can check it (the internet cut?) and something is going on already: the camera is believed.
            self._check_result(room, "no_image" if n_images == 0 else "unavailable", None, first, image or None, "sign")
            return self.person_result(room, "trusted", None, n_images, image)
        if n_images == 0:
            self._check_result(room, "no_image", None, first, None, "none")
            return [*self._emit("llm_unavailable", {"zone": room, "why": "no_image"}),
                    Notify(cfg.t("engine.no_image_title", room=room),
                           cfg.t("engine.no_image_body", state=self.state), data, "no_image",
                           {"zone": room, "state": self.state}), *self._offline_look()]
        if verdict is None:
            self._check_result(room, "unavailable", None, first, image, "none")
            return [*self._emit("llm_unavailable", {"zone": room, "why": "no_answer"}),
                    Notify(cfg.t("engine.llm_down_title", room=room),
                           cfg.t("engine.llm_down_body", state=self.state), data, "llm_unavailable",
                           {"zone": room, "state": self.state}), *self._offline_look()]
        if not self.sees(verdict):
            self._check_result(room, "nobody", verdict, first, image, "none")
            return []
        if self.state in (PENDING, TRIGGERED):
            # The countdown or the alarm runs already: a sign, and the zone's first person is notified.
            self._check_result(room, "person", verdict, first, image, "sign")
            told: list[Command] = []
            if not self.visitor and self._new_alert_rooms([room]):
                self._emit("person_confirmed", {"zone": room, "confidence": verdict.confidence, "source": "check",
                                                "image": image or None, "description": verdict.description})
                told = [self._person_notify(room, cfg.t("engine.llm_confirmed_body", models=verdict.model, description=verdict.description),
                                            {**data, "tag": f"vigie_human_{room}"})]
            if room != cfg.garden.zone and not self.visitor:
                told = [Presence(room, f"LLM check ({verdict.model}, {verdict.confidence:.0%}): {verdict.description}"), *told]
            return told + self.sign(cfg.t("engine.sign_person_confirmed", room=room), zone=room) + self._look_again([room])
        if room == cfg.garden.zone:
            self._check_result(room, "person", verdict, first, image, "garden")
            return self.garden_human()
        if self.state not in AWAY_MODES:
            self._check_result(room, "person", verdict, first, image, "none")
            return []
        self._check_result(room, "person", verdict, first, image, "countdown")
        models = verdict.model if first is None else f"{first.model} → {verdict.model}"
        self.alert_rooms.add(room)  # notified here: not again by the trusted detections of the countdown
        return [*self._emit("person_confirmed", {"zone": room, "confidence": verdict.confidence, "source": "check",
                                          "image": image or None, "description": verdict.description}),
                *self._presence(room, f"LLM check ({models}, {verdict.confidence:.0%}): {verdict.description}"),
                Notify(cfg.t("engine.person_title", room=room),
                       cfg.t("engine.llm_confirmed_body", models=models, description=verdict.description), data,
                       "person_detected", {"zone": room})]

    def _person_notify(self, room: str, body: str, data: dict) -> Notify:
        """The first person of a zone, told: "Person detected" before the alarm, "Person seen" while it goes off (the
        rounds' own notification, which then waits HUMAN_NOTIFY_EVERY s)."""
        if self.state == TRIGGERED:
            self.human_notified[room] = self.clock()
            return Notify(self.cfg.t("engine.human_title", room=room), body, data, "person_seen", {"zone": room, "description": body})
        return Notify(self.cfg.t("engine.person_title", room=room), body, data, "person_detected", {"zone": room})

    def _check_result(self, room: str, result: str, verdict: Optional[Verdict], first: Optional[Verdict],
                      image: Optional[str], outcome: str) -> None:
        """The public `check_result` event: a person check's verdict (`result`: person, nobody, unavailable,
        no_image) and what Vigie did with it (`outcome`: countdown, sign, garden, none)."""
        models = None if verdict is None else (verdict.model if first is None else f"{first.model} → {verdict.model}")
        self._emit("check_result", {"zone": room, "result": result,
                                    "confidence": None if verdict is None else verdict.confidence,
                                    "description": (verdict.description or None) if verdict is not None else None,
                                    "models": models, "escalated": first is not None, "image": image or None,
                                    "outcome": outcome})

    # ---- garden
    def _end_garden(self, spots_off: bool = False) -> list[Command]:
        """The watch is over. `spots_off`: also turn off the spots it turned on (nobody there any more;
        on a disarm they stay: someone is home)."""
        active = self.garden_first is not None
        self.garden_first = None
        self.garden_level = 0
        out: list[Command] = [CancelTimer(T_GARDEN), CancelTimer(T_GARDEN_WARN)] if active else []
        if active and self.state in ARMED_STATES:  # a countdown, the alarm or a disarm closes its span anyway
            out.append(RecordEvent({"kind": "garden", "milestone": "ended", "level": 0, "room": self.cfg.garden.zone}))
        if self.garden_spots and spots_off and self.cfg.garden.spots:
            out.append(LightOff(self.cfg.garden.spots, tamper=False))
        self.garden_spots = False
        return out

    def _garden_warning(self) -> list[Command]:
        if not self.cfg.garden.speakers:
            return []
        return [*self.cfg.say("garden_warning", [GARDEN_SPEAKER]),
                StartTimer(T_GARDEN_WARN, self.cfg.garden.warn_every)]

    def garden_human(self) -> list[Command]:
        """A person confirmed in the garden (person check or garden watch)."""
        cfg = self.cfg
        if self.state not in ARMED_STATES or self.visitor or self._awake():
            return []  # home mode: it may be them; disarmed, or pending/triggered: the main logic handles it; visitor mode: no watch
        now = self.clock()
        if self.garden_first is None:
            # It may well be an occupant or a visitor coming home: a warning, light, no siren yet.
            self.garden_first = self.garden_last = now
            self.garden_level = 1
            what = [cfg.t("engine.garden_floodlight")] + (
                [cfg.t("engine.garden_message")] if cfg.garden.speakers else []) + (
                [cfg.garden.spots_name or cfg.t("engine.garden_spots")] if cfg.garden.spots and self._away() else [])
            out: list[Command] = [RecordEvent({"kind": "garden", "milestone": "started", "level": 1, "room": cfg.garden.zone}),
                                  Notify(cfg.t("engine.garden_title"),
                                         cfg.t("engine.garden_body", what=", ".join(what).capitalize(),
                                               siren_min=cfg.garden.level2_after // 60,
                                               alarm_min=cfg.garden.alarm_after // 60),
                                         {"tag": "vigie_garden", "level": "important"}, "garden",
                                         {"what": ", ".join(what)})]
            if cfg.garden.light:
                out.append(LightOn(cfg.garden.light))
            if cfg.garden.spots and self._away():
                self.garden_spots = True
                out.append(LightOn(cfg.garden.spots))
            out += self._garden_warning()
            if cfg.garden.siren_short:
                out.append(GardenSiren(cfg.garden.siren_short))
            out.append(StartTimer(T_GARDEN, cfg.garden.check_every))
            return out
        self.garden_last = now
        return self._garden_escalate(now)

    def _garden_escalate(self, now: float) -> list[Command]:
        """Next level once its time is reached, only while the person is still there (seen at the last
        check or so): a visitor who walked in and left never gets the siren."""
        cfg = self.cfg
        if now - self.garden_last > cfg.garden.check_every + GARDEN_SEEN_MARGIN:
            return []  # not seen recently: the next sighting escalates, or the watch ends
        elapsed = now - (self.garden_first or now)
        if self.garden_level < 3 and elapsed >= cfg.garden.alarm_after:
            self.garden_level = 3
            return [*self._end_garden(), TriggerAlarm(cfg.t("engine.trigger_garden", minutes=int(elapsed // 60)),
                                                      cfg.garden.zone)]
        if self.garden_level < 2 and elapsed >= cfg.garden.level2_after:
            self.garden_level = 2
            out: list[Command] = [RecordEvent({"kind": "garden", "milestone": "level2", "level": 2, "room": cfg.garden.zone}),
                                  GardenSiren(cfg.garden.siren_long),
                                  Notify(cfg.t("engine.garden_still_title"),
                                         cfg.t("engine.garden_still_body", minutes=int(elapsed // 60),
                                               siren_s=cfg.garden.siren_long,
                                               alarm_min=cfg.garden.alarm_after // 60),
                                         {"tag": "vigie_garden", "level": "important"}, "garden_still",
                                         {"minutes": int(elapsed // 60)})]
            if self._night():
                out += cfg.say("garden_night", [cfg.night.zone])
            return out
        return []

    def garden_result(self, seen: bool) -> list[Command]:
        """Result of a garden check."""
        if self.garden_first is None:
            return []
        if seen:
            return self.garden_human()
        now = self.clock()
        if now - self.garden_last >= self.cfg.garden.end_after:
            return [*self._end_garden(spots_off=True),
                    Notify(self.cfg.t("engine.garden_clear_title"), self.cfg.t("engine.garden_clear_body"),
                           {"tag": "vigie_garden"}, "garden_clear")]
        return []

    # ---- tampering
    def _camera_baseline(self) -> list[Command]:
        """At arming: cameras and sirens alive are monitored; the others get one alert."""
        self.monitored = {r for r in self.watched if self.cam_up.get(r, True)}
        self.lost = set()
        self.sirens_monitored = {k for k in self.cfg.sirens if self.siren_up.get(k, True)}
        self.sirens_lost = set()
        self.losses, self.restarting = {"camera": {}, "siren": {}}, set()
        out: list[Command] = []
        down = [r for r in self.cfg.cameras if r in self.watched and not self.cam_up.get(r, True)]
        if down:
            msg = self.cfg.t("engine.cameras_down_body", rooms=", ".join(down))
            out += [RecordEvent({"kind": "tamper", "event": "cameras_unreachable_at_arming", "msg": msg, "rooms": down}),
                    Notify(self.cfg.t("engine.cameras_down_title"), msg, {"tag": "vigie_cameras"}, "cameras_down",
                           {"zones": ", ".join(down)})]
        sdown = [k for k in self.cfg.sirens if not self.siren_up.get(k, True)]
        if sdown:
            msg = self.cfg.t("engine.sirens_down_body", sirens=", ".join(sdown))
            out += [RecordEvent({"kind": "tamper", "event": "sirens_unreachable_at_arming", "msg": msg, "sirens": sdown,
                                 "rooms": list(dict.fromkeys(self.cfg.sirens[k].zone for k in sdown))}),
                    Notify(self.cfg.t("engine.sirens_down_title"), msg, {"tag": "vigie_sirens"}, "sirens_down",
                           {"sirens": ", ".join(sdown)})]
        self.contacts_lost = set()
        return out + self._contacts_alert(sorted(self.contacts_gone), at_arming=True)

    # The contacts' availability in HA: an unavailable one can't set the alarm off. Told once, together (a Zigbee
    # outage takes them all), never a sign of someone inside.
    def _contact_link(self, entity: str, state: Optional[str]) -> list[Command]:
        if state in (None, "unavailable"):  # `unknown`: available, no state sent yet (as siren_reachable)
            if entity in self.contacts_gone:
                return []
            self.contacts_gone[entity] = self.clock()
            first = len(self.contacts_gone.keys() - self.contacts_lost) == 1  # else the timer already runs
            return self._contacts_timer(self.cfg.tamper.lost_after) if first else []
        if self.contacts_gone.pop(entity, None) is None or entity not in self.contacts_lost:
            return []  # its timer finds it back
        self.contacts_lost.discard(entity)
        out: list[Command] = [self._contacts_event("contacts_back", [entity]),
                              *self._emit("tamper", {"what": "contact", "key": entity, "lost": False})]
        if not self.contacts_lost:
            out.append(Notify(self.cfg.t("engine.contacts_back_title"), self.cfg.t("engine.contacts_back_body"),
                              {"tag": "vigie_contacts"}, "contacts_back"))
        return out

    def _contacts_timer(self, seconds: float) -> list[Command]:
        return [StartTimer(T_CONTACTS_LOST, seconds)] if self.state in (*ARMED_STATES, PENDING, TRIGGERED) else []

    def _t_contacts_lost(self, _name: str) -> list[Command]:
        if self.state not in (*ARMED_STATES, PENDING, TRIGGERED):
            return []
        now, after = self.clock(), self.cfg.tamper.lost_after
        waiting = {e: t + after - now for e, t in self.contacts_gone.items() if e not in self.contacts_lost}
        late = [left for left in waiting.values() if left > 1]
        return [*self._contacts_alert(sorted(e for e, left in waiting.items() if left <= 1)),
                *(self._contacts_timer(min(late)) if late else [])]

    def _contacts_alert(self, entities: list[str], at_arming: bool = False) -> list[Command]:
        if not entities:
            return []
        self.contacts_lost.update(entities)
        for e in entities:
            self._emit("tamper", {"what": "contact", "key": e, "lost": True})
        labels, t = ", ".join(self.cfg.label(e) for e in sorted(self.contacts_lost)), self.cfg.t
        return [self._contacts_event("contacts_unreachable_at_arming" if at_arming else "contacts_lost", entities),
                Notify(t("engine.contacts_lost_title"), t("engine.contacts_lost_body", labels=labels),
                       {"tag": "vigie_contacts", "level": "important"}, "contacts_lost", {"labels": labels})]

    def _contacts_event(self, what: str, entities: list[str]) -> RecordEvent:
        zones = [z for e in entities if (z := zone_of(self.cfg, e))]
        return RecordEvent({"kind": "tamper", "event": what, "contacts": [self.cfg.label(e) for e in entities],
                            "rooms": list(dict.fromkeys(zones)), "alarm": self.state})

    # Camera pings and the Zigbee sirens' availability in HA (Zigbee2MQTT's): one rule. Monitored once seen alive
    # while armed; gone for tamper.lost_after -> an alert and a strong sign; back -> told.
    def camera_ping(self, room: str, up: bool) -> list[Command]:
        return self._link("camera", room, up)

    def siren_link(self, key: str, up: bool) -> list[Command]:
        return self._link("siren", key, up)

    def _tamper(self, kind: str) -> tuple[dict[str, bool], set[str], set[str], str]:
        """(last known state, monitored, lost, timer prefix) of the cameras or the sirens."""
        if kind == "camera":
            return self.cam_up, self.monitored, self.lost, LOST_PREFIX
        return self.siren_up, self.sirens_monitored, self.sirens_lost, SIREN_LOST_PREFIX

    def _link(self, kind: str, key: str, up: bool) -> list[Command]:
        seen, monitored, lost, prefix = self._tamper(kind)
        prev = seen.get(key)
        seen[key] = up
        if up:
            self.link_down.pop((kind, key), None)
            if kind == "camera":
                self.restarting.discard(key)
        elif prev != up:
            self.link_down[kind, key] = self.clock()
        if prev == up or self.state not in (*ARMED_STATES, PENDING, TRIGGERED):
            return []
        if not up:
            return [StartTimer(prefix + key, self.cfg.tamper.lost_after)] if key in monitored else []
        monitored.add(key)
        out: list[Command] = [CancelTimer(prefix + key)]
        if key in lost:
            lost.discard(key)
            out += [self._tamper_event(kind, key, "back"), *self._emit("tamper", {"what": kind, "key": key, "lost": False})]
            out.append(self._back_notify(kind, key))
        return out

    def _restart_left(self) -> float:
        """How long the cameras' restart window (tamper.camera_restarts) still lasts, 0 outside one."""
        lt = _time.localtime(self.clock())
        now = lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec
        left = [(b - now) % 86400 for a, b in self.cfg.tamper.camera_restarts if (now - a) % 86400 < (b - a) % 86400]
        return max(left, default=0)

    def _losses_text(self, kind: str) -> str:
        """Each camera or siren of the group, with its times: those still gone first."""
        t, at = self.cfg.t, lambda x: _time.strftime("%H:%M", _time.localtime(x))
        out = []
        for key, x in sorted(self.losses[kind].items(), key=lambda i: (i[1].until is not None, i[1].since)):
            span = (t("engine.loss_since", name=key, start=at(x.since)) if x.until is None else
                    t("engine.loss_span", name=key, start=at(x.since), end=at(x.until)))
            out.append(t("engine.loss_times", span=span, count=x.times) if x.times > 1 else span)
        return " · ".join(out)

    def _lost_notify(self, kind: str, key: str) -> tuple[Notify, bool]:
        """The alert of a loss, and whether it is a quiet one. The losses share a notification while they follow each other
        within tamper.group_for: a camera's first loss is always an alert, one that comes and goes only updates it.
        During the countdown or the alarm, every loss is an alert."""
        now, s, t = self.clock(), self.cfg.tamper.lost_after, self.cfg.t
        group, keep = self.losses[kind], self.cfg.tamper.group_for
        if not keep or all(x.until is not None and now - x.until >= keep for x in group.values()):
            group.clear()
        old = group.get(key)
        group[key] = Loss(self.link_down.get((kind, key), now), times=old.times + 1 if old else 1)
        gone = [k for k, x in group.items() if x.until is None]
        quiet = old is not None and self.state in ARMED_STATES
        title, body = t(f"engine.{kind}_lost_title", name=key), t(f"engine.{kind}_lost_body", s=s)
        if len(group) > 1 or old is not None:
            title = title if len(gone) == 1 else t(f"engine.{kind}_lost_titles", names=", ".join(gone))
            body = self._losses_text(kind) + (". " + t("engine.siren_lost_still") if kind == "siren" else "")
        data = {"tag": TAMPER_TAGS[kind] + ("lost" if keep else key), **(QUIET_UPDATE if quiet else {"level": "important"})}
        return Notify(title, body, data, f"{kind}_lost", {"name": key, "seconds": s}), quiet

    def _back_notify(self, kind: str, key: str) -> Notify:
        """Back: the notification of its loss, updated. The others still gone stay in its title."""
        t, group, keep = self.cfg.t, self.losses[kind], self.cfg.tamper.group_for
        if key in group:
            group[key].until = self.clock()
        title, body, data = t(f"engine.{kind}_back_title", name=key), t(f"engine.{kind}_back_body"), {"tag": TAMPER_TAGS[kind] + ("lost" if keep else key)}
        if len(group) > 1 or any(x.times > 1 for x in group.values()):
            gone = [k for k, x in group.items() if x.until is None]
            names, what = gone or list(group), "lost" if gone else "back"
            title = t(f"engine.{kind}_{what}_title", name=names[0]) if len(names) == 1 else t(
                f"engine.{kind}_{what}_titles", names=", ".join(names))
            body, data = self._losses_text(kind), {**data, **QUIET_UPDATE}
        return Notify(title, body, data, f"{kind}_back", {"name": key})

    def contact_case(self, entity: str, opened: bool) -> list[Command]:
        """A contact's own tamper switch: its case opened, or torn off, while armed is an alert, and a strong sign once the alarm
        goes off. It never sets the alarm off. Its first word (a start) only says how it is."""
        was = self.case_open.get(entity)
        self.case_open[entity] = opened
        if was is None or was == opened or not self._guarded:
            return []
        t, label, zone = self.cfg.t, self.cfg.label(entity), zone_of(self.cfg, entity)
        out: list[Command] = [self._contacts_event("contact_case_open" if opened else "contact_case_back", [entity]),
                              *self._emit("tamper", {"what": "case", "key": entity, "lost": opened})]
        if opened:
            out += [Notify(t("engine.contact_tampered_title", label=label), t("engine.contact_tampered_body"),
                           {"tag": f"vigie_case_{entity}", "level": "important"}, "contact_tampered", {"label": label}),
                    *self.sign(t("engine.sign_contact_tampered", label=label), strong=True, kind="tamper", zone=zone, entity=entity)]
        return out

    def _gone(self, kind: str, key: str) -> list[Command]:
        """Its lost_after timer fired: still gone -> lost."""
        seen, monitored, lost, prefix = self._tamper(kind)
        if seen.get(key, True) or key not in monitored:
            return []
        t = self.cfg.t
        if key in lost:  # told without a sound, and still gone (STILL_GONE)
            return [self._still_gone(kind, key)]
        if kind == "camera" and self.state in ARMED_STATES and (left := self._restart_left()):
            self.restarting.add(key)
            return [StartTimer(prefix + key, left + self.cfg.tamper.lost_after)]  # a last restart gets its time too
        self.restarting.discard(key)
        lost.add(key)
        alert, quiet = self._lost_notify(kind, key)
        said: list[Command] = []
        if self.state == TRIGGERED and self.incident is not None and not self.home_alarm:  # told to whoever is inside
            said = self.cfg.say("tamper", [self.cfg.night.zone] if self.incident_night and not self._awake() else list(self.cfg.speakers),
                                name=key)
        return [self._tamper_event(kind, key, "lost"), *self._emit("tamper", {"what": kind, "key": key, "lost": True}), alert,
                *([StartTimer(prefix + key, STILL_GONE)] if quiet else []),
                *said, *self.sign(t(f"engine.sign_{kind}_lost", name=key), strong=True, kind="tamper",
                           zone=key if kind == "camera" else None)]

    def _still_gone(self, kind: str, key: str) -> Notify:
        t, seconds = self.cfg.t, self.cfg.tamper.lost_after + STILL_GONE
        return Notify(t(f"engine.{kind}_lost_title", name=key), self._losses_text(kind),
                      {"tag": TAMPER_TAGS[kind] + "lost", "level": "important"}, f"{kind}_lost", {"name": key, "seconds": seconds})

    def _tamper_event(self, kind: str, key: str, what: str) -> RecordEvent:
        """For the session's journal and the zone's timeline: camera_lost / _back (`room`: the camera's zone),
        siren_lost / _back (`siren`: its key, `room`: its zone)."""
        ev = {"kind": "tamper", "event": f"{kind}_{what}", "room": key, "alarm": self.state}
        if kind == "siren":
            siren = self.cfg.sirens.get(key)
            ev.update(siren=key, room=siren.zone if siren else None)
        return RecordEvent(ev)

    # ---- the internet: the main link (a cut is a tampering sign), and any link (`online`: the vision model can be asked)
    @property
    def internet_up(self) -> bool:
        """The main link works, as far as its ping says."""
        return self.main_ping is not False

    def online(self) -> bool:
        """Some link reaches the internet: a ping answers, or none has spoken yet. Without offline.ping, the main link's."""
        said = [p for p in (self.main_ping, self.other_ping) if p is not None]
        return any(said) or not said

    @property
    def _offline_timed(self) -> bool:
        """Offline has its own time to come (T_OFFLINE), else T_INTERNET's."""
        return bool(self.cfg.offline.ping) or self.cfg.offline.after is not None

    def internet_known(self, up: Optional[bool], other: bool = False) -> None:
        """A ping's state, without what follows from a change (a start). `other`: offline.ping's, else the main link's.
        None (unavailable, offline.ping only): the main link's decides alone, if it has spoken."""
        if not other:
            self.main_ping = up
        elif up is not None or self.main_ping is not None:
            self.other_ping = up
        if self.online():
            self.internet_down_since = None
        elif self.internet_down_since is None:
            self.internet_down_since = self.clock()

    def internet(self, up: Optional[bool], other: bool = False) -> list[Command]:
        """A ping's state (as `internet_known`) and what follows from a change."""
        was_up, was_down, offline = self.internet_up, self.internet_down_since is not None, self.offline()
        self.internet_known(up, other)
        out: list[Command] = []
        if was_up != self.internet_up:
            out += self._main_link(self.internet_up)
        if was_down and self.internet_down_since is None:
            self.offline_used = False
            if offline and self.garden_first is not None and self.cfg.check_mode(self.cfg.garden.zone or "") != "trust":
                self.garden_first = self.clock()  # its levels start from the model's first look, not from the outage
            if self._offline_timed:
                out.append(CancelTimer(T_OFFLINE))
        elif not was_down and self.internet_down_since is not None and self._offline_timed and self._guarded:
            out.append(StartTimer(T_OFFLINE, self.cfg.offline_after))
        return out

    @property
    def _guarded(self) -> bool:
        return self.state in (*ARMED_STATES, PENDING, TRIGGERED)

    def _main_link(self, up: bool) -> list[Command]:
        """The main link is cut, or back: the tampering side, whatever the other link does."""
        if not up:
            return [StartTimer(T_INTERNET, self.cfg.tamper.internet_lost_after)] if self._guarded else []
        out: list[Command] = [CancelTimer(T_INTERNET)]
        if self.internet_reported:
            self.internet_reported = False
            if self.state != DISARMED:
                out += [RecordEvent({"kind": "tamper", "event": "internet_back", "alarm": self.state}),
                        *self._emit("tamper", {"what": "internet", "key": None, "lost": False})]
        return out

    def light_switched_on(self, entity: str, parent_automation: Optional[str] = None) -> list[Command]:
        """A light went off -> on. Only matters while the alarm goes off with nobody home (away)."""
        cfg = self.cfg
        if self.state != TRIGGERED or self.incident is None or self.incident_night or self.home_alarm:
            return []
        if not light_watched(cfg, entity) or (parent_automation and parent_automation in cfg.lights.ignore_parents):
            return []
        out: list[Command] = [LightOff(entity)]
        now = self.clock()
        if now - self.last_lights_message >= LIGHTS_MESSAGE_EVERY:
            self.last_lights_message = now
            out += cfg.say("lights_off", list(cfg.speakers))
        return out + self.sign(cfg.t("engine.sign_light", entity=entity), kind="light", entity=entity)

    # ---- events
    def incident_state(self) -> Optional[dict]:
        """What survives a restart of the incident in progress (saved by the HA layer)."""
        if self.incident is None:
            return None
        return {"id": self.incident, "night": self.incident_night,
                "started": self.incident_started,
                "last_sign": self.last_sign, "strong_until": self.strong_until,
                "group_started": self.group_started}

    def _resume(self, state: str) -> list[Command]:
        """Take the alarm's state at a (re)start, restore_alarm having set the fields that go with it.

        While armed, the cameras answering pings are monitored again (silently: the
        "unreachable at arming" alert was given at the real arming). Triggered: the incident is
        resumed (`saved_incident`: the one in progress before the restart, same id so the Drive folder
        continues). Pending: the countdown goes on (restore_alarm restarts its timer)."""
        self.state = state
        if state in (*ARMED_STATES, PENDING, TRIGGERED):
            self._monitor()
        # a contact not back a while after the restart is told (again: it can't set the alarm off)
        gone: list[Command] = self._contacts_timer(self.cfg.tamper.lost_after) if self.contacts_gone else []
        out: list[Command] = []
        if state == PENDING:
            out = self._alert_on(self._new_id(self.clock()))
        saved, self.saved_incident = self.saved_incident, None  # used, or obsolete
        if state == TRIGGERED:
            out = self._begin_incident(resumed=True, saved=saved)
            self._emit("resumed", {"sirens": self.sirens_on})
        elif state == PENDING:
            self._emit("resumed", {"sirens": False})
        return [*gone, *out]

    def _monitor(self) -> None:
        """The cameras and sirens that answer are watched: one going offline is tampering."""
        self.monitored = {r for r in self.watched if self.cam_up.get(r, True)}
        self.sirens_monitored = {k for k in self.cfg.sirens if self.siren_up.get(k, True)}

    def enter(self, new: str) -> list[Command]:
        """The alarm's state becomes `new`: what follows from it. The caller has set the fields that go with it.
        On its own (no announcement, no delay running): the rehearsal."""
        old, before = self.state or DISARMED, self.watch_situation()
        out = self._alarm_reactions(old, new)
        out = [*self._privacy_from(before), *out]  # the cameras first (an alarm: they open)
        ev = self._alarm_event(old, new)
        if ev is not None:
            self._emit(*ev)
        return out

    def _emit(self, etype: str, data: dict) -> list[Command]:
        """A public event (core/events.py) for the HA layer to fire after the commands it came with: kept apart
        from the commands so it is never muted, silenced or held back by a rehearsal. [] (spliced in lists)."""
        self.events.append((etype, data))
        return []

    def drain_events(self) -> list[tuple[str, dict]]:
        out, self.events = self.events, []
        return out

    def _alarm_event(self, old: str, new: str) -> Optional[tuple[str, dict]]:
        """The public event of a state change, read after the reactions (bypassed contacts known)."""
        cfg = self.cfg
        if new == ARMING:
            return ("arming", {"mode": self.arm_mode, "by": self.changed_by, "delay": self.delay,
                                   "open": [cfg.label(e) for e in sorted(self.contacts_on)
                                            if e in cfg.main_doors or e in cfg.other_contacts]})
        if new in ARMED_STATES and old in (DISARMED, ARMING):
            return ("armed", {"mode": new, "by": self.changed_by, "bypassed": [cfg.label(e) for e in self.bypassed]})
        if new == PENDING:
            entity = next(iter(self.open_sensors), None)
            presence = bool(entity and entity.startswith(PRESENCE_PREFIX))
            return ("countdown", {"opened": cfg.label(entity) if entity and not presence else None,
                                      "entity": entity if not presence else None, "zone": zone_of(cfg, entity),
                                      "reason": "presence" if presence else "contact",
                                      "deadline": self.deadline, "delay": self.delay})
        if new == TRIGGERED:
            return ("triggered", {"reason": self.trigger_reason or None, "zone": self.trigger_zone})
        if old == TRIGGERED and self.last_incident and (new in ARMED_STATES or self.disarm_how == "over"):
            ended = self.last_incident
            return ("alarm_over", {"ended": ended["id"], "minutes": ended["minutes"], "zones": list(ended["zones"])})
        if new == DISARMED:
            return ("disarmed", {"by": self.changed_by, "from": old})
        return None

    def _alarm_reactions(self, old: str, new: str) -> list[Command]:
        cfg = self.cfg
        self.state = new
        if new not in (PENDING, TRIGGERED):
            self.offline_alarm = False
            self.offline_rules.reset()
        if new == DISARMED:
            self.offline_used = False
        if new in ARMED_STATES:
            self.arm_mode = new
        out = self._arming_messages(old, new)
        if new != TRIGGERED:
            self.trigger_reason, self.trigger_zone, self.home_alarm = "", None, False
        if new in ARMED_STATES:
            if old in (DISARMED, ARMING):
                out += self._camera_baseline()
            if old in (DISARMED, ARMING) and cfg.notifying("armed"):
                labels = ", ".join(cfg.label(e) for e in self.bypassed)
                out.append(Notify(cfg.t("engine.armed_title", mode=state_text(cfg.language, new)),
                                  cfg.t("engine.armed_body", labels=labels) if labels else cfg.t("engine.armed_body_none"),
                                  {"tag": "vigie_armed", "level": "low"}, "armed",
                                  {"mode": state_text(cfg.language, new), "labels": labels}))
            if old in (DISARMED, ARMING) and self.bypassed:
                labels = ", ".join(cfg.label(e) for e in self.bypassed)
                out.append(Notify(cfg.t("engine.bypass_title"), cfg.t("engine.bypass_body", labels=labels),
                                  {"tag": "vigie_bypass", "level": "important"}, "bypassed", {"labels": labels}))
            if old == PENDING:
                out += self._cancel_all()
            if old == TRIGGERED and self.incident is not None:
                # The trigger time is over: back to armed, stop everything (incident_over: the HA layer).
                self._incident_ended()
                out += self._end_incident()
            if old in (PENDING, TRIGGERED):
                out += self._alert_off()
            return out

        if new == PENDING:
            opened = list(self.open_sensors)
            delay = float(self.delay or 0)  # just started (_tripped): 0 is an alarm at once
            others = [e for e in opened if e in cfg.other_contacts]
            mains = [e for e in opened if e in cfg.main_doors]
            labels = [self._sensor_label(e) for e in opened]
            # The house's countdown takes over from a garden watch (its timers only run while armed): ended
            # here as at the trigger, spots left on.
            out = [*self._end_garden(), *self._alert_on(self._new_id(self.clock()))]  # the cameras first
            if self._away():
                first = opened[0] if opened else None
                if first and self._no_door(first):
                    zone = zone_of(cfg, first) or ""
                    out.append(self._countdown_notify(labels, delay, night=False,
                                                      no_door=cfg.zones[zone].name if zone in cfg.zones else zone))
                    return out + cfg.say("no_door", list(cfg.speakers), seconds_left=int(delay))
                presence = bool(first and first.startswith(PRESENCE_PREFIX))
                out.append(self._countdown_notify(labels, delay, night=False, presence=presence))
                # A main door (or a presence while one is open, bypassed or none is configured): the welcome.
                out += self._entry_courtesy(delay)
                return out
            out.append(self._countdown_notify(labels, delay, night=self._night()))
            if self._night() and (mains or others):
                label = cfg.label((mains or others)[0])
                out += cfg.say("home_door" if self._awake() else "night_door", [self._home_zone()], label=label)
            return out

        if new == TRIGGERED:
            out = [ClearNotification(COUNTDOWN_TAG)] if old == PENDING else []
            out += self._cancel_all() + self._end_garden()
            if self.incident is None:
                out += self._begin_incident()
            return out

        if new == DISARMED:
            was_alert = old in (PENDING, TRIGGERED)
            mode_away = self._away()
            over = self.disarm_how == "over"  # nobody disarmed: a home_alarm's trigger time is over (_delay_over)
            if over:
                self._incident_ended()
                self.group_incident, self.group_started = None, False  # nothing told: nobody turned it off
            self.bypassed = []
            self.incident = None
            self.sirens_on, self.sirens_reason = False, "alarm_over" if over else "disarmed"
            self.pc_missed = {}
            self.came_home = False
            self.monitored = set()
            self.lost = set()
            self.restarting = set()
            self.sirens_monitored = set()
            self.sirens_lost = set()
            self.contacts_lost = set()
            out = [SirensOff(), *self._alert_off(), *self._visit_stop_record(), *self._cancel_all(),
                   *self._cancel_incident(), *self._end_garden(),
                   *[CancelTimer(LOST_PREFIX + r) for r in self.cfg.cameras],
                   *[CancelTimer(SIREN_LOST_PREFIX + k) for k in self.cfg.sirens], CancelTimer(T_INTERNET),
                   *([CancelTimer(T_OFFLINE)] if self._offline_timed else []), CancelTimer(T_CONTACTS_LOST)]
            if was_alert and mode_away:
                out += cfg.say("disarmed", [cfg.entry.zone], who=self.changed_by or "")
            if (was_alert or mode_away) and not over:  # from away or vacation: who and how (after a countdown: in its place)
                out.append(self._disarmed_notify(was_alert))
            out += self._group_disarmed()
            return out

        return out

    def _incident_ended(self) -> None:
        """The incident ends by itself: what the HA layer tells of it (incident_over)."""
        self.last_incident = {"id": self.incident, "minutes": round((self.clock() - self.incident_started) / 60),
                              "zones": sorted({*self.human_notified, *self.alert_rooms})}

    def _disarmed_notify(self, was_alert: bool) -> Notify:
        cfg = self.cfg
        who = self.changed_by if self.changed_by and self.changed_by != "Vigie" else ""
        how_key = f"engine.how_{self.disarm_how}"
        how = cfg.t(how_key) if self.disarm_how and how_key in CATALOGUE["en"] else ""
        how_txt = f" ({how})" if how and how.lower() not in who.lower() else ""
        body = cfg.t("engine.disarmed_by", who=who, how=how_txt) if who else (
            cfg.t("engine.disarmed_how", how=how_txt) if how_txt else cfg.t("engine.disarmed_body"))
        data = {"tag": COUNTDOWN_TAG, "timeout": 60, "level": "important"} if was_alert else {"tag": "vigie_disarmed", "level": "info"}
        return Notify(cfg.t("engine.disarmed_title"), body, data, "disarmed", {"who": who, "how": how})

    def contact_was(self, entity: str, old: Optional[str]) -> Optional[str]:
        """A contact's state before a change: `old`, or its last known one when it was unavailable or unknown."""
        return old if old in ("on", "off") else self.contact_known.get(entity, old)

    def contact_changed(self, entity: str, old: Optional[str], new: Optional[str]) -> list[Command]:
        """A contact changed: kept for auto-bypass; closed, no longer bypassed (watched as any other from
        then on); opened, a human sign while the alarm goes off, and an alarm sensor (`_tripped`). One back from unavailable is compared with its last known state: closed
        then, open now, it was opened meanwhile; open before too (a Zigbee restart), nothing new."""
        old = self.contact_was(entity, old)
        link = self._contact_link(entity, new)
        if new in ("on", "off"):
            self.contact_known[entity] = new
        if new == "on":
            self.contacts_on.add(entity)
        elif new == "off":
            self.contacts_on.discard(entity)
            if entity in self.bypassed:
                self.bypassed = [e for e in self.bypassed if e != entity]
        if old != new and new in ("on", "off") and (entity in self.cfg.main_doors or entity in self.cfg.other_contacts):
            self._visit_activity()
        if not (old == "off" and new == "on"):
            return link
        out: list[Command] = link
        self.offline_alarm = False  # someone opened something: the detections are believed again
        if self.state == TRIGGERED:
            out += self.sign(self.cfg.t("engine.sign_open", label=self.cfg.label(entity)), kind="contact",
                             zone=zone_of(self.cfg, entity), entity=entity)
        return out + self._tripped(entity)

    def timer_fired(self, name: str) -> list[Command]:
        """A timer of StartTimer ran out. The incident's own timers only act while the alarm goes off."""
        if name.startswith(LOST_PREFIX):
            return self._gone("camera", name[len(LOST_PREFIX):])
        if name.startswith(SIREN_LOST_PREFIX):
            return self._gone("siren", name[len(SIREN_LOST_PREFIX):])
        if name.startswith(T_WARNING_PREFIX):
            return self._t_entry_warning(name)
        if name.startswith(T_RECHECK_PREFIX):
            return self._t_recheck(name)
        if name.startswith(T_HELD_PREFIX):
            return self._t_held(name)
        if name.startswith(T_ARMING_PREFIX):
            return self._t_arming_warning(name)
        handler = self._timers.get(name)
        if handler is not None:
            return handler(name)
        handler = self._incident_timers.get(name)
        if handler is not None and self.state == TRIGGERED and self.incident is not None:
            return handler(name)
        return []

    @property
    def _timers(self) -> dict[str, Callable[[str], list[Command]]]:
        return {T_EXIT: self._delay_over, T_ENTRY: self._delay_over, T_TRIGGER_END: self._delay_over,
                T_GARDEN: self._t_garden, T_GARDEN_WARN: self._t_garden_warn,
                T_GROUP_START: lambda _n: self._group_started(), T_SUMMARY: self._t_summary,
                T_LEAVE: lambda _n: self._left(), T_INTERNET: self._t_internet,
                T_OFFLINE: lambda _n: self._offline_look(),
                T_CONTACTS_LOST: self._t_contacts_lost}

    @property
    def _incident_timers(self) -> dict[str, Callable[[str], list[Command]]]:
        return {T_MESSAGE: self._t_message, T_NIGHT_STOP: self._t_night_stop,
                T_CHECK: lambda _n: self._check_round(), T_TICK: self._t_tick}

    def _t_entry_warning(self, name: str) -> list[Command]:
        cfg = self.cfg
        i = int(name[len(T_WARNING_PREFIX):]) if name[len(T_WARNING_PREFIX):].isdigit() else 0
        warning = cfg.spoken("entry_warning")
        if self._counting() and self._away() and warning.enabled and 1 <= i <= len(warning.before):
            w = warning.before[i - 1]
            text = cfg.timing_message("entry_warning", w, w.before)
            return [*cfg.say("entry_warning", [cfg.entry.zone], text=text), *[Chime(k) for k in cfg.entry_sirens()]]
        return []

    def _t_arming_warning(self, name: str) -> list[Command]:
        cfg = self.cfg
        i = int(name[len(T_ARMING_PREFIX):]) if name[len(T_ARMING_PREFIX):].isdigit() else 0
        arming = cfg.spoken("arming")
        if self.state == ARMING and arming.enabled and 1 <= i <= len(arming.before):
            t = arming.before[i - 1]
            return cfg.say("arming", [cfg.entry.zone], text=cfg.timing_message("arming", t, t.before))
        return []

    def _arming_messages(self, old: str, new: str) -> list[Command]:
        """What is said as the house arms: the exit delay (`arming`, again at its `before`), the contacts left
        open (`open_at_arming`: in the entry zone, at night in the night zone), then `armed` / `night_armed`."""
        cfg = self.cfg
        out: list[Command] = []
        arming = cfg.spoken("arming")
        if old == ARMING and new != ARMING:
            out += [CancelTimer(f"{T_ARMING_PREFIX}{i}") for i in range(1, len(arming.before) + 1)]
        if new == ARMING and old == DISARMED:
            delay = float(self.delay or cfg.alarm.exit.get(self.arm_mode or "", 0))  # a rehearsal has no delay running
            out += cfg.say("arming", [cfg.entry.zone], seconds_left=int(delay), minutes_left=round(delay / 60))
            opened = [e for e in sorted(self.contacts_on) if e in cfg.main_doors or e in cfg.other_contacts]
            if opened:
                out += cfg.say("open_at_arming", [cfg.entry.zone], labels=", ".join(cfg.label(e) for e in opened))
            for i, t in enumerate(arming.before if arming.enabled else (), 1):  # those that fit in this delay
                if delay - t.before > 0:
                    out.append(StartTimer(f"{T_ARMING_PREFIX}{i}", delay - t.before))
        elif new in ARMED_STATES and old in (DISARMED, ARMING):
            night = new == ARMED_NIGHT
            zone = cfg.night.zone if night else cfg.entry.zone
            if old == DISARMED and self.bypassed:  # armed at once: what is open was not said yet
                out += cfg.say("open_at_arming", [zone], labels=", ".join(cfg.label(e) for e in self.bypassed))
            out += cfg.say("night_armed" if night else "armed", [zone])
        return out

    def _person_seen_message(self, rooms: Any) -> list[Command]:
        """The alarm going off while away: someone seen in a zone for the first time is said there, on every
        speaker, instead of the next intrusion message."""
        cfg = self.cfg
        new = [r for r in rooms if r not in self.zones_spoken]
        if not new or self.state != TRIGGERED or self.incident_night or self.home_alarm:
            return []
        self.zones_spoken.update(new)
        said = cfg.say("person_seen", list(cfg.speakers),
                       zone=", ".join(cfg.zones[r].name if r in cfg.zones else r for r in new))
        return [*said, StartTimer(T_MESSAGE, cfg.triggered.message_every)] if said else []

    def _t_garden(self, _name: str) -> list[Command]:
        cfg = self.cfg
        if self.garden_first is None or self.state not in ARMED_STATES:
            return []
        now = self.clock()
        if not cfg.llm or self.offline():  # no garden check: the camera's detections are the sightings
            if now - self.garden_last >= cfg.garden.end_after:
                return self.garden_result(False)
            if self.offline() and cfg.check_mode(cfg.garden.zone or "") != "trust":
                return [StartTimer(T_GARDEN, cfg.garden.check_every)]  # the warning only: the model would have to confirm
            return [StartTimer(T_GARDEN, cfg.garden.check_every), *self._garden_escalate(now)]
        return [CheckGarden(), StartTimer(T_GARDEN, cfg.garden.check_every), *self._garden_escalate(now)]

    def _t_garden_warn(self, _name: str) -> list[Command]:
        if (self.garden_first is not None and self.state in ARMED_STATES
                and self.clock() - self.garden_last < self.cfg.garden.end_after):
            return self._garden_warning()
        return []

    def _t_summary(self, _name: str) -> list[Command]:
        if self.state == TRIGGERED and self.incident is not None and self.capture is not None and self._summaries():
            return [Summarize(self.capture), StartTimer(T_SUMMARY, self.cfg.summary.every)]
        return []

    def _t_internet(self, _name: str) -> list[Command]:
        cfg = self.cfg
        if self.internet_up:
            return []
        self.internet_reported = True
        return [RecordEvent({"kind": "tamper", "event": "internet_lost", "alarm": self.state}),
                *self._emit("tamper", {"what": "internet", "key": None, "lost": True}),
                Notify(cfg.t("engine.internet_title"), self._internet_body(),
                       {"tag": "vigie_internet"}, "internet_lost", {"seconds": cfg.tamper.internet_lost_after}),
                *self.sign(cfg.t("engine.sign_internet"), strong=True, kind="tamper"),
                *self._offline_look()]  # what was detected just before it was known to be down

    def _internet_body(self) -> str:
        """With a second link (offline.ping), what is known is that the main one is down; the other may be about to answer."""
        t, s = self.cfg.t, self.cfg.tamper.internet_lost_after
        if not self.cfg.offline.ping:
            return t("engine.internet_body", s=s)
        return t("engine.internet_body_backup" if self.online() else "engine.internet_body_main", s=s)

    def _t_message(self, _name: str) -> list[Command]:
        if self.incident_night:
            return []
        return [*self._intrusion_messages(), StartTimer(T_MESSAGE, self.cfg.triggered.message_every)]

    def _t_night_stop(self, _name: str) -> list[Command]:
        if self.incident_night and self.sirens_on:
            self.sirens_on, self.sirens_reason = False, "night_timer"
            return [SirensOff()]
        return []

    def _t_tick(self, _name: str) -> list[Command]:
        cfg, now = self.cfg, self.clock()
        out: list[Command] = [StartTimer(T_TICK, SIREN_TICK)]
        if self.incident_night:
            return out
        if self.sirens_on and not self._sustained(now):
            self.sirens_on, self.sirens_reason = False, "sustain_over"
            out.insert(0, SirensOff())
            out.insert(1, Notify(cfg.t("engine.sirens_stopped_title"),
                                 cfg.t("engine.sirens_stopped_body", minutes=cfg.triggered.sustain // 60),
                                 {"tag": "vigie_sustain"}, "sirens_stopped", {"minutes": cfg.triggered.sustain // 60}))
        elif self.sirens_on and now - self.sirens_sent_at >= cfg.triggered.siren_refresh:
            out = [*self._sirens_on(now), *out]
        return out
