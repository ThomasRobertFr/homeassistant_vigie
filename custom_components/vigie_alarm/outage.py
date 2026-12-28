"""Vigie runtime: once the internet is back, what happened meanwhile (the rules and the words: core/outage.py).

- An outage is no link reaching the internet (engine.online): the main link cut while another works is none. It is noted
  when the last ping is lost, and kept in the Store until it has been told: a restart in the middle changes nothing.
  One shorter than internet.lost_after is forgotten. Lost again before it was told: the same outage goes on.
- Back: the detections the model couldn't check are checked on the pictures kept, the latest first, CHECKS at a time.
  The model may take a moment to answer again: tried a few times (RETRY).
- One notification sums it up. When the alarm went off, or goes off now, a first one doesn't wait for the checks, and
  the second replaces it. Nothing detected and no alarm: nothing is sent.
- Someone seen on a detection of the last core.RECENT s, the house still armed: as if just checked, the countdown."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import time
from typing import Any, Optional

from .base import VigieBase
from .core import ARMED_NIGHT, ARMED_STATES, AWAY_MODES, PENDING, RECENT, TRIGGERED, Command, Verdict, alarm_events, recap, sensor_rule, unchecked
from .core.outage import to_check
from .util import media_url

CHECKS = 3
RETRY = (10, 30, 60)  # s
SETTLE = 5  # s: the ping answers a little before the rest


class OutageMixin(VigieBase):
    """The internet's outages, told afterwards. Mixed into Vigie (vigie.py)."""

    def internet_changed(self, ping: Optional[bool], other: bool = False) -> list[Command]:
        """A ping's state (its every report: only a change does something). `other`: any link's, with a second one (None:
        unavailable), else the main link's."""
        cmds = self.engine.internet(ping, other)
        if self.engine.main_ping is None and self.engine.other_ping is None:
            return cmds  # neither has said anything yet: an outage from before the restart isn't over
        up = self.engine.online()
        o, now = self._outage, time.time()
        if not up:
            if o is None:
                self._outage = {"since": now, "until": None}
            elif o["until"] is not None:  # lost again, not told yet
                if self._outage_task is not None:
                    self._outage_task.cancel()
                o.update(until=None, told=False)
            elif self._outage_resumed:
                self.engine.internet_down_since = o["since"]  # down since before the restart
            else:
                return cmds
            self._save(1)
        elif o is not None and o["until"] is None:
            if now - o["since"] < self.cfg.internet.lost_after:
                self._outage = None
            else:
                o["until"] = now
                self._outage_tell()
            self._save(1)
        self._outage_resumed = False
        return cmds

    def _load_outage(self, saved: Any) -> None:
        if isinstance(saved, dict) and isinstance(saved.get("since"), (int, float)):
            until = saved.get("until")
            self._outage = {"since": float(saved["since"]), "until": float(until) if isinstance(until, (int, float)) else None,
                            "told": bool(saved.get("told"))}
            self._outage_resumed = True

    def _resume_outage(self) -> None:
        """Vigie has started: an outage that was over before the stop is told (one still going on: at the next ping)."""
        self._outage_ready = True
        if self._outage is not None and self._outage["until"] is not None:
            self._outage_tell()

    def _outage_tell(self) -> None:
        if self._outage_ready:  # else `_resume_outage`, once Home Assistant has started: the phones' actions exist
            self._outage_task = self._spawn(self._outage_recap(), "internet recap")

    async def _outage_recap(self) -> None:
        o = self._outage
        if o is None:
            return
        await asyncio.sleep(SETTLE)
        since, until = float(o["since"]), float(o["until"])
        skip = [e for e in self.cfg.check_sensors() if sensor_rule(self.cfg, e)[0] == "record"]
        entries = unchecked(self.history, since, until, skip)
        alarms = alarm_events(self.sessions.sessions, since, until)
        ask = to_check(entries) if self.cfg.llm else []
        await self._log(f"🌐 internet back after {round((until - since) / 60)} min: {len(entries)} detections, {len(ask)} to check",
                        detail=False)

        async def tell(checked: bool) -> None:
            e = self.engine
            note = recap(self.cfg.t, {k: z.name for k, z in self.cfg.zones.items()}, since, until, entries, alarms, e.state,
                         e.state in ARMED_STATES, checked, media_url)
            if note is not None:
                if e.state in (PENDING, TRIGGERED):
                    note.data["actions"] = e.alarm_buttons()
                await self._notify(note.title, note.message, note.data, note.kind, note.fields)

        if ask and not o.get("told") and (alarms or self.engine.state in (PENDING, TRIGGERED)):
            await tell(False)
            o["told"] = True
            self._save(1)
        for pause in (0, *RETRY):
            if not ask:
                break
            await asyncio.sleep(pause)
            ask = await self._late_checks(ask)
        await tell(True)
        self._outage, self._outage_task = None, None
        self._save(1)

    async def _late_checks(self, entries: list[dict]) -> list[dict]:
        """The model's verdict on each of these detections, written in its event. Those it didn't answer for."""
        free, left = asyncio.Semaphore(CHECKS), []

        async def one(entry: dict) -> None:
            async with free:
                if left:
                    left.append(entry)  # it doesn't answer yet: not one wait after another
                elif not await self._late_check(entry):
                    left.append(entry)

        await asyncio.gather(*(one(e) for e in entries))
        return left[1:] + left[:1]  # the one it failed on last: it may be the picture

    async def _late_check(self, entry: dict) -> bool:
        cfg, room = self.cfg, entry["room"]
        frames, hd = list(entry.get("frames") or ()), entry.get("hd")
        there = await self.hass.async_add_executor_job(lambda: {p for p in (*frames, *([hd] if hd else ())) if os.path.exists(p)})
        frames, hd = [p for p in frames if p in there][-cfg.person_check.frames:], hd if hd in there else None
        images = [*frames, *([hd] if hd else ())]
        if not images:
            return True  # purged: nothing to ask, it stays unchecked
        ctx: dict[str, Any] = {"kind": "person", "room": room}
        first = verdict = await self._llm_verdict(cfg.vision.fast, images, len(frames), bool(hd), ctx)
        if first is None:
            return False
        if self.engine.should_escalate(first):
            verdict = await self._llm_verdict(self.strong_models(), images, len(frames), bool(hd), ctx) or first
        assert verdict is not None
        double = first if verdict is not first else None
        entry.update(mode="llm", why="sensor_late", verdict=dataclasses.asdict(verdict), calls=ctx.get("calls", []),
                     first=dataclasses.asdict(double) if double else None)
        self._history_finish(entry)
        if self.engine.sees(verdict):
            await self._late_person(entry, verdict, double, len(images), media_url(hd or images[0]))
        else:
            self.engine.offline_rules.forget(room, entry["t"])
        return True

    async def _late_person(self, entry: dict, verdict: Verdict, first: Optional[Verdict], n: int, image: str) -> None:
        """Someone, moments ago, in a house still armed: what a check on time would have done."""
        e, room = self.engine, entry["room"]
        watched = e.state in AWAY_MODES or (e.state == ARMED_NIGHT and room == self.cfg.garden.zone)
        if watched and not e.visitor and self.drill is None and time.time() - entry["t"] <= RECENT:
            await self.handle(e.person_result(room, "llm", verdict, n, image, first))
