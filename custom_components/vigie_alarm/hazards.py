"""Vigie runtime: fire, leaks and the house's own hazards. Mixed into Vigie.

core/hazards.py decides (`Hazards`); this feeds it the detectors' states and carries its commands out, apart from the
alarm's (`Vigie.handle`): none of the alarm's filters applies (a visit, a test alarm, which a real
hazard ends), only the sounds switch, for the sirens and the chats.

What it shares with the alarm, neither one ending the other's:
- the sirens: they sound while either wants them (`_sirens_off`, asked inside the sirens' lock); a hazard's pause for
  its message leaves an intrusion's sirens on;
- the capture: a hazard's has its own slot and its own Drive folder (capture.py's `incident_captures`);
- the cameras' privacy: every camera that watches when the alarm goes off (`privacy.watch_during`) is opened, and kept
  open whatever the alarm does (`apply_privacy`). At the end, those it opened (`_hazard_opened`) or kept open are closed
  if they should be private then; the others are left alone."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any, Optional

from homeassistant.core import Event, EventStateChangedData, callback
from homeassistant.helpers.event import async_call_later, async_track_state_change_event

from .base import VigieBase
from .const import COMMAND_TIMEOUT
from .core import FULL_AWAY, ChatPost, Command, HazardRecord, HazardSirens, Notify, Operate, RecordEvent, Say, StartTimer, CancelTimer
from .core.hazards import hazard_situation
from .core.privacy import watches
from .util import media_url

_LOGGER = logging.getLogger(__package__)

SERVICES = {"off": "turn_off", "on": "turn_on", "closed": "close_valve", "open": "open_valve"}  # shut_off's `to`


class HazardsMixin(VigieBase):
    """Fire, leaks: detectors -> core/hazards.py -> its commands."""

    _hazard_lock: asyncio.Lock
    _hazard_session: Optional[str]
    _hazard_muted: Optional[str]

    # ------------------------------------------------------------------ in
    def hazard_now(self) -> str:
        e = self.engine
        return hazard_situation(e.state, e.arm_mode, self.quiet.visit, e.person_state if self.cfg.resident_entities else None)

    def state_of(self, entity: str) -> Optional[str]:
        st = self.hass.states.get(entity)
        return st.state if st is not None else None

    def name_of(self, entity: str) -> str:
        st = self.hass.states.get(entity)
        return str(st.attributes.get("friendly_name") or entity) if st is not None else entity

    def _start_hazards(self) -> None:
        """The detectors and what is shut off, listened to from now on."""
        if self.hazards.record is not None:  # one a restart cut: what its detectors did meanwhile goes to its session
            self._hazard_session = self.sessions.open_hazard(self.hazards.record, self.hazards.started)["id"]
        if self.hazards.detectors:
            self._unsubs.append(async_track_state_change_event(self.hass, list(self.hazards.detectors), self._on_detector))
        shut = sorted({x.entity for h in self.cfg.hazards.values() for x in h.shut_off})
        if shut:
            @callback
            def _shut(_event: Event[EventStateChangedData]) -> None:
                if self.hazards.shuts:
                    self.hazard_run(self.hazards.step())

            self._unsubs.append(async_track_state_change_event(self.hass, shut, _shut))

    def resume_hazards(self) -> None:
        """Once HA runs: each detector as it is now, then the hazard a restart cut."""
        for entity in self.hazards.detectors:
            self._detector(entity, self.state_of(entity))
        if self.hazards.record is None:  # its detector or hazard left the configuration: nothing would end its session
            self.sessions.close_hazard()
            self._hazard_privacy_over()
        self.hazard_run(self.hazards.resume())

    @callback
    def _on_detector(self, event: Event[EventStateChangedData]) -> None:
        new = event.data.get("new_state")
        self._detector(event.data["entity_id"], new.state if new is not None else None)

    def _detector(self, entity: str, state: Optional[str]) -> None:
        if self.drill is not None and state == "on" and self.hazards.known.get(entity) != "on":
            self._drill_abort(f"{self.hazards.detectors[entity].hazard} detected")  # first: the house's real situation counts
        before = self.hazards.known.get(entity)
        self.hazard_run(self.hazards.detector(entity, state))
        if self.hazards.known.get(entity) != before:
            self._save(1)  # known at the next start: one gone off meanwhile is told from one that was on already

    def hazard_seen(self, by: str = "") -> None:
        """Someone has seen it (the notification's or the card's button, a disarm with a code)."""
        self.hazard_run(self.hazards.seen(by))

    # ------------------------------------------------------------------ out
    @callback
    def hazard_run(self, cmds: list[Command]) -> None:
        """The hazards' commands: the timers and the events now, the rest in the background, in order."""
        rest = []
        for c in cmds:
            if isinstance(c, (StartTimer, CancelTimer)):
                self._cancel(c.name)
                if isinstance(c, StartTimer):
                    self._timers[c.name] = async_call_later(self.hass, c.seconds, self._hazard_timer(c.name))
            else:
                rest.append(c)
        events, self.hazards.events = self.hazards.events, []
        if rest:
            self._spawn(self._hazard_do(rest), "hazard")
        for etype, data in events:
            self._emit(etype, data)
        if cmds:
            self._save(1)
        self.refresh()

    def _hazard_timer(self, name: str) -> Callable[[Any], None]:
        @callback
        def _fired(_now: Any) -> None:
            self._timers.pop(name, None)
            self.hazard_run(self.hazards.timer_fired(name))
        return _fired

    async def _hazard_do(self, cmds: list[Command]) -> None:
        async with self._hazard_lock:
            for c in cmds:
                sirens = isinstance(c, HazardSirens)  # bounded per siren (sirens.py), never cut short
                await self._safe(self._hazard_execute, c, timeout=None if sirens else COMMAND_TIMEOUT)

    async def _hazard_execute(self, c: Command) -> None:
        if isinstance(c, HazardRecord):
            await (self._hazard_start(c.folder) if c.folder else self._hazard_end())
        elif isinstance(c, RecordEvent):
            self.sessions.record_event(dict(c.event), session_id=self._hazard_session)
        elif isinstance(c, HazardSirens):
            await self._hazard_sirens(c.on)
        elif isinstance(c, Say):
            self._spawn(self._safe(self._execute if self.test_mode.voice else self._log_muted, c), "hazard message")
        elif isinstance(c, Operate):
            self._spawn(self._hazard_operate(c), "hazard shut off")
        elif isinstance(c, ChatPost):
            self._spawn(self._hazard_chats(c), "hazard chats")
        elif isinstance(c, Notify):
            data = dict(c.data)
            zone = data.pop("zone", None)
            picture = self._latest(zone) if zone in self.cfg.cameras else None
            if picture is not None:
                data["image"] = media_url(picture[0])
            await self._notify(c.title, c.message, data, c.kind, c.fields, targets=c.targets)

    async def _hazard_start(self, folder: str) -> None:
        self._hazard_session = self.sessions.open_hazard(folder, self.hazards.started)["id"]
        self._hazard_privacy()
        resumed = folder in self._incident_files
        await self.start_capture(folder, slot="hazard")
        if self.drive and self.cfg.drive.backfill and not resumed:
            self._spawn(self.upload_recent(folder, self.cfg.drive.backfill), "hazard backfill")

    async def _hazard_end(self) -> None:
        last = self.hazards.last or {}
        await self.stop_capture("hazard")
        self.sessions.close_hazard()
        self._hazard_session = None
        self._hazard_privacy_over()
        if not last:
            return
        t, url = self.cfg.t, self.drive.folder_url(last["folder"]) if self.drive is not None else ""
        await self._notify(t("hazards.over_title", hazard=last["name"]),
                           t("hazards.over_body_folder" if url else "hazards.over_body", label=last["label"], minutes=last["minutes"]),
                           {"tag": "vigie_hazard_over", "url": url or "/vigie_alarm"}, "hazard_over",
                           {"hazard": last["name"], "label": last["label"], "folder": url})

    async def _hazard_sirens(self, on: bool) -> None:
        h, e = self.hazards, self.engine
        if on and not self.sounds_on:
            if self._hazard_muted != h.record:  # once per hazard, not at each burst
                self._hazard_muted = h.record
                what = "the sirens (all), for a hazard"
                await self._log(f"🔇 muted, would have played: {what}", detail=False)
                await self._notify(self.cfg.t("journal.muted_title"), self.cfg.t("journal.muted", what=what),
                                   {"tag": "vigie_muted", "level": "low"}, "muted", {"what": what})
        elif on:
            await self.sirens.on(FULL_AWAY, wanted=lambda: h.sirens_on)
        else:
            await self.sirens.off(unless=lambda: h.sirens_on or (self._alarm_audible() and e.siren_group() == FULL_AWAY))
            if self._alarm_audible() and e.siren_group() != FULL_AWAY:  # the night alarm's own, among those just stopped
                await self.sirens.on(e.siren_group(), wanted=self._alarm_audible)

    def _alarm_audible(self) -> bool:
        """The alarm's own sirens sound now."""
        return self.engine.sirens_on and not self.quiet.visit and self.sounds_on and self.drill is None

    async def _hazard_operate(self, c: Operate) -> None:
        service = SERVICES[c.to]
        await self._log(f"🔧 {self.name_of(c.entity)}: {service}", detail=False)
        try:
            async with asyncio.timeout(COMMAND_TIMEOUT):
                await self.hass.services.async_call(c.entity.split(".", 1)[0], service, target={"entity_id": c.entity}, blocking=True)
        except Exception as err:  # noqa: BLE001 - asked again (shut_off.retry_every)
            _LOGGER.warning("vigie_alarm: %s of %s failed: %r", service, c.entity, err)
            await self._log(f"⚠️ {self.name_of(c.entity)}: {service} failed: {type(err).__name__} {err}".strip(), detail=False)

    async def _hazard_chats(self, c: ChatPost) -> None:
        """To each chat; in test mode, to the test chat only, as the alert groups' messages."""
        chats, text = c.chats, c.text
        if self.test_mode.on:
            test = self.cfg.whatsapp.test_chat
            await self._log(f"💬 hazard message held (test mode): {text}", detail=False)
            chats, text = ((test,) if test else ()), self.cfg.t("hazards.chat_held", text=text)
        sent = [await self._wa_send(chat, text) for chat in chats]
        if sent:
            await self._log(f"💬 hazard message to {sum(sent)}/{len(sent)} chats: {text}", detail=False)

    # ------------------------------------------------------------------ privacy
    def hazard_keeps_open(self, close: list[str]) -> list[str]:
        """Of the cameras about to go private, those that may: none a hazard is recording (closed at its end)."""
        if self.hazards.record is None:
            return close
        keep = {c.key for c in self.cfg.privacy if "triggered" in c.watch_during}
        self._hazard_opened.update(k for k in close if k in keep)
        return [k for k in close if k not in keep]

    def _hazard_privacy(self) -> None:
        """A hazard starts (or goes on after a restart): every camera that watches when the alarm goes off is opened."""
        cams = [c for c in self.cfg.privacy if c.auto and "triggered" in c.watch_during and self._privacy_now(c) is not False]
        self._hazard_opened.update(c.key for c in cams if self._privacy_now(c))
        self._request_privacy(cams, False, "hazard")

    def _hazard_privacy_over(self) -> None:
        """It is over: those opened or kept open for it go private again, unless they watch now anyway."""
        sit, opened = self.engine.watch_situation(), self._hazard_opened
        self._hazard_opened = set()
        cams = [c for c in self.cfg.privacy if c.key in opened
                and (not watches(c.watch_during, sit, True) if self.house_privacy else sit == "disarmed")]
        keep = self.duress_keeps_open([c.key for c in cams])  # those that may close
        self._request_privacy([c for c in cams if c.key in keep], True, "hazard over")
