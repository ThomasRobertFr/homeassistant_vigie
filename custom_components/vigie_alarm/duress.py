"""Vigie runtime: a silent call for help (a duress code, `vigie_alarm.duress`). Mixed into Vigie.

core/duress.py decides (`Duress`); this carries its commands out, apart from the alarm's (`Vigie.handle`): none of the
filters applies, sounds off included (nothing sounds, and a call for help is never a false alarm to hold back).

What would give it away, and what is done about it:
- the alarm's entity, the keypad, Google: nothing to hide, the alarm really does what was asked;
- the journal and the logbook: `_log` drops the lines that name its recording (`Duress.hides`), and it has no session;
- the public event goes on the bus only: not to `event.vigie`, nor to the panel's list (`_duress_event`);
- the cameras: those that watch when it starts go on watching (`duress_keeps_open`); a private one opens only with
  `duress.open_cameras`, since it is seen moving;
- a failure of Drive or WhatsApp: no notification and no journal line when it is about its files or messages
  (`duress_quiet`, `Duress.hides`, `_wa_send`'s `hidden`);
- the WhatsApp alert groups are not told "disarmed" meanwhile (`Vigie._handle`): it would read as all is well."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any, Optional

from homeassistant.core import callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util.location import distance

from .base import VigieBase
from .const import EVENT_PUBLIC
from .core import CancelTimer, ChatPost, Notify, StartTimer
from .core.const import INCIDENT_PREFIX
from .core.duress import DuressClear, DuressRecord, surely_out
from .core.events import event_payload
from .core.presence import is_present
from .core.privacy import watches
from .util import media_url

CHAT_TRIES = (0, 20, 60)  # s before each try of a chat's message
PICTURES = 6  # at most in a chat's message


class DuressMixin(VigieBase):
    """Help asked for silently -> core/duress.py -> its commands."""

    _duress_opened: set[str]

    # ------------------------------------------------------------------ in
    @callback
    def duress_start(self, who: str = "", reason: str = "") -> bool:
        """Help is asked for, by a duress code (`who`) or the service (`reason`). Before what the code asks: the
        cameras must not go private first. False: nobody to tell (`duress.to`)."""
        if not self.cfg.duress.to:
            return False
        if self.drill is not None:  # its reason goes to the journal
            self._drill_abort("the alarm was used")
        running = self.engine.capture or ""  # the alarm's incident goes on in the same folder
        was = self.duress.asked
        cmds = self.duress.start(who, reason, running if running.startswith(INCIDENT_PREFIX) else "")
        self._duress_run(cmds)
        if self.duress.asked != was:
            self._duress_event({"on": True, "by": who or None, "reason": reason or None})
        return True

    @callback
    def duress_stop(self) -> None:
        self._duress_run(self.duress.stop())

    async def duress_handled(self, action: str, user_id: Optional[str]) -> None:
        """"I'm on it" pressed: by the Home Assistant user of that phone."""
        user = await self.hass.auth.async_get_user(user_id) if user_id else None
        self._duress_run(self.duress.handled(action, (user.name if user is not None else None) or ""))

    def duress_quiet(self) -> bool:
        """Help is asked for, or its files still wait for Drive: what Drive answers isn't journalled."""
        return self.duress.record is not None or any(self.duress.hides(f) for f in (*self._held, *self._late_reports))

    def duress_test(self) -> None:
        self._duress_run(self.duress.test())

    def resume_duress(self) -> None:
        """Once HA runs: the one a restart cut."""
        self._duress_run(self.duress.resume())

    # ------------------------------------------------------------------ out
    @callback
    def _duress_run(self, cmds: list[Any]) -> None:
        for c in cmds:
            if isinstance(c, (StartTimer, CancelTimer)):
                self._cancel(c.name)
                if isinstance(c, StartTimer):
                    self._timers[c.name] = async_call_later(self.hass, c.seconds, self._duress_timer(c.name))
            elif isinstance(c, DuressRecord):
                if c.folder:
                    self._duress_cameras()
                    self._spawn(self._duress_record(c.folder), "capture start")
                else:
                    self._duress_over()
            elif isinstance(c, DuressClear):
                self._spawn(self._duress_clear(c.target), "notification")
            elif isinstance(c, Notify):
                pictures = self._duress_pictures() if c.data.get("actions") else []  # the call itself
                data = {**c.data, **({"image": media_url(pictures[0][0])} if pictures else {})}
                self._spawn(self._notify(c.title, c.message, data, targets=c.targets), "notification")
            elif isinstance(c, ChatPost):
                for chat in c.chats:
                    self._spawn(self._duress_chat(chat, c.text, pictures=c.pictures), "WhatsApp post")
        if cmds:
            self._save(1)

    def _duress_timer(self, name: str) -> Callable[[Any], None]:
        @callback
        def _fired(_now: Any) -> None:
            self._timers.pop(name, None)
            self._duress_run(self.duress.step())
        return _fired

    def _duress_event(self, data: dict) -> None:
        """The public event, on the bus only."""
        self.hass.bus.async_fire(EVENT_PUBLIC, event_payload("duress", data, self.event_context()))

    def _duress_pictures(self) -> list[tuple[str, str]]:
        """The cameras' pictures of now, the entry's first: (path, its zone's name)."""
        rooms = sorted(self.cfg.cameras, key=lambda r: r != self.cfg.entry.zone)
        got = [(p[0], self.cfg.zones[r].name) for r in rooms if not self._private(r) and (p := self._latest(r)) is not None]
        return got[:PICTURES]

    async def _duress_clear(self, target: str) -> None:
        domain, name = target.split(".", 1)
        for tag in ("vigie_duress", "vigie_duress_handled"):
            await self.hass.services.async_call(domain, name, {"title": "", "message": "clear_notification", "data": {"tag": tag}},
                                                blocking=False)

    def duress_out(self) -> set[str]:
        """The residents who are surely out, by name."""
        out, now, home = set(), time.time(), self.hass.config
        for r in self.cfg.residents:
            if not r.presence:
                continue
            [entity] = r.presence
            st = self.hass.states.get(entity)
            if st is None:
                continue
            lat, lon = st.attributes.get("latitude"), st.attributes.get("longitude")
            far = distance(home.latitude, home.longitude, lat, lon) if lat is not None and lon is not None else None
            if surely_out(is_present(st.state), self.resident_left.get(entity), now, far):
                out.add(r.name)
        return out

    @callback
    def duress_residents(self) -> None:
        """A resident's state changed."""
        self._duress_run(self.duress.back())

    async def _duress_chat(self, chat: str, text: str, pictures: bool) -> None:
        for pause in CHAT_TRIES:
            await asyncio.sleep(pause)
            if await self._wa_send(chat, text, tuple(self._duress_pictures()) if pictures else (), hidden=True):
                return

    async def _duress_record(self, folder: str) -> None:
        resumed = folder in self._incident_files or folder == self.engine.capture
        await self.start_capture(folder, slot="duress")
        if self.drive and self.cfg.drive.backfill and not resumed:
            self._spawn(self.upload_recent(folder, self.cfg.drive.backfill), "past-hour upload")

    def _duress_over(self) -> None:
        self._spawn(self.stop_capture("duress"), "capture stop")
        opened, self._duress_opened = self._duress_opened, set()
        close = self.hazard_keeps_open([r for r in sorted(opened) if self._may_close(r)])
        self._request_privacy([c for c in self.cfg.privacy if c.key in close], True, "")
        self._duress_event({"on": False, "by": None, "reason": None})

    # ------------------------------------------------------------------ privacy
    def _may_close(self, room: str) -> bool:
        """This camera should be private now."""
        c = next((c for c in self.cfg.privacy if c.key == room), None)
        sit = self.engine.watch_situation()
        return c is not None and (not watches(c.watch_during, sit, True) if self.house_privacy else sit == "disarmed")

    def _duress_cameras(self) -> None:
        """The private cameras that watch when the alarm goes off, opened if the configuration says so."""
        if not self.cfg.duress.open_cameras:
            return
        cams = [c for c in self.cfg.privacy if c.auto and "triggered" in c.watch_during and self._privacy_now(c)]
        self._duress_opened.update(c.key for c in cams)
        self._request_privacy(cams, False, "")

    def duress_keeps_open(self, close: list[str]) -> list[str]:
        """Of the cameras about to go private, those that may: none while help is asked for (closed at its end)."""
        if self.duress.record is None:
            return close
        self._duress_opened.update(close)
        return []
