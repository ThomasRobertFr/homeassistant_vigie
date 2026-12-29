"""Vigie runtime: session-based journal, the zone timelines (camera events, doors, area events) and Store
persistence.

- Events are grouped by arm session (disarmed -> arming / armed -> disarmed; a visit is a session of its
  own), kept `retention.keep` after their end, up to 5000 events each (traces dropped first).
  Outside-session actions (manual checks, tests, privacy) go to `system_events`.
- Vigie's actions are also written to the logbook under "Vigie" (the public events are bus.py's).
- Camera events, in sessions and in each camera's `history`, get one of six statuses (core/sessions.py):
  human, likely_human, possible_human, pet, false_positive, trace (an evidence capture, where the LLM was
  skipped, is a trace). They keep the trigger (`why`), images, models, verdicts and call ids.
- Area events (core/area.py): the journal's events placed on a zone's timeline (tampering, the garden
  watch, Vigie's own actions with `rooms`), resolved when recorded and rebuilt from the journal at
  startup.
- The Store (`.storage/vigie_alarm.journal`) holds all of it, with the flags, the cloud stats and the incident
  in progress. It is written at most 10 s after a change (1 s for the incident, test mode and a
  visit), however busy Vigie is: HA's own delayed save keeps postponing while changes keep coming, which
  during an alarm would mean nothing on disk until it was over. HA's final write covers a clean stop.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Optional, Sequence

from homeassistant.core import callback
from homeassistant.helpers.event import async_call_later

from .base import VigieBase
from .const import (
    HISTORY_SIZE,
    LLM_CALLS_SIZE,
    LOGBOOK_NAME,
)
from .core.moving import LAYOUT, follow_root
from .core import (
    is_recording,
    QUIET_MODES,
    QUIET_VISIT,
    Quiet,
    ACTION_VISIT_ALARM,
    ARMED_STATES,
    ARMING,
    DETECTION_MATCH,
    DISARMED,
    PENDING,
    SirensOff,
    SirensOn,
    TestMode,
    TRIGGERED,
    UNKNOWN_STATES,
    area_entry,
    area_rooms,
    classify_camera_event,
    close_interrupted,
    visit_can_start,
    visit_start_times,
)

_LOGGER = logging.getLogger(__package__)

NOISE_WORDS = {"none": "nothing sounds", "voice": "the sirens are muted", "quiet": "the cameras' alarm sound is the quiet one"}


class JournalMixin(VigieBase):
    """Sessions, the zone timelines and Store persistence. Mixed into Vigie (vigie.py)."""

    # ------------------------------------------------------------------ primitives
    async def _log(self, message: str, *, detail: bool = True, action: str | None = None,
                   rooms: Sequence[str | None] | None = None) -> None:
        """Journal (and logbook) one of Vigie's actions. `rooms`: the zones it acted on (privacy, lights, sirens,
        chimes): it goes on their timelines too, except a privacy move (`action` "privacy", core/area.py)."""
        if self.duress.hides(message):
            return
        _LOGGER.info("vigie_alarm: %s", message)
        ev: dict[str, Any] = {"kind": "action", "msg": message, "detail": detail}
        if action:
            ev["action"] = action
        if rooms:
            ev["rooms"] = [r for r in rooms if r]
        self.sessions.record_event(ev)
        self._save()
        try:  # callers log before they act: this never raises (no logbook, one not loaded yet)
            await self.hass.services.async_call("logbook", "log", {"name": LOGBOOK_NAME, "message": message})
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("vigie_alarm: not in the logbook: %s", err)

    async def _follow_root(self, data: dict) -> None:
        """The picture folder, or its layout, changed since this journal was written: Vigie's files and its paths go to the new one
        (core/moving.py). Never raises: the alarm starts whatever happens to its pictures."""
        old, new = data.get("root"), self.cfg.storage.root
        if not data or (old == new and data.get("layout") == LAYOUT):
            return
        old = old if isinstance(old, str) else new  # from before the Store said it
        try:
            n, left = await self.hass.async_add_executor_job(follow_root, data, old, new)
        except Exception as err:  # noqa: BLE001
            _LOGGER.exception("vigie_alarm: %s not moved to %s", old, new)
            n, left = 0, f"{type(err).__name__} {err}"
        if left and left != "disk":
            self._journal_root, self._journal_layout = old, 0  # the next start goes on
        self._moved_note = (f"📁 the pictures stay in {old}, on another disk than {new}: still shown, no longer deleted by Vigie" if left == "disk"
                            else f"⚠️ some of the pictures not moved from {old} to {new} ({left}): tried again at the next start" if left
                            else "" if not n else f"📁 pictures moved from {old} to {new}" if old != new
                            else f"📁 {n} pictures put in {new}/events")

    async def load_journal(self) -> None:
        data = await self._store.async_load() or {}
        await self._follow_root(data)
        saved_at = data.get("saved_at")
        self._last_alive = float(saved_at) if isinstance(saved_at, (int, float)) else None
        confirm = self.cfg.person_check.confirm
        self.sessions.load(data, confirm)
        if isinstance(data.get("llm_calls"), list):
            self.llm_calls.extend(data["llm_calls"][-LLM_CALLS_SIZE:])
        if isinstance(data.get("prompts"), dict):
            self.prompts.update(data["prompts"])
        for key in ("llm_stats", "uploads"):
            if isinstance(data.get(key), dict):
                getattr(self, key).update(data[key])
        if isinstance(data.get("house_privacy"), bool):
            self.house_privacy = data["house_privacy"]
        self.use_test_mode(TestMode.load(data.get("test_mode"), data.get("sounds_on")))
        logical = {c.key for c in self.cfg.privacy if c.logical}
        if isinstance(data.get("private_rooms"), list):
            self.private_rooms = {r for r in data["private_rooms"] if r in logical}
        self.quiet = Quiet.load(data.get("quiet"))
        if self.quiet.visit and (self.quiet.until is None or self.quiet.asked is None):  # saved without an end: it has one
            v, begun = self.cfg.visits, data.get("visit")
            begun = begun.get("started") if isinstance(begun, dict) else None
            self.quiet.asked, self.quiet.ceiling, self.quiet.until = visit_start_times(
                time.time(), time.time(), begun if isinstance(begun, (int, float)) else None, v.idle, v.max)
        self.events_feed.load(data.get("events"))
        self.engine.visitor = self.quiet.visit  # before any resume: a restart mid-visit stays a visit
        raw_visit = data.get("visit")
        self._saved_visit = (raw_visit if isinstance(raw_visit, dict) else {}) if self.quiet.visit else None
        # start() resumes its record (Engine.resume_visit)
        # The session's visit span agrees with the mode (a visit that ended while HA was down)
        started = (self._saved_visit or {}).get("started")
        self.sessions.set_visit(self.quiet.visit, now=started if isinstance(started, (int, float)) else None)
        wifi = data.get("visitor_wifi")
        wifi = wifi if isinstance(wifi, dict) else {}
        self.visitor_watch.owned = bool(wifi.get("owned")) and self.quiet.visit  # the Wi-Fi turned it on
        self.visitor_watch.blocked = bool(wifi.get("blocked"))
        if isinstance(data.get("wa_stats"), dict):
            self.wa_stats.update(data["wa_stats"])
        if isinstance(data.get("summary"), dict):
            self.last_summary = data["summary"]
        hazards = data.get("hazards")
        self.hazards.restore(hazards)
        if isinstance(hazards, dict):  # closed again at the end of the one the restart cut (hazards.resume_hazards)
            self._hazard_opened = {str(r) for r in hazards.get("opened") or () if r in self.cfg.cameras}
        duress = data.get("duress")
        self.duress.restore(duress)
        if isinstance(duress, dict):
            self._duress_opened = {str(r) for r in duress.get("opened") or () if r in self.cfg.cameras}
        self._load_outage(data.get("outage"))
        self.sensor_life.load(data.get("sensor_life"))
        if isinstance(data.get("clips_known"), dict):
            self.clips_known = {str(r): str(p) for r, p in data["clips_known"].items()}
        self.weak_told = data["weak_told"] if isinstance(data.get("weak_told"), dict) else None
        if isinstance(data.get("siren_tests"), dict):
            self.siren_tests = {e: r for e, r in data["siren_tests"].items() if isinstance(r, dict)}
        self._drill_leftover = data.get("drill") if isinstance(data.get("drill"), dict) else None
        self._saved_alarm = data["alarm"] if isinstance(data.get("alarm"), dict) else None  # start() restores it
        saved = data.get("incident")
        self.engine.saved_incident = saved if isinstance(saved, dict) else None  # resumed if still triggered
        doors = data["doors"] if isinstance(data.get("doors"), dict) else {}
        for room, entries in doors.items():
            if room in self.door_events and isinstance(entries, list):
                self.door_events[room].extend(e for e in entries[-HISTORY_SIZE:] if isinstance(e, dict))
        for room, entries in (data.get("history") or {}).items():
            if room in self.history and isinstance(entries, list):
                for e in entries[-(self.history[room].maxlen or HISTORY_SIZE):]:
                    if isinstance(e, dict):
                        e = dict(e)
                        close_interrupted(e, confirm)
                        self.history[room].append(e)
        self._area_rebuild()

    # ------------------------------------------------------------------ area timelines
    def _area_record(self, ev: dict) -> None:
        """`SessionManager.on_record`: a journal event that happened in a zone -> its timeline (the zone the
        event recorded)."""
        try:
            rooms = area_rooms(ev, self.cfg.zones)
        except Exception:  # noqa: BLE001 - the journal must record it whatever happens here
            _LOGGER.exception("vigie_alarm: area of %s", ev.get("kind"))
            return
        for room in rooms:
            self.area_events[room].append(area_entry(ev, room))

    def _area_rebuild(self) -> None:
        """The area timelines from the journal (sessions and outside-session events), oldest first."""
        for entries in self.area_events.values():
            entries.clear()
        events = [e for s in self.sessions.sessions for e in s.get("events", ()) if isinstance(e, dict)]
        events += [e for e in self.sessions.system_events if isinstance(e, dict)]
        for ev in sorted(events, key=lambda e: float(e.get("t") or 0)):
            self._area_record(ev)

    def prune_journal(self, now: Optional[float] = None) -> int:
        """Drop what is older than retention.keep (the cameras' own recordings: retention.recordings). The
        number of entries dropped."""
        r = self.cfg.retention
        now = time.time() if now is None else now
        old, old_rec = now - r.keep, now - r.recordings
        n = self.sessions.prune(old)

        def gone(e: dict) -> bool:
            t = float(e.get("t") or 0)
            return t < old or (is_recording(e) and t < old_rec)

        for store in (self.history, self.door_events, self.area_events):
            for room, entries in store.items():
                keep = [e for e in entries if not gone(e)]
                if len(keep) != len(entries):
                    n += len(entries) - len(keep)
                    entries.clear()
                    entries.extend(keep)
        calls = [c for c in self.llm_calls if float(c.get("t") or now) >= old]
        if len(calls) != len(self.llm_calls):
            n += len(self.llm_calls) - len(calls)
            self.llm_calls.clear()
            self.llm_calls.extend(calls)
        if n:
            self._save()
        return n

    def _save(self, delay: float = 10) -> None:
        """On disk within `delay` s. Throttled, not debounced: HA's async_delay_save alone pushes the
        write back at every call, so during an alarm (a call every second or so: logs, uploads,
        images) nothing would reach the disk until it is over, the incident in progress included."""
        if self._saves_stopped:
            return
        when = time.monotonic() + delay
        if self._save_handle is not None:
            if self._save_at <= when:
                return  # a write is already due sooner
            self._save_handle()
        self._save_at = when
        self._save_handle = async_call_later(self.hass, delay, self._save_now)

    @callback
    def _save_now(self, _now: Any = None) -> None:
        self._save_handle = None
        if self._saves_stopped:
            return
        self._store.async_delay_save(self._data_to_save, 0)

    @callback
    def save_final(self) -> None:
        """HA stopping: hand the data to the Store, whose final write runs after the stop event."""
        if self._save_handle is not None:
            self._save_handle()
        self._save_now()

    async def async_flush(self) -> None:
        """Vigie unloaded (a reload): its journal on disk now, before the next Vigie loads it, and nothing of
        this one written after (a task still ending, a callback left over) over the next one's."""
        if self._save_handle is not None:
            self._save_handle()
            self._save_handle = None
        self._saves_stopped = True
        await self._store.async_save(self._data_to_save())  # also drops the Store's pending writes

    def _data_to_save(self) -> dict:
        calls = list(self.llm_calls)
        used = {c.get("prompt") for c in calls}
        for key in [k for k in self.prompts if k not in used]:  # prompts no kept call refers to
            del self.prompts[key]
        return {
            **self.sessions.dump(),
            "history": {r: list(h) for r, h in self.history.items()},
            "doors": {r: list(t) for r, t in self.door_events.items()},
            "llm_stats": self.llm_stats,
            "uploads": self.uploads,
            "llm_calls": calls,
            "prompts": dict(self.prompts),
            "test_mode": self.test_mode.dump(),
            "sounds_on": self.sounds_on,  # what 2.4.0 and before read: put back, they don't mute the sirens
            "house_privacy": self.house_privacy,
            "private_rooms": sorted(self.private_rooms),
            "quiet": self.quiet.dump(),
            "visit": self.engine.visit_state(),  # its record and times (Engine.resume_visit)
            "visitor_wifi": {"owned": self.visitor_watch.owned, "blocked": self.visitor_watch.blocked},
            "wa_stats": self.wa_stats,
            "summary": self.last_summary,
            "events": list(self.events_feed.recent),
            "incident": None if self.drill is not None else self.engine.incident_state(),  # a drill isn't resumed
            "drill": self.drill_state(),
            "hazards": {**self.hazards.dump(), "opened": sorted(self._hazard_opened)},  # fire, leaks (hazards.py)
            "duress": {**self.duress.dump(), "opened": sorted(self._duress_opened)},
            "alarm": self._alarm_to_save(),
            "sensor_life": self.sensor_life.dump(),  # the sensors' last signs of life (sensor_health.py)
            "clips_known": self.clips_known,  # the cameras' upload folders looked at whole once (recordings.py `_discover`)
            "weak_told": self.weak_told,
            "siren_tests": self.siren_tests,
            "outage": self._outage,  # the internet's, until it is told (outage.py)
            "root": self._journal_root,  # the picture folder of its paths, and how it is laid out (_follow_root)
            "layout": self._journal_layout,
            "saved_at": time.time(),  # a daily time passed since, while stopped, is caught up (core.missed)
        }

    def _alarm_to_save(self) -> dict:
        """The alarm's state for the next start. During a test alarm the house is disarmed (the engine's state
        is the test's)."""
        if self.drill is not None:
            return {"state": DISARMED, "changed_by": self.engine.changed_by}
        return self.engine.alarm_state()

    def use_test_mode(self, test: TestMode) -> None:
        self.test_mode = test
        self.sirens.loud = not test.on  # off, always loud

    async def set_test_mode(self, on: bool, noise: Optional[str] = None, source: str = "") -> None:
        """Test mode on or off, with its noise (None: as it was), from the panel or a switch: journalled, and what sounds
        now follows at once. Turned off, it ends a test alarm first: only possible in test mode."""
        new = TestMode(on, noise or self.test_mode.noise)
        if new == self.test_mode:
            return
        if not on and self.drill is not None:
            await self.drill_stop("test mode turned off")
        self.use_test_mode(new)
        self._save(1)
        await self._log((f"🧪 test mode on, {NOISE_WORDS[new.noise]}; the alert groups aren't told" if on
                         else "🔊 test mode off: everything sounds, the alert groups are told")
                        + (f" ({source})" if source else ""), detail=False)
        if not new.sirens:
            if self.engine.sirens_on or self.hazards.sirens_on:
                await self.handle([SirensOff()])
        else:
            if self.engine.sirens_on:
                await self.handle([SirensOn(self.engine.siren_group())])
            if self.hazards.sirens_on:
                await self._hazard_sirens(True)
        self.refresh()

    async def set_quiet(self, mode: str, until: Optional[float] = None, chat: str = "", *,
                        source: str = "", by_wifi: bool = False, exit_delay: bool = False) -> bool:
        """Off or a visit (`mode`, core.visit.QUIET_*; core.Engine's visits).

        `until` (epoch s): the end asked for; it ends later while there is activity, at most at its ceiling
        (core/visit.py). None: as long as there is activity. A visit going on, asked again: it takes the new end (its
        ceiling still counts from its start). `chat`: the WhatsApp chat that asked for it, which gets its reminder and end
        ("": nobody). `source`: who started or ended it, for the owner's notification. `by_wifi`: the
        visitors' devices' rule itself (household.py). `exit_delay`: a visit ending because the visitor leaves
        (their code, Google, WhatsApp 'fin'): the exit delay runs again before the house is armed.

        A visit only starts while the alarm is on (arming, armed, counting down or going off: core.visit_can_start):
        False when refused, else True. Asked for during a test alarm, it ends it first: the house is disarmed."""
        if mode not in QUIET_MODES:
            raise ValueError(f"unknown quiet mode {mode!r}")
        visit, was = mode == QUIET_VISIT, self.quiet.visit
        now = time.time()
        if visit and self.drill is not None:  # a visit to the test's alarm would leave the house armed after both
            self._drill_abort(f"visit requested{f' ({source})' if source else ''}")
        if visit and not was and not visit_can_start(self.engine.state, self.engine.unarmed_alarm):
            why = ("the alarm was set off while disarmed, only a resident stops it" if self.engine.unarmed_alarm
                   else f"the alarm is {self.engine.state or 'unknown'}, there is nothing to keep quiet")
            await self._log(f"🤫 visit refused{f' ({source})' if source else ''}: {why}", detail=False)
            return False
        asked = ceiling = None
        if visit:
            if was:
                self.engine.visit_last = max(self.engine.visit_last, now)  # asked again: someone is there
            v = self.cfg.visits
            asked, ceiling, until = visit_start_times(now, until if until is not None else now, self.engine.visit_started if was else None,
                                                      v.idle, v.max, here=self.visitor_watch.any_present)
        if visit == was and (not visit or (until, asked, ceiling) == (self.quiet.until, self.quiet.asked, self.quiet.ceiling)):
            return True
        started = self.engine.visit_started
        alarm_before = self.engine.state
        if visit:  # asked again: who started it stays
            self.quiet = Quiet(mode=mode, until=until, chat=chat, asked=asked, ceiling=ceiling,
                               source=(self.quiet.source if was else "") or source)
        else:
            self.quiet = Quiet()
        cmds: list = self.engine.set_visitor(visit, exit_delay=exit_delay)
        # A visit is a span of the arm session going on (core.incident_spans), with its record
        self.sessions.set_visit(visit, by=source, record=self.engine.visit_record)
        self._save(1)
        self._schedule_visit_end()
        self._visitors_mode_changed(by_wifi)
        try:  # the engine already changed: whatever happens to the words, its commands (the sirens off) run below
            await self._visit_told(visit, was, exit_delay, started, now, source)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("vigie_alarm: the visit's %s not announced", "start" if visit else "end")
        if visit and not was:
            self._emit("visit_started", {"source": source or None, "until": until,
                                         "stopped_alarm": alarm_before in (PENDING, TRIGGERED)})
        elif was and not visit:
            self._emit("visit_ended", {"reason": source or None, "exit_delay": exit_delay,
                                       "minutes": round((now - started) / 60) if started else None})
        self.refresh()
        if cmds:
            await self.handle(cmds)
        return True

    async def _visit_told(self, visit: bool, was: bool, exit_delay: bool, started: Optional[float], now: float, source: str) -> None:
        """A change of `set_quiet` in the journal, on the owner's phone and in the house."""
        asked, until, ceiling = self.quiet.asked, self.quiet.until, self.quiet.ceiling
        t = self.cfg.t
        if visit and was:
            await self._log(f"🤫 visit now ends {_until_txt(until)}"
                            + (f" at the earliest, at the latest {_until_txt(ceiling)}" if ceiling else ""),
                            detail=False)
        elif visit:
            await self._log("🤫 visit on" + (f" ({_until_txt(until)})" if until else "")
                            + f": the alarm stays armed and records it ({self.engine.visit_record or 'no capture'}), no countdown, "
                            "LLM check or alert; a person is notified at most once per room per minute", detail=False)
        else:
            await self._log("🤫 visit off" + (f" ({source})" if source else "") + (" — exit delay" if exit_delay else ""),
                            detail=False)
        if visit:
            end = self._visit_end_text(asked, until)
            await self._notify(t("journal.mode_title_visitor"),
                               t("journal.mode_body", end=end, source=f" ({source})" if source else "", what=t("journal.mode_what_visitor")),
                               {"tag": "vigie_visit", "actions": [{"action": ACTION_VISIT_ALARM, "title": t("journal.visit_not_expected")}]},
                               "visit_started", {"end": end, "source": source or ""})
        elif was:
            minutes = round((now - started) / 60) if started else None
            await self._notify(t("journal.visit_over_title"),
                               t("journal.visit_over", duration=_duration_txt(minutes),
                                 why=f" ({source})" if source else "",
                                 armed=t("journal.visit_over_exit" if self.engine.state == ARMING
                                         else "journal.visit_over_armed" if self.engine.state in ARMED_STATES
                                         else "journal.visit_over_disarmed")),
                               {"tag": "vigie_visit"}, "visit_over", {"duration": _duration_txt(minutes)})
        entry = [self.cfg.entry.zone]
        if visit and not was:
            self._visit_endings_done = set()  # a new visit: its end said again
            self._spawn(self._say_to_visitor(self.cfg.say("visit_start", entry, who=source or "")), "visit message")
        elif was and not visit and self.engine.state in (ARMING, *ARMED_STATES):
            self._spawn(self._say_to_visitor(self.cfg.say("visit_over", entry)), "visit message")

    def _visit_end_text(self, asked: Optional[float], until: Optional[float]) -> str:
        """The owner's 'until …' for a visit: as long as someone moves, or a time at the earliest."""
        t = self.cfg.t
        idle = round(self.cfg.visits.idle / 60)
        if asked is None or until is None or asked <= time.time() + 60:
            return t("journal.visit_until_activity", minutes=idle)
        return t("journal.visit_until_at_least", time=time.strftime('%H:%M', time.localtime(asked)), minutes=idle)

    def _history_add(self, room: str, entry: dict, *, record_session: bool = True) -> dict:
        """One camera event: detection (LLM/evidence/trusted) or check (alarm/garden)."""
        entry.setdefault("t", time.time())
        entry.setdefault("alarm", self.engine.state)
        entry.setdefault("room", room)
        entry.setdefault("kind", "camera")
        entry.setdefault("burglary", False)
        for key, empty in (("frames", []), ("hd", None), ("verdict", None), ("first", None)):
            entry.setdefault(key, empty)
        if not entry.get("pending") and "status" not in entry:
            entry["status"] = self._status(entry)
        if room in self.history:
            self.history[room].append(entry)
        if record_session:
            self.sessions.record_event(entry)
        self._save()
        self.refresh()
        return entry

    def _status(self, entry: dict) -> str:
        return classify_camera_event(entry.get("mode", ""), entry.get("verdict"), self.cfg.person_check.confirm,
                                     error=entry.get("error"), has_images=bool(entry.get("frames") or entry.get("hd")))

    def _history_finish(self, entry: dict) -> dict:
        """Finalize an in-flight camera event and update its session's summary counts."""
        entry["pending"] = False
        entry.setdefault("done", time.time())
        verdict = entry.get("verdict")
        entry["burglary"] = bool(verdict.get("burglary")) if isinstance(verdict, dict) else False
        entry["status"] = self._status(entry)
        self._history_changed(entry)
        return entry

    def _detection_lasted(self, room: str, sensor: str) -> None:
        """How long the sensor stayed on (`lasted`, s), on the event its detection made: what a sensor's `offline.on_for`
        is chosen from. Called when it turns off, and when the event is made (a short pulse is over before)."""
        since, lasted = self._sensor_on.get(sensor, (0.0, None))
        if lasted is None:
            return
        for entry in reversed(self.history.get(room, ())):
            if entry["t"] < since - 1:
                return
            if entry.get("sensor") == sensor and entry["t"] <= since + DETECTION_MATCH and "lasted" not in entry:
                entry["lasted"] = round(lasted, 1)
                self._history_changed(entry)
                return

    def _history_changed(self, entry: dict) -> None:
        """A camera event changed after it was added: its session's copy too (another object once loaded from the
        Store), the session's counts, the Store and the page."""
        session = self.sessions.get_session(entry.get("session_id"))
        for ev in (session or {}).get("events", ()):
            if ev is not entry and entry.get("id") and ev.get("id") == entry["id"]:
                ev.update(entry)
        self.sessions.recompute(entry.get("session_id"))
        self._save()
        self.refresh()

    def _on_session_alarm(
        self,
        old: str | None,
        new: str | None,
        attrs: dict,
        *,
        startup: bool = False,
        bypass_labels: list[str] | None = None,
    ) -> None:
        if new in (None, *UNKNOWN_STATES):
            return
        if startup and new == DISARMED:
            if self.sessions.close_stale():
                self._save(1)
            return
        open_map = attrs.get("open_labels") or {}
        open_labels = [open_map.get(e) or self.cfg.label(e) for e in (attrs.get("open_sensors") or ())]
        reason = self._last_trigger_reason if new == TRIGGERED else ""
        if new == TRIGGERED:
            self._last_trigger_reason = ""
        touched = self.sessions.on_alarm_state(
            old,
            new,
            attrs,
            bypass_labels=bypass_labels,
            open_labels=open_labels,
            trigger_reason=reason,
        )
        if touched is not None:
            if self.quiet.visit:  # a session opened during a visit (a restart): the visit goes on in it
                self.sessions.set_visit(True, record=self.engine.visit_record)
            self._save(1)


def _duration_txt(minutes: Optional[int]) -> str:
    if minutes is None:
        return "?"
    return f"{minutes // 60} h {minutes % 60:02d}" if minutes >= 60 else f"{minutes} min"


def _until_txt(until: Optional[float]) -> str:
    if until is None:
        return "when turned off"
    return "at " + time.strftime("%H:%M", time.localtime(until))
