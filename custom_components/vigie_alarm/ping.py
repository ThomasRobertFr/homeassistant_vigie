"""Vigie runtime: the pings of the cameras and of the internet, sent by Vigie itself (core/cam_ping.py has the rules).

- A camera's address: `zones.<key>.camera.host`, else its integration's (the config entry of its `hd` entity, then of
  its `image` entity). An integration serving several cameras (a video recorder) gives none: its address is the
  recorder's.
- Every PING_EVERY s, one ICMP echo to each camera, all from one executor job: its event loop is its own, so a busy
  Home Assistant doesn't lengthen the times measured. A round still running when the next is due: that one is skipped.
- The times and the losses go to the cameras' health (`CamMetrics.ping_result`); up or down, to the engine
  (tampering), unless the camera has a `ping` entity: that one decides then (listeners.py `_on_ping`).
- Pings that can't be sent at all (no permission, no icmplib socket) say nothing about the cameras: one log line and a
  warning in the Setup view (`ping_failing`), no camera down.
- The addresses of `internet` (its binary_sensors are read instead: listeners.py) are pinged as often, apart: a name nobody
  answers for any more, or a network without a way out, doesn't hold back the cameras' pings.
"""

from __future__ import annotations

import logging
import socket
import time
from datetime import timedelta
from typing import Any, Optional

from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval

from .base import VigieBase
from .core.cam_ping import PING_EVERY, PING_TIMEOUT, PingWatch, entry_host

_LOGGER = logging.getLogger(__package__)


_privileged: Optional[bool] = None  # raw ICMP sockets (root) or the system's unprivileged ones; None: not known yet


def _socket_mode() -> bool:
    """Executor: which ICMP sockets work here, found out once. Raises SocketPermissionError when none does."""
    global _privileged
    from icmplib import SocketPermissionError, ping

    if _privileged is None:
        try:
            ping("127.0.0.1", count=0, timeout=0, privileged=True)
            _privileged = True
        except SocketPermissionError:
            ping("127.0.0.1", count=0, timeout=0, privileged=False)
            _privileged = False
    return _privileged


def ping_all(hosts: list[str]) -> dict[str, Optional[float]]:
    """Executor: {host: its answer's time in ms, None: no answer (or no such name)}. Raises OSError or
    icmplib.ICMPLibError when nothing can be sent."""
    from icmplib import multiping

    privileged = _socket_mode()
    out: dict[str, Optional[float]] = {h: None for h in hosts}
    addresses: dict[str, str] = {}
    for h in out:
        try:
            found = socket.getaddrinfo(h, None, type=socket.SOCK_DGRAM)
        except (OSError, UnicodeError):
            continue  # an unknown name, or one that can't be a name (cam..local): no answer
        # IPv4 first: an IPv6 address on a host without IPv6 fails the whole round
        addresses[h] = str(next((a for a in found if a[0] == socket.AF_INET), found[0])[4][0])
    if not addresses:
        return out
    answers = multiping(list(dict.fromkeys(addresses.values())), count=1, timeout=PING_TIMEOUT, privileged=privileged)
    times = {a.address: a.avg_rtt for a in answers if a.is_alive}
    return {h: times.get(addresses[h]) if h in addresses else None for h in out}


def ping_links(hosts: list[str]) -> dict[str, bool]:
    """Executor: {address: it answered}. With no way out at all, sending fails: no answer. Raises SocketPermissionError only."""
    from icmplib import ICMPLibError, SocketPermissionError

    out = {}
    for h in hosts:
        try:
            out[h] = ping_all([h])[h] is not None
        except SocketPermissionError:
            raise
        except (ICMPLibError, OSError):
            out[h] = False
    return out


