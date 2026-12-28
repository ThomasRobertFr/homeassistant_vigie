"""The zones' sirens (`Sirens`, `Vigie.sirens`), by kind: Zigbee2MQTT ones (NEO), HA's siren domain, and speakers
playing the alarm sound (the cameras'). How each kind makes the alarm and the chime: `sounds` in the configuration.

`Sirens` knows nothing of Vigie: it gets Home Assistant, the configuration, the journal (`log`) and the background
tasks (`spawn`). It takes its lock itself: callers just ask.

HA siren-domain sirens (`siren.*`): `siren.turn_on` with the sound's data (tone, volume_level, duration),
`siren.turn_off`. Their liveness is their availability in HA, like the NEOs'.

Zigbee sirens (made for the NEO NAS-AB02B2) are driven only through their HA entities (number duration,
select melody / volume, switch alarm). HA skips a service call to an unavailable entity without a word: a
siren HA has unavailable is journalled as not sounded. Their liveness (tampering) is that availability
(`unknown` counts as reachable): `listeners._on_siren`, `engine.siren_reachable`, `engine.siren_link`. The order matters: the duration first, alone (in one message
with melody and volume, the NAS-AB02B2 applies those and drops the duration), ~0.5 s later the melody and
volume, ~0.5 s later the alarm switch on. Never the switch first, so a chime can't play with the previous
(loud) settings; the alarm alone sounds even when a setting fails (SETTING_CAP s each). The duration is always set on the device, so a siren stops by itself if HA disappears.
The alarm switch's on/off state is not trusted (a siren that stopped by itself can read "on" for hours).

Each target (siren, speaker) runs on its own with a 15 s cap (`run_each`, for everything done under the lock: a hung
speaker must not keep the sirens waiting): one failing never stops the others. One lock
serialises sirens on, off, the chime, the garden's alarm sound and its timed stop, so a quick disarm can't
be overtaken by a pending "on".

Cameras' built-in sirens are not used (a Tapo plays its manual alarm only ~1-2 s per trigger, whatever its
siren duration: tapo_control issues #850, #920). Instead each camera's speaker plays an alarm
sound file (`sounds.alarm.speaker`, loud or quiet as chosen on the panel: `loud`, `camera_loud` in Vigie's
Store), 5 min long, played again at each siren refresh and stopped at "off". tapo_control streams it with
HA's ffmpeg into the camera's talk session (PCMA 8 kHz, after 1 s of silence); `media_stop` ends it at
once, and the sound ends with HA too. Playing audio doesn't slow the camera's image requests, so it
doesn't mark the camera `urgent`.

A test of the full alarm (`burst`) is the alarm's own sound for BURST s: the duration is set on the siren, so it stops
even if Home Assistant doesn't, then it is told to stop and gets the alarm's duration back. It doesn't hold the lock while it sounds: a real
alarm takes the siren over at once. "ok" means the siren said it was sounding (its entity went on after the command,
which Zigbee2MQTT only says once the siren acknowledged it), not that anybody heard it.

`_sounding`: speaker -> the token of the alarm sound it plays now. Only these are stopped at "off"; a
spoken message to one of them is skipped (`tts.py`) rather than cut it; the garden escalation's timer
stops its own sound only (same token); a speaker that falls idle while it should sound (the Tapo app's
two-way audio, a dropped session) plays again (`on_speaker`, at most every SOUND_RETRY s).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable, Optional

from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later, async_track_state_change_event

from .core import Config, siren_rooms

_LOGGER = logging.getLogger(__package__)

TARGET_CAP = 15  # s: one target (siren, speaker) of a sound, or of its stop
SETTING_CAP = 3  # s: a Zigbee siren's setting before the alarm; past it, the alarm sounds with the old one
BURST = 3  # s: a test of a siren's full alarm
SOUND_RETRY = 10  # s: a speaker that stopped by itself plays again at most this often


async def run_each(log: Callable[..., Any], what: str, jobs: dict[str, Any]) -> None:
    """Run independent targets together; one failing (or hanging past 15 s) never stops the others."""
    async def one(coro: Any) -> None:
        async with asyncio.timeout(TARGET_CAP):
            await coro

    names = list(jobs)
    results = await asyncio.gather(*(one(jobs[n]) for n in names), return_exceptions=True)
    for name, res in zip(names, results):
        if isinstance(res, BaseException):
            _LOGGER.error("vigie_alarm: %s %s failed: %r", what, name, res)
            await log(f"⚠️ {what} {name} failed: {type(res).__name__} {res}".strip())


class Sirens:
    """`log`: Vigie's journal (JournalMixin._log); `spawn`: its background tasks (Vigie._spawn)."""

    def __init__(self, hass: HomeAssistant, cfg: Config, log: Callable[..., Any], spawn: Callable[..., Any]) -> None:
        self.hass, self.cfg, self._log, self._spawn = hass, cfg, log, spawn
        self.loud = True  # the speakers' alarm sound: loud, else quiet (Settings); in Vigie's Store
        self._lock = asyncio.Lock()  # on, off, chime never interleave (a disarm during a trigger)
        self._sounding: dict[str, object] = {}  # speaker -> its alarm sound's token
        self._timers: dict[str, Callable[[], None]] = {}  # speaker -> the end of a timed alarm sound
        self._bursts: dict[str, object] = {}  # siren key -> the token of its test going on
        self._played: dict[str, float] = {}  # speaker -> monotonic of its last play (watchdog)

    @callback
    def stop(self) -> None:
        """Vigie stops: nothing ends or plays again later. The sound itself ends with HA (it streams it)."""
        for unsub in self._timers.values():
            unsub()
        self._timers.clear()
        self._sounding.clear()

    def is_sounding(self, speaker: str) -> bool:
        return speaker in self._sounding

    # ------------------------------------------------------------------ on / off
    async def on(self, group: str, wanted: Callable[[], bool]) -> None:
        """Every siren of the group (Config.sirens_for). `wanted`, asked once its turn comes: the engine is the truth, a
        disarm handled while this waited (its `off` already done) must not be followed by sirens set to ring for minutes."""
        async with self._lock:
            if not wanted():
                await self._log(f"🚨 sirens ({group}) not started: no longer wanted", detail=False)
                return
            self._bursts.clear()  # a test is over: the alarm has the sirens
            await self._log(f"🚨 sirens ({group})", detail=False, rooms=siren_rooms(self.cfg, group))
            keys, speakers = self.cfg.sirens_for(group)
            await self._each("siren on", {**{k: self._siren_sound(k, "alarm") for k in keys},
                                          **{ent: self._sound_on(ent) for ent in speakers}})

    async def off(self, unless: Optional[Callable[[], bool]] = None) -> None:
        """Every siren stops. `unless`, asked once its turn comes: something else still wants them (the alarm and a
        hazard share them)."""
        async with self._lock:
            if unless is not None and unless():
                return
            self._bursts.clear()
            await self._each("siren off", {**{k: self._siren_stop(k) for k in self.cfg.sirens},
                                           **{ent: self._sound_off(ent) for ent in list(self._sounding)}})

    async def chime(self, key: str) -> None:
        async with self._lock:
            self._bursts.pop(key, None)
            await self._each("chime", {key: self._siren_sound(key, "chime")})

    async def sound(self, what: str, zone: Optional[str], seconds: int) -> None:
        """The alarm sound on the zone's speaker sirens, for `seconds` (the garden escalation, a test)."""
        z = self.cfg.zones.get(zone or "")
        async with self._lock:
            await self._each(what, {ent: self._sound_on(ent, seconds) for ent in (z.sound_speakers if z else ())})

    async def burst(self, key: str, free: Callable[[], bool]) -> str:
        """BURST s of a siren's full alarm. "ok", "unconfirmed" (sent, the siren never said it sounded), "failed",
        "unreachable"; "busy" (not `free`, asked once its turn comes) and "interrupted" (the alarm took it over): no result."""
        entity, token, said = self.cfg.sirens[key].entity, object(), asyncio.Event()

        @callback
        def heard(event: Event[EventStateChangedData]) -> None:
            new = event.data.get("new_state")
            if new is not None and new.state == "on":
                said.set()

        async def start() -> None:
            st = self.hass.states.get(entity)
            if st is not None and st.state == "on":  # left on by a siren that stopped by itself: its next "on" would not be seen
                await self._siren_stop(key)
            await self._siren_sound(key, "alarm", burst=True)

        async with self._lock:
            if not free():
                return "busy"
            st = self.hass.states.get(entity)
            if st is None or st.state == "unavailable":
                return "unreachable"
            self._bursts[key] = token
            unsub = async_track_state_change_event(self.hass, [entity], heard)
            failed = not await self._try("siren test", key, start())
        try:
            if not failed:
                await asyncio.sleep(BURST)
        finally:
            async with self._lock:
                unsub()
                mine = self._bursts.get(key) is token
                if mine:
                    del self._bursts[key]
                    stopped = await self._try("siren test's end", key, self._siren_stop(key))
                    failed = failed or not stopped
                    if (sound := self.cfg.sounds.alarm.zigbee) and self.cfg.sirens[key].kind == "zigbee":
                        await self._try("siren test's end", key, self._siren_set(key, "duration", sound["duration"]))
        return "interrupted" if not mine else "failed" if failed else "ok" if said.is_set() else "unconfirmed"

    async def _try(self, what: str, key: str, coro: Any) -> bool:
        """One target's job, capped as in `run_each`; False: it failed (journalled)."""
        done = []

        async def job() -> None:
            await coro
            done.append(True)

        await self._each(what, {key: job()})
        return bool(done)

    async def _each(self, what: str, jobs: dict[str, Any]) -> None:
        await run_each(self._log, what, jobs)

    # ------------------------------------------------------------------ one siren
    async def _siren_set(self, key: str, what: str, value: Any) -> None:
        """One setting of a NEO (duration, melody, volume, alarm) through its HA entity. HA skips it silently
        when it has the entity unavailable: journalled for "alarm" (once per command)."""
        siren = self.cfg.sirens[key]
        ent, domain, service, data = {
            "duration": (siren.duration, "number", "set_value", {"value": value}),
            "melody": (siren.melody, "select", "select_option", {"option": str(value)}),
            "volume": (siren.volume, "select", "select_option", {"option": str(value)}),
            "alarm": (siren.entity, "switch", "turn_on" if value else "turn_off", {}),
        }[what]
        st = self.hass.states.get(ent)
        if what == "alarm" and (st is None or st.state == "unavailable"):  # once per command
            await self._log(f"⚠️ siren {key}: {ent} unavailable in HA, not {'sounded' if value else 'stopped'}",
                            rooms=[siren.zone])
        await self.hass.services.async_call(domain, service, data, target={"entity_id": ent}, blocking=True)

    async def _siren_sound(self, key: str, purpose: str, burst: bool = False) -> None:
        """One siren makes a sound of `sounds` ("alarm", "chime"), its kind's way; nothing if its kind has none. `burst`: for
        BURST s only, and not at all if that can't be set."""
        siren = self.cfg.sirens[key]
        sound = getattr(getattr(self.cfg.sounds, purpose), siren.kind)
        if sound is None:
            return
        if burst and "duration" in sound:  # a siren.* without one is only stopped by hand
            sound = {**sound, "duration": BURST}
        if siren.kind == "siren":
            await self.hass.services.async_call("siren", "turn_on", dict(sound), target={"entity_id": siren.entity},
                                                blocking=True)
            return
        await self._zigbee_on(key, **sound, anyway=purpose == "alarm" and not burst)

    async def _siren_stop(self, key: str) -> None:
        if self.cfg.sirens[key].kind == "siren":
            await self.hass.services.async_call("siren", "turn_off", target={"entity_id": self.cfg.sirens[key].entity},
                                                blocking=True)
            return
        await self._siren_set(key, "alarm", False)

    async def _zigbee_on(self, key: str, melody: int, volume: str, duration: int, anyway: bool) -> None:
        # Settings first, then the alarm: never "alarm on" with the previous (possibly loud)
        # settings. The duration goes alone: sent with melody and volume in one message, the
        # NAS-AB02B2 applies those two and drops it, keeping its old duration.
        # `anyway` (the alarm): a setting that fails is skipped, the siren sounds with the one it has. A chime isn't
        # played then: it could be the loud alarm.
        async def setting(what: str, value: Any) -> None:
            try:
                async with asyncio.timeout(SETTING_CAP if anyway else None):
                    await self._siren_set(key, what, value)
            except Exception as err:  # noqa: BLE001
                if not anyway:
                    raise
                await self._log(f"⚠️ siren {key}: {what} not set ({type(err).__name__} {err}), sounding anyway",
                                rooms=[self.cfg.sirens[key].zone])

        await setting("duration", duration)
        await asyncio.sleep(0.5)
        await setting("melody", melody)
        await setting("volume", volume)
        await asyncio.sleep(0.5)
        await self._siren_set(key, "alarm", True)

    # ------------------------------------------------------------------ one speaker
    def sound_url(self) -> str:
        return (self.cfg.sounds.alarm.speaker or {})["loud" if self.loud else "quiet"]

    async def _sound_on(self, entity: str, seconds: Optional[float] = None) -> None:
        """The alarm sound on this speaker, from the start of the file: until `_sound_off`, or for
        `seconds` once it plays (the garden escalation, a test). Replaces what it played: opening the
        camera's talk session takes ~3 s, plus its 1 s of silence (a refresh leaves a ~4 s gap)."""
        token = object()
        self._sounding[entity] = token
        self._cancel_sound_timer(entity)
        try:
            await self._play_sound(entity)
        finally:  # given up on (`_each`) or failed: it may play all the same, so it is stopped too
            if seconds and self._sounding.get(entity) is token:  # counted from when it plays, not from the request
                self._timers[entity] = async_call_later(self.hass, seconds, self._sound_timer_cb(entity, token))

    async def _play_sound(self, entity: str) -> None:
        self._played[entity] = time.monotonic()
        try:  # the speaker's volume follows the player's: someone may have lowered it (the panel, a test)
            await self.hass.services.async_call("media_player", "volume_set", {"volume_level": 1.0},
                                                target={"entity_id": entity}, blocking=True)
        except Exception as err:  # noqa: BLE001 - never blocks the sound itself
            _LOGGER.warning("vigie_alarm: volume_set on %s failed: %s", entity, err)
        await self.hass.services.async_call(
            "media_player", "play_media", {"media_content_id": self.sound_url(), "media_content_type": "music"},
            target={"entity_id": entity}, blocking=True)

    async def _sound_off(self, entity: str) -> None:
        self._sounding.pop(entity, None)  # first: the watchdog leaves this stop alone
        self._cancel_sound_timer(entity)
        await self.hass.services.async_call("media_player", "media_stop", target={"entity_id": entity},
                                            blocking=True)

    def _cancel_sound_timer(self, entity: str) -> None:
        unsub = self._timers.pop(entity, None)
        if unsub:
            unsub()

    def _sound_timer_cb(self, entity: str, token: object) -> Callable[[Any], None]:
        @callback
        def fire(_now: Any) -> None:
            self._timers.pop(entity, None)
            self._spawn(self._sound_timeout(entity, token), "alarm sound end")
        return fire

    async def _sound_timeout(self, entity: str, token: object) -> None:
        async with self._lock:
            if self._sounding.get(entity) is token:  # else the full alarm took the speaker over: it goes on
                await self._each("alarm sound end", {entity: self._sound_off(entity)})

    # ------------------------------------------------------------------ watchdog
    @callback
    def on_speaker(self, event: Event[EventStateChangedData]) -> None:
        """A speaker that should play the alarm sound fell idle (the Tapo app's two-way audio, a dropped
        session): it plays again, at most every SOUND_RETRY s."""
        entity = event.data["entity_id"]
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if (entity not in self._sounding or new is None or new.state == "playing"
                or old is None or old.state != "playing"):
            return
        if time.monotonic() - self._played.get(entity, 0) < SOUND_RETRY:
            return
        self._spawn(self._sound_again(entity, self._sounding[entity]), "alarm sound again")

    async def _sound_again(self, entity: str, token: object) -> None:
        async with self._lock:
            if self._sounding.get(entity) is not token:
                return
            await self._log(f"🔁 alarm sound stopped by itself on {entity}: played again",
                            rooms=[k for k, z in self.cfg.zones.items() if entity in z.sound_speakers])
            await self._each("alarm sound again", {entity: self._play_sound(entity)})
