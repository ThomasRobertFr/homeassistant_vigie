"""Vigie runtime: the cameras' health over time (core/cam_metrics.py), for Vigie tools › Monitoring.

- `health` (CamMetrics) counts, per camera and per minute, every image request (capture.py `_fetch_done`), the
  capture slots not taken (private, skipped, missed: capture.py's loop), its pings' times and losses and the minutes it was
  down (ping.py; listeners.py `_on_ping` with a `ping` entity), and its Wi-Fi signal, read once a minute;
- a little after each minute, the finished minutes are appended to `storage.metrics/<YYYY-MM-DD>.jsonl`; a write
  that fails is logged once until one works again (the minutes are dropped: health data, never worth a backlog);
- the Frigate cameras' missing footage (frigate.py `FrigateHealthMixin`), known a little later, goes to the same files
  as lines of its own (`health_late`), written with the next minute;
- `camera_health` (websocket `vigie_alarm/camera_health`) bins them for a period; finished days come from a cache
  binned by the hour (`HealthCache`), the minutes not written yet from memory;
- the purge deletes the files a retention.metrics after their day (purge.py, core/retention.py).
A restart loses the minute in progress: the panel shows it as "no data".
"""

from __future__ import annotations

import copy
import logging
import time
from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from .base import VigieBase
from .core.cam_metrics import append_lines, read_health
from .core.cam_ping import signal_dbm

_LOGGER = logging.getLogger(__package__)


class HealthMixin(VigieBase):
    """The cameras' health per minute. Mixed into Vigie (vigie.py)."""

    def _start_health(self) -> None:
        now = time.time()
        for room in self.cfg.cameras:  # a camera already down at start-up
            if room in self.engine.watched and self.engine.cam_up.get(room) is False:
                self.health.ping(room, False, now)

        @callback
        def _tick(_now: Any = None) -> None:
            for room, cam in self.cfg.cameras.items():  # the signal as it is: once a minute
                st = self.hass.states.get(cam.signal) if cam.signal else None
                if st is not None and (dbm := signal_dbm(st.state)) is not None:
                    self.health.signal(room, dbm, time.time())
            self._spawn(self._health_write(), "camera health")

        self._unsubs.append(async_track_time_change(self.hass, _tick, second=2))

    async def _health_write(self) -> None:
        lines, self.health_late = [*self.health.take(time.time()), *self.health_late], []
        if not lines:
            return
        try:
            await self.hass.async_add_executor_job(append_lines, self.cfg.storage.metrics, lines,
                                                   dt_util.get_default_time_zone())
        except OSError as err:
            if not self._health_failing:
                _LOGGER.warning("vigie_alarm: camera health not written to %s: %s", self.cfg.storage.metrics, err)
            self._health_failing = True
            return
        if self._health_failing:
            _LOGGER.info("vigie_alarm: camera health written again")
        self._health_failing = False

    async def camera_health(self, since: float, until: float, step: int) -> dict:
        """The cameras' health in bins of `step` s over [since, until) (core.cam_metrics.read_health)."""
        now = time.time()
        return await self.hass.async_add_executor_job(
            read_health, self.cfg.storage.metrics, dt_util.get_default_time_zone(), since, until, step, now,
            copy.deepcopy([*self.health.current(), *self.health_late]), self._health_cache)  # a copy: the loop goes on counting
