"""Vigie runtime: manual tests: simulated events and test sounds."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .util import SIMULATED, media_url
from .base import VigieBase
from .core import ARMED_NIGHT, DISARMED, Command
from .core.const import GARDEN_SPEAKER
from .core.samples import WITH_PICTURE, notification_sample
from .core.service_options import ROOM_SCENARIOS, SIREN_SCENARIOS

from .sirens import BURST

_LOGGER = logging.getLogger(__package__)


class TestingMixin(VigieBase):
    """Manual tests: simulated events and test sounds. Mixed into Vigie (vigie.py)."""

    # ------------------------------------------------------------------ services
    async def simulate(self, scenario: str, room: Optional[str], entity: Optional[str]) -> None:
        """Inject an event into the engine, as if it had really happened. Only in test mode. What follows from it is marked 🧪
        on the phones (util.SIMULATED, kept by the tasks and timers it starts). `room`: a siren key for the siren
        scenarios, a camera zone for the camera ones (default: the first of the configuration); unused by the others."""
        cfg = self.cfg
        if not self.test_mode.on:
            raise ServiceValidationError("simulate: only in test mode (Vigie tools › Settings, or switch.vigie_test_mode)")
        if scenario in SIREN_SCENARIOS or scenario in ROOM_SCENARIOS:
            keys, what = (cfg.sirens, "siren key") if scenario in SIREN_SCENARIOS else (cfg.cameras, "camera zone")
            room = room or next(iter(keys), None)
            if room not in keys:
                raise ServiceValidationError(f"{scenario}: room must be a {what} of the configuration "
                                             f"({', '.join(keys) or 'none configured'}), not {room!r}")
        door = entity or next(iter(cfg.main_doors), None)
        if scenario == "contact_open" and not door:
            raise ServiceValidationError("contact_open: give an entity (the configuration has no main door)")
        if scenario == "main_link_lost" and not cfg.internet.main_link:
            raise ServiceValidationError("main_link_lost: needs internet.main_link (a second internet link); else internet_lost")
        target = entity or (room if scenario in SIREN_SCENARIOS | ROOM_SCENARIOS else None)
        await self._log(f"🧪 simulation: {scenario}" + (f" ({target})" if target else ""))
        token = SIMULATED.set(True)
        try:
            await self.handle(self._simulated(scenario, room, entity, door))
        finally:
            SIMULATED.reset(token)

    def _simulated(self, scenario: str, room: Optional[str], entity: Optional[str], door: Optional[str]) -> list[Command]:
        """The engine's answer to a simulated event."""
        e, cfg = self.engine, self.cfg
        return {
            "garden_person": lambda: e.garden_human(),
            "garden_seen": lambda: e.garden_result(True),
            "garden_empty": lambda: e.garden_result(False),
            "camera_lost": lambda: e.camera_ping(str(room), False),
            "camera_back": lambda: e.camera_ping(str(room), True),
            "siren_lost": lambda: e.siren_link(str(room), False),  # room: the siren's key
            "siren_back": lambda: e.siren_link(str(room), True),
            "internet_lost": lambda: self._internet_simulated(main=False, other=False),
            "internet_back": lambda: self._internet_simulated(main=True, other=True),
            "main_link_lost": lambda: self._internet_simulated(main=False, other=True),
            "light_on": lambda: e.light_switched_on(entity or "light.simulated"),
            "person_detected": lambda: e.person_detected(str(room), "person", cfg.check_mode(str(room)) or "ai"),
            "human_seen": lambda: e.human_seen([str(room)], "simulation"),
            "contact_open": lambda: e.contact_changed(str(door), "off", "on"),
        }[scenario]()

    def _internet_simulated(self, main: bool, other: bool) -> list[Command]:
        """Both pings' states; the other link's first, so that the main one cut alone is never an outage."""
        cmds = self.internet_changed(other, other=True) if self.cfg.internet.main_link else []
        return [*cmds, *self.internet_changed(main)]

    async def test_message(self, key: str, speaker: str, volume: float) -> None:
        """One of the spoken messages (the configuration's `messages:`; a timed one's entry as <kind>.<seconds>) on one
        speaker, at a test volume, with made-up values (Config.sample_messages). Ignores test mode's noise, a visit
        and the message's own `enabled`, like test_sounds."""
        text = self.cfg.sample_messages().get(key) or self.cfg.message(key)
        await self._log(f"🧪 test message '{key}' on {speaker} at {volume:.0%}: {text}")
        await self._say(self.cfg.speaker_key(speaker), text, volume=volume)

    def _latest_picture(self) -> str:
        """A recent picture for the test notifications: the last summary's, else the newest camera event or
        door event."""
        if self.last_summary and self.last_summary.get("image"):
            return str(self.last_summary["image"])
        best: tuple[float, str] = (0.0, "")
        for entries in [*self.history.values(), *self.door_events.values()]:
            for e in list(entries)[-3:]:
                path = e.get("hd") or (e.get("frames") or [None])[-1]
                if path and float(e.get("t") or 0) > best[0]:
                    best = (float(e.get("t") or 0), str(path))
        return best[1]

    async def test_notification(self, kind: str) -> None:
        """One sample of a phone notification (core.samples): its real wording and options, marked as a test,
        with buttons nothing reacts to."""
        room = next(iter(self.cfg.cameras), None) or next(iter(self.cfg.zones), None)  # as the real ones: a zone key
        label = next(iter(self.cfg.main_doors.values()), self.cfg.t("journal.door_fallback"))
        countdown = self.engine._countdown_notify([label], self.cfg.alarm.entry_for(ARMED_NIGHT), night=True)
        n = notification_sample(kind, countdown, room, label, lang=self.cfg.language)
        data = dict(n.data)
        if kind in WITH_PICTURE and (pic := self._latest_picture()):
            data["image"] = media_url(pic)
        await self._log(f"🧪 test notification: {kind}")
        await self._notify(n.title, n.message, data)

    async def test_sounds(self, targets: list[str]) -> None:
        """Play each requested sound once (whatever test mode's noise). `chime_<siren key>`, `say_<zone>` (or
        say_garden), `alarm_<zone>`: 10 s of the alarm sound (the quiet one in test mode) on that zone's speaker
        sirens, then stopped, the way an alarm plays and stops it. `siren_<siren key>`: a short burst of that siren's full
        alarm (`_test_siren`), only while disarmed. No target: the entry and night zones'
        chimes and messages ("say_garden", heard outdoors, only when asked for)."""
        if not targets:
            zones = dict.fromkeys((self.cfg.entry.zone, self.cfg.night.zone))  # once each, in that order
            targets = [*(f"chime_{k}" for z in zones if z in self.cfg.zones for k in self.cfg.zones[z].sirens),
                       *(f"say_{z}" for z in zones if self.cfg.speakers_of(z))]
        for target in targets:
            kind, _, key = target.partition("_")
            if kind == "chime" and key in self.cfg.sirens:
                await self._log(f"🧪 test chime {key}")
                await self.sirens.chime(key)
                await asyncio.sleep(3)
            elif kind == "alarm" and key in self.cfg.zones and self.cfg.zones[key].sound_speakers:
                await self._log(f"🧪 test alarm sound {key}: 10 s of {self.sirens.sound_url()}")
                await self.sirens.sound("alarm sound", key, 10)
                await asyncio.sleep(12)
            elif kind == "siren" and key in self.cfg.sirens:
                await self._test_siren(key)
            elif kind == "say" and self.cfg.speakers_of(spk := self.cfg.speaker_key(key)):
                await self._log(f"🧪 test message {key}")
                await self._say(spk, self.cfg.message("garden_warning" if spk == GARDEN_SPEAKER else "test"))
                await asyncio.sleep(4)
            else:  # the schema accepts only service_options.sound_targets
                _LOGGER.warning("vigie_alarm: unknown test target %s", target)

    def _sirens_free(self) -> bool:
        """Nothing real needs the sirens, or may in a moment."""
        return self.engine.state == DISARMED and self.drill is None and self.hazards.record is None

    async def _test_siren(self, key: str) -> None:
        """A burst of a siren's full alarm (Sirens.burst). `siren_tests` keeps its result, and when one last went well."""
        siren = self.cfg.sirens[key]
        await self._log(f"🧪 test siren {key}: {BURST} s of its full alarm", rooms=[siren.zone])
        result = await self.sirens.burst(key, self._sirens_free)
        if result in ("busy", "interrupted"):
            await self._log(f"🧪 test siren {key}: {result}, the alarm comes first", rooms=[siren.zone])
            raise ServiceValidationError(f"siren {key}: only tested while the alarm is disarmed, with no test alarm, fire or leak going on")
        now = time.time()
        self.siren_tests[siren.entity] = {"t": now, "result": result,
                                          "ok": now if result == "ok" else self.siren_tests.get(siren.entity, {}).get("ok")}
        self._save(1)
        await self._log(f"🧪 test siren {key}: " + {"ok": "it answered", "unconfirmed": "sent, but it never said it was sounding"}.get(
            result, "failed" if result == "failed" else "unreachable"), rooms=[siren.zone])
        self.refresh()
        if result in ("failed", "unreachable"):
            raise HomeAssistantError(f"siren {key}: {result} (see the journal)")