class PingMixin(VigieBase):
    """The cameras' and the internet's pings. Mixed into Vigie (vigie.py)."""

    def _camera_host(self, room: str) -> Optional[str]:
        cam, reg = self.cfg.cameras[room], er.async_get(self.hass)
        if cam.host:
            return cam.host
        for ent in (cam.hd, cam.image):
            entry = reg.async_get(ent) if ent else None
            if entry is None or entry.config_entry_id is None:
                continue
            conf = self.hass.config_entries.async_get_entry(entry.config_entry_id)
            if conf is None:
                continue
            devices = {e.device_id for e in er.async_entries_for_config_entry(reg, conf.entry_id) if e.domain == "camera"}
            if len(devices) == 1 and (host := entry_host(conf.data, conf.options)):
                return host
        return None

    def _find_hosts(self) -> None:
        """At start, before the engine's state is restored: the cameras Vigie can ping are watched."""
        hosts = {room: self._camera_host(room) for room, c in self.cfg.cameras.items() if c.ping is not False}
        self.ping_hosts = {room: h for room, h in hosts.items() if h}
        self.ping_watch = PingWatch(self.ping_hosts)
        self.engine.watched |= set(self.ping_hosts)
        self.link_watch = PingWatch(p for p in self.cfg.internet.pings if not p.startswith("binary_sensor."))

    def _start_pings(self) -> None:
        if not self.ping_hosts and not self.link_watch.lost:
            return

        @callback
        def _tick(_now: Any = None) -> None:
            if self.link_watch.lost and not self._link_pinging:
                self._link_pinging = True
                self._spawn(self._link_round(), "internet pings")
            if self.ping_hosts and not self._pinging:
                self._pinging = True
                self._spawn(self._ping_round(), "camera pings")

        self._unsubs.append(async_track_time_interval(self.hass, _tick, timedelta(seconds=PING_EVERY)))
        _tick()

    async def _link_round(self) -> None:
        from icmplib import SocketPermissionError

        try:
            net, sent = self.cfg.internet, time.time()
            try:
                answered = await self.hass.async_add_executor_job(ping_links, list(self.link_watch.lost))
            except SocketPermissionError as err:
                if self.ping_failing is None:
                    _LOGGER.warning("vigie_alarm: the internet can't be pinged: %s", err)
                self.ping_failing = str(err) or type(err).__name__
                return
            news = {h: up for h, ok in answered.items() if (up := self.link_watch.result(h, ok, sent)) is not None}
            for host, other in ((net.other, True), (net.main, False)):  # the main link last: it alone cut is no outage
                if host in news:
                    cmds = self.internet_changed(news[host], other=other)
                    if cmds:
                        self._run(cmds)
            if news:
                self.refresh()
        finally:
            self._link_pinging = False

    def internet_pings(self) -> dict[str, dict]:
        """For the panel: {address: {state, since}}, `state` absent while not known, of those Vigie pings."""
        return {h: self._pinged(self.link_watch, h) for h in self.link_watch.lost}

    @staticmethod
    def _pinged(w: PingWatch, key: str) -> dict:
        return {"state": "on" if w.up[key] else "off", "since": w.since[key]} if key in w.up else {}

    async def _ping_round(self) -> None:
        from icmplib import ICMPLibError

        try:
            sent = time.time()
            try:
                times = await self.hass.async_add_executor_job(ping_all, sorted(set(self.ping_hosts.values())))
            except (ICMPLibError, OSError) as err:
                if self.ping_failing is None:
                    _LOGGER.warning("vigie_alarm: the cameras can't be pinged: %s", err)
                self.ping_failing = str(err) or type(err).__name__
                return
            if self.ping_failing is not None:
                _LOGGER.info("vigie_alarm: the cameras are pinged again")
                self.ping_failing = None
            changed = False
            for room, host in self.ping_hosts.items():
                ms = times.get(host)
                self.health.ping_result(room, ms, sent)
                up = self.ping_watch.result(room, ms is not None, sent)
                if up is None or self.cfg.cameras[room].ping:
                    continue  # nothing new, or its `ping` entity decides
                changed = True
                self.health.ping(room, up, time.time())
                cmds = self.engine.camera_ping(room, up)
                if cmds:
                    self._run(cmds)
            if changed:
                self.refresh()
        finally:
            self._pinging = False

    def camera_pings(self) -> dict[str, dict]:
        """For the panel: {room: {state, since, host}}, `state` absent while not known, of the cameras Vigie pings."""
        return {room: {"host": host, **self._pinged(self.ping_watch, room)} for room, host in self.ping_hosts.items()}
