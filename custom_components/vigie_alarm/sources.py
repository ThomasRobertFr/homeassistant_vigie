"""Vigie runtime: where each camera's images come from, and what is said when they stop (core/live_image.py's SourceWatch).

Every SOURCES_EVERY s, each camera the capture takes is judged: its `image` answers; only its `fallback` or its HD frames do;
nothing does (`blind_after`: 60 s without any live image, longer for a slow capture, though it answers pings: one that doesn't is `camera_lost`'s). While
armed, two cameras or more without their Frigate image at once are Frigate itself (one notification), and a camera Vigie
can't see is told. Never a sign nor an alarm: a breakdown, far more often than an intruder.

Not judged: a private camera or one that doesn't answer pings, and for SOURCE_GRACE s one that just left privacy or
answers again, or all of them after a start (Frigate reconnects). One whose privacy switch doesn't answer is judged: Vigie
captures nothing of it then. A shutter seen closed here also forgets what was known of the camera's images (`forget_images`).
"""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval

from .base import VigieBase
from .const import BACKOFF_AFTER
from .core import ARMED_STATES, PENDING, TRIGGERED, Notify
from .core.capture_plan import hd_slot_every
from .core.live_image import SOURCE_BACKUP, SOURCE_BLIND, SOURCE_GRACE, SOURCE_IMAGE, blind_after

SOURCES_EVERY = 5  # s between two looks
FRIGATE = "frigate"
TAGS = {"frigate_down": "vigie_frigate", "frigate_back": "vigie_frigate", "camera_blind": "vigie_blind", "camera_sees": "vigie_blind"}
IMPORTANT = ("frigate_down", "camera_blind")


class SourcesMixin(VigieBase):
    """The cameras' image sources. Mixed into Vigie (vigie.py)."""

    def image_is_frigates(self, room: str) -> bool:
        """The camera's `image` entity is a Frigate camera (Frigate's integration)."""
        ent = er.async_get(self.hass).async_get(self.cfg.cameras[room].image)
        return ent is not None and ent.platform == FRIGATE

    def _start_sources(self) -> None:
        self._judged_from = {room: time.time() for room in self.cfg.cameras}

        @callback
        def _tick(_now: Any = None) -> None:
            self._look_at_sources(time.time())

        self._unsubs.append(async_track_time_interval(self.hass, _tick, timedelta(seconds=SOURCES_EVERY)))

    def _source(self, room: str, now: float) -> str:
        st, cam = self._cam(room), self.cfg.cameras[room]
        failing = st.live.frozen or st.fails["direct"] >= BACKOFF_AFTER
        pace, hd_every = self.cfg.capture_pace(room)
        if failing and not self._on_backup(room) and cam.hd and st.fails["hd"] < BACKOFF_AFTER:
            pace *= hd_slot_every(pace, hd_every)  # only its HD frames are left
        if now - max(st.live_at, self._judged_from[room]) > blind_after(pace):
            return SOURCE_BLIND
        return SOURCE_BACKUP if failing else SOURCE_IMAGE

    def _look_at_sources(self, now: float) -> None:
        sources, cap = {}, self._capture
        for room in self.cfg.cameras:
            if self._shut(room):
                self.forget_images(room)  # its images from before mean nothing afterwards
            if self._shut(room) or self.engine.cam_up.get(room) is False or cap is None or room not in cap["rooms"]:
                self._judged_from[room] = now  # moved on at each look: from when it opens, or answers again
            elif now - self._judged_from[room] >= SOURCE_GRACE:  # its switch doesn't answer: not captured, so blind, and told
                sources[room] = self._source(room, now)
        w = self.sources
        before = (w.recorder, set(w.blind), set(w.backup))
        told = w.update(sources, [r for r in sources if self.image_is_frigates(r)],
                        self.engine.state in (*ARMED_STATES, PENDING, TRIGGERED), now)
        for kind, rooms in told:
            zones = ", ".join(self.cfg.zones[r].name or r for r in rooms)
            t, body = self.cfg.t, f"engine.{kind}_body"
            unseen = [r for r in rooms if r in w.blind or not (self.cfg.cameras[r].fallback or self.cfg.cameras[r].hd)]
            if kind == "frigate_down" and unseen:  # some have no other image
                body = "engine.frigate_down_unseen_body"
            self._run([Notify(t(f"engine.{kind}_title", zones=zones),
                              t(body, zones=zones, unseen=", ".join(self.cfg.zones[r].name or r for r in unseen)),
                              {"tag": TAGS[kind], **({"level": "important"} if kind in IMPORTANT else {})}, kind, {"zones": zones})])
        if before != (w.recorder, w.blind, w.backup):
            self._spawn(self._log_sources(before), "image sources")
            self.refresh()

    async def _log_sources(self, before: tuple[bool, set, set]) -> None:
        w = self.sources
        if w.recorder != before[0]:
            await self._log("📷 Frigate: " + ("no live images from it" if w.recorder else "its images are live again"))
        for room in sorted(w.blind - before[1]):
            await self._log(f"📷 {room}: no live image from anywhere")
        for room in sorted(before[1] - w.blind):
            await self._log(f"📷 {room}: seen again")

    def source_issues(self) -> list[str]:
        """For binary_sensor.vigie_problem."""
        w = self.sources
        return ([FRIGATE] if w.recorder else []) + [f"blind:{r}" for r in sorted(w.blind)] + [f"fallback:{r}" for r in sorted(w.backup)]
