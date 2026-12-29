"""Vigie runtime: Frigate's continuous footage (`zones.<key>.camera.frigate`).

The rules are core/frigate.py's. Here:
- `frigate_ref(room)`: the zone's Frigate camera (instance and name), from its configuration and its `image`
  entity's attributes, found again at each call (Frigate's integration may load after Vigie, or reload).
  `frigate_issues()` says why a zone has none, for the Overview tab.
- `frigate_get(ref, path)`: a GET on Frigate itself, at the configuration's `frigate.url` with Vigie's own username
  (core/clients.py's Frigate), any failure giving None. `frigate_asked(ref)`: whether that is this camera's Frigate;
  without it, there is no still image, detection, missing footage nor clip, and the rest goes on.
- From Frigate's integration, only what it offers to all: its entities (their attributes, their registry entries) and, for
  the panel's player, its proxy. Nothing here runs at setup, and nothing can stop the alarm.
- `_footage_live(inc)`: while an incident runs, each such camera's new files on Frigate's disk (core.take_segments), looked
  for every SEGMENTS_LOOK s, are kept in `<storage.root>/footage/<incident>/` and, with Drive, go to the incident's folder
  one by one, in the backfill's slots; `recent_segments`: those of the backfill before it (incident.py). Frigate itself is
  never asked.
- `copy_footage(...)`: only for a camera whose files can't be read (Frigate on another machine): once the incident is
  over, its footage asked from Frigate, by clips of `WINDOW` s, into the same folder and to Drive. A clip already
  there is skipped; a failed one is tried once more. Each file's time is set inside the incident, so the purge keeps
  and deletes it with the incident (core/frigate.py). A restart during the copy leaves it unfinished.
- `frigate.pause_in_privacy`: a camera's Frigate recording is off while it is private and on while it isn't, whoever
  made it private (it follows its privacy switch's state: its shutter's, or Vigie's own, switch.py); also checked
  every PRIVACY_CHECK s and after startup. Frigate's recordings switch is found in the entity registry. A doubt (a state unavailable) changes
  nothing, and a failure never delays the shutter or the alarm: it is logged and tried again.
- `frigate.events`: every FRIGATE_EVENTS_POLL s, each such camera's ended review items (Frigate's `api/review`) become
  its events (core/frigate.py's `review_event`), with Frigate's thumbnail copied under `<storage.root>/frigate/`, or
  join the event the same detection already made through Frigate's sensor (`join_review`; one still being checked: at a later look);
  those of the last REVIEW_BACKFILL s at startup. Like a camera's own recording, one this recent belongs to the arm
  session in progress, and goes to the incident's Drive folder while an incident runs.
- Missing footage: every FOOTAGE_POLL s, the segments each Frigate camera has since the last measure are read (up to the
  newest, so less than a minute behind), and what is missing goes to the cameras' health (health.py). While Frigate doesn't
  answer, nothing is written and that time waits (at most FOOTAGE_CATCH_UP s of them), `footage_failing` says since when.
  Measured from Vigie's start: before it, the pauses aren't known. Its recordings switch says when a camera is paused."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import timedelta
from typing import Any, Optional

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_time_interval
from homeassistant.util import dt as dt_util

from .base import VigieBase
from .const import RECORDINGS_LIVE
from .core import STATUS_TRACE
from .core.cam_metrics import late_lines
from .core.clients import ApiError, Frigate
from .core.report import folder_start
from .core.frigate import (
    FOOTAGE_CATCH_UP,
    FOOTAGE_MARGIN,
    FOOTAGE_SETTLE,
    REVIEW_BACKFILL,
    SEGMENTS_BEFORE,
    SEGMENTS_LOOK,
    SEGMENTS_SETTLE,
    SETTLE,
    FrigateRef,
    PauseLog,
    asked_at,
    camera_of,
    footage_minutes,
    footage_window,
    join_review,
    new_reviews,
    review_event,
    sensor_event,
    thumb_file,
    thumb_path,
    clip_name,
    clip_path,
    copy_rooms,
    copy_start,
    copy_windows,
    file_time,
    footage_dir,
    recording_action,
    recordings_path,
    recordings_suffix,
    take_segments,
    resolve,
    segments,
)

_LOGGER = logging.getLogger(__package__)

FRIGATE = "frigate"  # Frigate's integration's domain
CLIP_TIMEOUT = 120  # s for one copied clip (5 min of SD footage: ~1-4 s on a LAN)
FOOTAGE_POLL = 20  # s between two reads of what Frigate recorded (missing footage)
FRIGATE_EVENTS_POLL = 60  # s between two looks at Frigate's review items (frigate.events)
PRIVACY_CHECK = 300  # s between two looks at whether Frigate records what the shutters allow (frigate.pause_in_privacy)
PRIVACY_TRIES = 3  # a recordings switch that doesn't answer: tried this many times, PRIVACY_RETRY s apart
PRIVACY_RETRY = 5
REVIEW_OVERLAP = 1800  # s looked back at each poll after the first: a review item ends at most this long after it starts


class FrigateMixin(VigieBase):
    def frigate_ref(self, room: str) -> Optional[FrigateRef]:
        return self._frigate_resolve(room)[0]

    def _frigate_resolve(self, room: str, cfg: Any = None) -> tuple[Optional[FrigateRef], str]:
        cam = (cfg or self.cfg).cameras.get(room)
        if cam is None or cam.frigate is None:
            return None, ""
        st = self.hass.states.get(cam.image)
        attrs = dict(st.attributes) if st is not None else {}
        if not attrs.get("camera_name"):  # the camera is down: its entity is unavailable, without attributes
            attrs.update(self._frigate_registered(cam.image))
        return resolve(cam.frigate.camera, attrs, sorted(self._frigate_instances().values()))

    def _frigate_instances(self) -> dict[str, str]:
        """The Frigates Home Assistant has: {its integration's entry: its `client_id`}, from their camera entities'
        attributes; kept while its cameras are down."""
        reg, out = er.async_get(self.hass), {}
        for entry in self.hass.config_entries.async_entries(FRIGATE):
            if entry.state is not ConfigEntryState.LOADED:
                continue
            for ent in er.async_entries_for_config_entry(reg, entry.entry_id):
                if ent.domain == "camera" and (st := self.hass.states.get(ent.entity_id)) and (found := st.attributes.get("client_id")):
                    self._frigate_known[entry.entry_id] = str(found)
                    break
            if entry.entry_id in self._frigate_known:
                out[entry.entry_id] = self._frigate_known[entry.entry_id]
        return out

    def _frigate_registered(self, entity: str) -> dict[str, str]:
        """The `camera_name` and `client_id` of a Frigate camera entity, from its registry entry ({}: not Frigate's)."""
        ent = er.async_get(self.hass).async_get(entity)
        name = camera_of(ent.unique_id) if ent is not None and ent.platform == FRIGATE else None
        instance = self._frigate_instances().get(ent.config_entry_id or "") if ent is not None else None
        return {"camera_name": name, "client_id": instance} if name and instance else {}

    def frigate_refs(self) -> dict[str, dict]:
        """{room: {instance, camera}} of the zones whose Frigate camera is found (the panel's footage)."""
        out = {}
        for room in self.cfg.cameras:
            ref = self.frigate_ref(room)
            if ref is not None:
                out[room] = ref.as_dict()
        return out

    def frigate_issues(self, cfg: Any = None) -> dict[str, str]:
        """{room: why} of the zones with `frigate` whose Frigate camera isn't found (core/frigate.py's reasons), or whose
        Frigate Vigie has no address of. `cfg`: another configuration than the running one (the saved one, waiting for a restart)."""
        out = {}
        for room, cam in (cfg or self.cfg).cameras.items():
            if cam.frigate is not None:
                ref, why = self._frigate_resolve(room, cfg)
                if ref is None:
                    out[room] = why
                elif not (server := (cfg or self.cfg).frigate).url:
                    out[room] = "no_url"
                elif not asked_at(server.instance, ref, self._frigate_instances().values()):
                    out[room] = "other_url"
        return out

    def frigate_asked(self, ref: FrigateRef) -> Optional[Frigate]:
        """The client of this camera's Frigate; None: Vigie has no address of it (`frigate.url`)."""
        return self.frigate_api if asked_at(self.cfg.frigate.instance, ref, self._frigate_instances().values()) else None

    async def frigate_get(self, ref: FrigateRef, path: str, timeout: float = 10) -> Optional[bytes]:
        """GET `path` on Frigate itself (core/frigate.py's paths): its body, or None (no address of it, an error)."""
        api = self.frigate_asked(ref)
        if api is None:
            return None
        try:
            return await api.get(path, timeout)
        except ApiError as err:
            _LOGGER.debug("vigie_alarm: Frigate %s: %s", path, err)
            if err.status in (400, 401, 403) and err.message != self._frigate_refusal:  # its login: said once
                _LOGGER.warning("vigie_alarm: %s (frigate.username, frigate.password)", err.message)
                self._frigate_refusal = err.message
            return None

    async def _segments(self, folder: str, rooms: list[str], since: float, until: float,
                        done: set[str]) -> list[tuple[float, str]]:
        """Frigate's new files of these cameras started in [since, until), in the incident's footage folder: [(start, path)]."""
        out, tz = footage_dir(self.cfg.storage.root, folder), dt_util.get_default_time_zone()
        found: list[tuple[float, str]] = []
        for room in rooms:
            cam, ref = self.cfg.cameras[room].frigate, self.frigate_ref(room)
            if cam is not None and ref is not None:
                found += await self.hass.async_add_executor_job(
                    take_segments, cam.files, ref.camera, room, since, until, out, tz, time.time(), done)
        return sorted(found)

    def _footage_rooms(self) -> list[str]:
        return [r for r, c in self.cfg.cameras.items() if c.frigate is not None and c.frigate.copy]

    async def recent_segments(self, folder: str, seconds: float) -> list[tuple[float, str]]:
        """Frigate's files of the last `seconds` s, for the incident's backfill."""
        now = time.time()
        return await self._segments(folder, self._footage_rooms(), now - seconds, now, set())

    async def _footage_live(self, inc: dict) -> None:
        """An incident runs: Frigate's files kept with it, and sent to its Drive folder, as they come; the last ones a
        little after its end. Each look covers the incident from its start (its folder's name): after a restart, the
        files of meanwhile are taken too. A camera none came from (Frigate on another machine) gets clips instead.
        A real incident's are all the cameras with `frigate.copy`, captured or not; a test's, those it captured."""
        folder, rooms = inc["folder"], copy_rooms(self._footage_rooms(), set(inc["rooms"]), bool(inc["test"]))
        if not rooms:
            return
        if self.drive:
            try:  # after a restart during the alarm: what the folder already holds
                await self._incident_folder(folder)
            except Exception as err:  # noqa: BLE001 - Drive down: the files wait for it
                _LOGGER.debug("vigie_alarm: incident folder %s not listed: %s", folder, err)
        start = copy_start(folder_start(folder), inc["started"])
        done: set[str] = set()
        without = set(rooms)  # the cameras none of whose files could be read
        ended: Optional[float] = None
        while True:
            if ended is None and not any(x is inc for x in self.incident_captures()):
                ended = time.time()
            for room in rooms:
                cam = self.cfg.cameras[room].frigate
                assert cam is not None
                # the backfill misses the files filed late: with Drive, the last minute before the incident at least
                before = max(cam.before, SEGMENTS_BEFORE) if self.drive else cam.before
                until = min(ended or time.time(), start - cam.before + cam.max)
                for _, path in await self._segments(folder, [room], start - before, until, done):
                    without.discard(room)
                    self._send_to_incident([path], folder, quiet=True, sem=self._backfill_sem)
            if ended is not None and time.time() - ended > SEGMENTS_SETTLE:
                break
            await asyncio.sleep(SEGMENTS_LOOK)
        if done:
            await self._log(f"🎬 {folder}: {len(done)} of Frigate's files kept" + (" and sent" if self.drive else "")
                            + " as they came", detail=False)
        if without:
            await self.copy_footage(folder, start, ended, [r for r in rooms if r in without])

    async def copy_footage(self, folder: str, start: float, end: float, rooms: list[str]) -> None:
        await asyncio.sleep(max(0.0, end + SETTLE - time.time()))  # Frigate serves only closed segments
        tz = dt_util.get_default_time_zone()
        out = footage_dir(self.cfg.storage.root, folder)
        done: list[str] = []
        parts, failed = [], 0
        for room in rooms:
            cam = self.cfg.cameras[room]
            assert cam.frigate is not None
            ref = self.frigate_ref(room)
            if ref is None or self.frigate_asked(ref) is None:
                parts.append(f"{room}: no Frigate camera" if ref is None else f"{room}: Vigie has no address of its Frigate (frigate.url)")
                continue
            n = size = 0
            for s, e in copy_windows(start, end, cam.frigate.before, cam.frigate.max):
                path = f"{out}/{clip_name(room, s, tz)}"
                if await self.hass.async_add_executor_job(os.path.exists, path):
                    done.append(path)
                    continue
                data = None
                for _ in range(2):
                    data = await self.frigate_get(ref, clip_path(ref.camera, s, e), timeout=CLIP_TIMEOUT)
                    if data:
                        break
                if not data:
                    failed += 1
                    continue
                try:
                    await self.hass.async_add_executor_job(_write, path, data, file_time(s, e, start, end))
                except OSError as err:  # a full disk: what is copied already still goes to Drive
                    _LOGGER.warning("vigie_alarm: footage %s not written: %s", path, err)
                    failed += 1
                    continue
                done.append(path)
                n, size = n + 1, size + len(data)
            parts.append(f"{room} {n} clip(s), {size / 1e6:.0f} MB")
        await self._log(f"🎬 footage of {folder} copied: " + " · ".join(parts)
                        + (f", ⚠️ {failed} clip(s) not available" if failed else ""), detail=False)
        if done and self.drive is not None:
            await self._ensure_in_folder(done, folder)


class FrigateEventsMixin(VigieBase):
    """frigate.events: Frigate's review items -> camera events (the module's docstring)."""

    def _start_frigate_events(self) -> None:
        rooms = [r for r, c in self.cfg.cameras.items() if c.frigate is not None and c.frigate.events]
        if not rooms:
            return
        self._frigate_polled: dict[str, float] = {}
        polling = False

        async def _poll() -> None:
            nonlocal polling
            try:
                await self._poll_reviews(rooms)
            finally:
                polling = False

        @callback
        def _tick(_now: Any = None) -> None:
            nonlocal polling
            if not polling:  # the first one, with its hours of thumbnails, may outlast the interval
                polling = True
                self._spawn(_poll(), "Frigate events")

        self._unsubs.append(async_track_time_interval(self.hass, _tick, timedelta(seconds=FRIGATE_EVENTS_POLL)))
        self._unsubs.append(async_call_later(self.hass, 30, _tick))  # soon after start (Frigate's integration loaded)

    async def _poll_reviews(self, rooms: list[str]) -> None:
        now = time.time()
        for room in rooms:
            ref = self.frigate_ref(room)
            if ref is None or self.frigate_asked(ref) is None:
                continue
            since = now - (REVIEW_OVERLAP if room in self._frigate_polled else REVIEW_BACKFILL)
            body = await self.frigate_get(ref, f"api/review?cameras={ref.camera}&after={since:.0f}&limit=200")
            if body is None:
                continue
            try:
                items = json.loads(body)
            except ValueError:
                continue
            self._frigate_polled[room] = now
            seen = {ev.get("frigate_id") for ev in self.history.get(room, ()) if ev.get("frigate_id")}
            for it in new_reviews(items, seen, now, since):
                await self._record_review(room, ref, it, now)

    def _frigate_sensors(self, room: str) -> set[str]:
        """The zone's sensors that are Frigate's (Frigate's integration), from the entity registry."""
        reg, zone = er.async_get(self.hass), self.cfg.zones.get(room)
        ents = {s.entity: reg.async_get(s.entity) for s in (zone.sensors if zone else ())}
        return {e for e, ent in ents.items() if ent is not None and ent.platform == FRIGATE}

    async def _record_review(self, room: str, ref: FrigateRef, item: dict, now: float) -> None:
        made = sensor_event(item, self.history.get(room, ()), self._frigate_sensors(room))
        if made is not None and made.get("pending"):
            return  # its pictures are being taken or checked: at the next look
        thumb = None
        src = thumb_path(item)
        if src:
            data = await self.frigate_get(ref, src)
            if data:
                thumb = thumb_file(self.cfg.storage.root, room, item, dt_util.get_default_time_zone())
                await self.hass.async_add_executor_job(_write, thumb, data, float(item["start_time"]))
        live = now - float(item["start_time"]) <= RECORDINGS_LIVE
        if made is not None and made.get("pending"):
            return  # its check started meanwhile
        if made is not None:
            join_review(made, item, thumb)
            self._history_changed(made)
        else:
            ev = review_event(item, thumb, STATUS_TRACE)
            ev["alarm"] = self.engine.state if live else None
            self._history_add(room, ev, record_session=live and self.sessions.active is not None)
        if live and thumb and self.engine.capture:  # an incident runs: its evidence goes to the incident's folder
            self._spawn(self._ensure_in_folder([thumb], self.engine.capture), "Drive upload")

    # ------------------------------------------------------------------ privacy: no recording behind a closed shutter
    def _frigate_recordings_entity(self, room: str) -> Optional[str]:
        """The entity id of the zone's Frigate camera's recordings switch (Frigate's integration), from the entity registry."""
        ref = self.frigate_ref(room)
        if ref is None:
            return None
        suffix = recordings_suffix(ref.camera)
        for ent in er.async_get(self.hass).entities.values():
            if ent.platform == FRIGATE and ent.domain == "switch" and ent.disabled_by is None \
                    and ent.unique_id.endswith(suffix):
                return ent.entity_id
        return None

    def _start_frigate_privacy(self) -> None:
        priv = {p.key: p.switch for p in self.cfg.privacy}
        rooms = {r: priv[r] for r, c in self.cfg.cameras.items()
                 if c.frigate is not None and c.frigate.pause_in_privacy and r in priv}
        self._frigate_privacy_rooms = rooms
        self._frigate_privacy_locks = {r: asyncio.Lock() for r in rooms}
        if not rooms:
            return
        self._frigate_privacy_failed: dict[str, str] = {}
        by_switch = {sw: r for r, sw in rooms.items()}

        @callback
        def _switch_changed(event: Any) -> None:
            room = by_switch.get(event.data.get("entity_id"))
            if room is not None:
                self._spawn(self._frigate_follow_privacy(room), f"Frigate privacy {room}")

        @callback
        def _check(_now: Any = None) -> None:
            for room in rooms:
                self._spawn(self._frigate_follow_privacy(room), f"Frigate privacy {room}")

        self._unsubs.append(async_track_state_change_event(self.hass, list(rooms.values()), _switch_changed))
        self._unsubs.append(async_track_time_interval(self.hass, _check, timedelta(seconds=PRIVACY_CHECK)))
        self._unsubs.append(async_call_later(self.hass, 30, _check))  # Frigate's integration loaded; also a recording left as it was at a restart

    def frigate_privacy_changed(self, room: str) -> None:
        """A camera Vigie keeps private itself changed: told directly, as its switch may have been renamed."""
        if room in self._frigate_privacy_rooms:
            self._spawn(self._frigate_follow_privacy(room), f"Frigate privacy {room}")

    def _frigate_shutter(self, room: str) -> Optional[str]:
        """The camera's privacy now, "on" or "off": Vigie's own state without a shutter, else its switch's."""
        if any(p.key == room and p.logical for p in self.cfg.privacy):
            return "on" if room in self.private_rooms else "off"
        sw = self.hass.states.get(self._frigate_privacy_rooms[room])
        return sw.state if sw else None

    async def _frigate_follow_privacy(self, room: str) -> None:
        async with self._frigate_privacy_locks[room]:  # one at a time: the last look has the last word
            await self._frigate_follow(room)

    async def _frigate_follow(self, room: str) -> None:
        """Make the zone's Frigate recording follow its shutter. Never raises: a failure is logged (the journal, once
        per run of failures) and the next look tries again."""
        try:
            entity = self._frigate_recordings_entity(room)
            if entity is None:
                return
            for attempt in range(PRIVACY_TRIES):
                rec = self.hass.states.get(entity)
                act = recording_action(self._frigate_shutter(room), rec.state if rec else None)  # read at each try: it may have changed
                if act is None:
                    self._frigate_privacy_failed.pop(room, None)
                    return
                try:
                    await self.hass.services.async_call("switch", act, target={"entity_id": entity}, blocking=True)
                except Exception as err:  # noqa: BLE001 - nothing here may reach the alarm
                    why = f"{type(err).__name__}: {err}"
                    _LOGGER.warning("vigie_alarm: Frigate recording of %s (%s %s) failed: %s", room, act, entity, why)
                    if attempt + 1 == PRIVACY_TRIES and self._frigate_privacy_failed.get(room) != why:
                        self._frigate_privacy_failed[room] = why
                        await self._log(f"⚠️ {room}: Frigate recording {act.replace('turn_', 'switch ')} failed ({why})", rooms=[room])
                    await asyncio.sleep(PRIVACY_RETRY)
                    continue
                self._frigate_privacy_failed.pop(room, None)
                await self._log("⏸️ Frigate recording paused (privacy)" if act == "turn_off"
                                else "⏺️ Frigate recording resumed (shutter open)", action="privacy", rooms=[room])
                return
        except Exception:  # noqa: BLE001
            _LOGGER.exception("vigie_alarm: Frigate privacy follow of %s", room)


class FrigateHealthMixin(FrigateEventsMixin):
    """The Frigate cameras' missing footage, for the cameras' health (the module's docstring)."""

    def _start_frigate_health(self) -> None:
        rooms = [r for r, c in self.cfg.cameras.items() if c.frigate is not None]
        if not rooms:
            return
        self._footage_from = {r: time.time() for r in rooms}  # the first moment not measured yet
        self._footage_pauses = {r: PauseLog() for r in rooms}
        self._footage_switch: dict[str, str] = {}  # recordings switch -> room, as they are found
        self._footage_reading = False

        @callback
        def _tick(_now: Any = None) -> None:
            self._footage_watch(rooms)
            self._spawn(self._footage_measure(rooms), "Frigate footage")

        self._unsubs.append(async_track_time_interval(self.hass, _tick, timedelta(seconds=FOOTAGE_POLL)))
        self._unsubs.append(async_call_later(self.hass, 30, _tick))  # Frigate's integration loaded

    def footage_failing(self) -> dict[str, float]:
        """{room: since when} of the cameras whose footage can't be read: Frigate, or its integration, doesn't answer."""
        return dict(self._footage_failing)

    @callback
    def _footage_watch(self, rooms: list[str]) -> None:
        """Follow each camera's Frigate recordings switch: found again at each look (Frigate's integration loads after
        Vigie, or later), its changes in between by a listener."""
        for room in rooms:
            entity = self._frigate_recordings_entity(room)
            if entity is None:
                continue
            if entity not in self._footage_switch:
                self._footage_switch[entity] = room
                self._unsubs.append(async_track_state_change_event(self.hass, [entity], self._footage_paused))
            st = self.hass.states.get(entity)
            if st is not None:
                self._footage_pauses[room].state(st.state, st.last_changed.timestamp())

    @callback
    def _footage_paused(self, event: Any) -> None:
        st, room = event.data.get("new_state"), self._footage_switch.get(event.data.get("entity_id"))
        if st is not None and room is not None:
            self._footage_pauses[room].state(st.state, st.last_changed.timestamp())

    async def _footage_measure(self, rooms: list[str]) -> None:
        if self._footage_reading:  # the last read still runs (Frigate slow): the minutes wait for the next one
            return
        self._footage_reading = True
        try:
            measured = {}
            for room in rooms:
                got = await self._footage_read(room)
                if got:
                    measured[room] = got
            self.health_late += late_lines("f", measured)
        finally:
            self._footage_reading = False

    async def _footage_read(self, room: str) -> dict[int, list[int]]:
        """What isn't measured yet of the camera's minutes: {minute: [s recorded, s missing]}, or nothing (no answer)."""
        ref, segs = self.frigate_ref(room), None
        if self.frigate_api is None or (ref is not None and self.frigate_asked(ref) is None):  # nobody to ask: no failure
            return {}
        now = time.time()
        since = max(self._footage_from[room], now - FOOTAGE_CATCH_UP)
        if since >= now:
            return {}
        if ref is not None:
            body = await self.frigate_get(ref, recordings_path(ref.camera, since - FOOTAGE_MARGIN, now))
            try:
                segs = segments(json.loads(body)) if body is not None else None
            except ValueError:
                pass
        if segs is None:
            self._footage_failing.setdefault(room, now)
            return {}
        self._footage_failing.pop(room, None)
        window = footage_window(self._footage_from[room], now, segs)
        if window is None:
            return {}
        t0, t1 = window
        self._footage_from[room] = t1
        pauses = self._footage_pauses[room]
        out = footage_minutes(segs, t0, t1, pauses.spans(now))
        pauses.forget(now - FOOTAGE_CATCH_UP - FOOTAGE_SETTLE - 3600)
        return out


def _write(path: str, data: bytes, mtime: float) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
    os.utime(tmp, (mtime, mtime))
    os.replace(tmp, path)
