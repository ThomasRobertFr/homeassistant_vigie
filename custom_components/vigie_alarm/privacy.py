"""Vigie runtime: camera privacy (shutters, presets, and the cameras Vigie keeps private itself).

Each camera Vigie drives (`privacy.auto`) watches in the situations of its `watch_during` and is private in the
others, while house privacy is on (the default); house privacy off, every camera watches, but one closed by hand
while disarmed, which stays so until the next arming. The engine asks for a
new look (commands.Privacy) whenever the alarm's situation changes (core/privacy.py's watch_situation); the house
privacy switch too. A camera starting to watch opens, then goes to its `normal_preset`: at once if its shutter was
already open, else 5 s later (a Tapo's preset select reads `unavailable` while private, but the move is sent
anyway); the capture goes on meanwhile. A camera going private goes to its `private_preset`, then private; the
capture skips it meanwhile. A camera already as wanted is left alone, except that one watching at a disarmed →
armed change goes back to its normal preset. At startup, PRIVACY_START_DELAY s in, every camera is set as wanted
again (a setting changed while stopped). The rules: docs/how-it-works.md.

A camera without a shutter (`PrivacyCam.logical`) is kept private by Vigie itself: `private_rooms` (in the Store)
stands for its shutter, `switch.vigie_<zone>_privacy` (switch.py) shows it. While private, the capture takes no
image of it, the panel gets none (capture.py) and its Frigate recording is paused (frigate.py), as behind a shutter.

A preset move is a camera command (core/camcommand.py: up to 3 tries, the capture held off the camera after a
failure); one that still fails goes to the journal (core/privacy.py).

One sequence per camera: for a camera, the latest request wins (it cancels that camera's sequence still
running) and a repeat is ignored; a request never cancels another camera's.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from homeassistant.core import callback
from homeassistant.helpers.event import async_call_later

from .base import VigieBase
from .core import SHUTTER_WAIT, move_preset, open_steps, privacy_plan

_LOGGER = logging.getLogger(__package__)

PRIVACY_START_DELAY = 60  # s after startup before the cameras' privacy is set again (their switches loaded)


class PrivacyMixin(VigieBase):
    """Camera privacy (shutters and presets). Mixed into Vigie (vigie.py)."""

    def set_house_privacy(self, on: bool, source: str = "") -> None:
        """House privacy (switch.vigie_privacy; on by default; visitor mode doesn't touch it). On: each camera
        follows its `watch_during`. Off: every camera watches (they keep capturing while someone is home)."""
        if self.house_privacy == on:
            return
        self.house_privacy = on
        self._save(1)
        self._spawn(self._log(("🙈 house privacy on" if on else "👁️ house privacy off") + (f" ({source})" if source else "")),
                    "privacy log")
        self.apply_privacy(switched=True)
        self.refresh()

    def apply_privacy(self, situation: Optional[str] = None, unknown: bool = True, switched: bool = False) -> None:
        """Each camera Vigie drives watches or goes private after its `watch_during` and the alarm's situation
        (the engine's now, when not given): core/privacy.py's privacy_plan."""
        prev = self._privacy_situation
        sit = situation or self.engine.watch_situation()
        self._privacy_situation = sit
        auto = {c.key: c for c in self.cfg.privacy if c.auto}
        close, open_ = privacy_plan([(k, c.watch_during, self._privacy_now(c)) for k, c in auto.items()], prev, sit,
                                    self.house_privacy, unknown, switched)
        close = self.hazard_keeps_open(close)  # a fire or a leak being recorded (hazards.py)
        close = self.duress_keeps_open(close)
        self._request_privacy([auto[k] for k in close], True, sit)
        self._request_privacy([auto[k] for k in open_], False, sit)

    def _start_privacy(self) -> None:
        """At startup: the cameras as their `watch_during` wants them now (a setting changed, a restart across a
        change of situation), once HA runs and their switches are there; one whose state isn't known is left."""
        self._privacy_situation = self.engine.watch_situation()  # an arming after the restart still re-presets

        @callback
        def _apply(_now: Any) -> None:
            if self.drill is None:  # a drill ends by applying it anyway
                self.apply_privacy(unknown=False)

        self._unsubs.append(async_call_later(self.hass, PRIVACY_START_DELAY, _apply))

    def request_privacy(self, on: bool, rooms: Optional[list] = None) -> None:
        """By hand (the panel's button, the service): these cameras (all Vigie drives without `rooms`) private or
        not, until the next change of situation."""
        cams = [c for c in self.cfg.privacy if (c.key in rooms if rooms else c.auto)]
        self._request_privacy(cams, on, ", ".join(rooms) if rooms else "")

    def _privacy_now(self, c) -> Optional[bool]:
        """A camera's privacy as it will be: its sequence running's, else its state (None: not known)."""
        running = self._privacy_tasks.get(c.key)
        if running is not None and not running.done():
            return self._privacy_want.get(c.key)
        if c.logical:
            return c.key in self.private_rooms
        st = self.hass.states.get(c.switch)
        return {"on": True, "off": False}.get(st.state if st else "")

    def _request_privacy(self, cams: list, on: bool, why: str) -> None:
        """One sequence per camera. For a camera, the latest request wins (it cancels that camera's sequence still
        running) and a repeat of the one running is ignored. A request never touches the other cameras'."""
        todo = []
        for c in cams:
            running = self._privacy_tasks.get(c.key)
            if running is not None and not running.done():
                if self._privacy_want.get(c.key) == on:
                    continue
                running.cancel()
            todo.append(c)
        if not todo:
            return
        what = "🙈 cameras private" if on else "👁️ cameras active"
        self._spawn(self._log(what + (f" ({why})" if why else ""), action="privacy", rooms=[c.key for c in todo]),
                    "privacy log")
        for c in todo:
            self._privacy_want[c.key] = on
            self._privacy_tasks[c.key] = self._spawn(self._privacy(c, on), f"privacy {c.key}")

    # ------------------------------------------------------------------ privacy
    async def _privacy(self, c, on: bool) -> None:
        if on:
            async with self._urgent([c.key]):  # no image of the room while the camera turns away
                if c.preset_select and c.private_preset:
                    await self._move(c, c.private_preset)
                    await asyncio.sleep(SHUTTER_WAIT)  # let the camera move before closing the shutter
                await self._shutter(c, True)
            return
        # Opening: the capture goes on (an image taken while the camera turns is fine).
        move = bool(c.preset_select)
        if c.logical:
            state = "on" if c.key in self.private_rooms else "off"
        else:
            sw = self.hass.states.get(c.switch)
            state = sw.state if sw else None
        close, wait = open_steps(state, move, shutter=not c.logical)
        if close:
            await self._shutter(c, False)
        if wait:
            # The shutter opens before the camera can move. (The Tapo preset select shows
            # `unavailable` while private, but only as its state: the move is still sent.)
            await asyncio.sleep(SHUTTER_WAIT)
        if move:
            await self._move(c, c.normal_preset)

    async def _shutter(self, c, on: bool) -> None:
        """Close (on) or open one camera's privacy: its shutter's switch, or Vigie's own state (`logical`)."""
        if c.logical:
            self.set_logical_privacy(c.key, on)
            return
        await self.hass.services.async_call("switch", "turn_on" if on else "turn_off", target={"entity_id": c.switch},
                                            blocking=True)

    def set_logical_privacy(self, room: str, on: bool) -> None:
        """A camera Vigie keeps private itself (no shutter): private or not now (its switch, or `_shutter`). No
        image of it is taken or shown while private; the latest ones in memory are forgotten."""
        if (room in self.private_rooms) == on:
            return
        if on:
            self.private_rooms.add(room)
            self.forget_images(room)
        else:
            self.private_rooms.discard(room)
        self.frigate_privacy_changed(room)
        self._save(1)
        self.refresh()

    async def _move(self, c, preset: str) -> None:
        """Move one camera to a preset (core.move_preset); a move that still fails goes to the journal."""
        entity = c.preset_select

        def options() -> list[str]:
            from homeassistant.components.select.const import DATA_COMPONENT

            component = self.hass.data.get(DATA_COMPONENT)
            ent = component.get_entity(entity) if component else None
            return list(ent.options) if ent else []  # the entity's own list: also there while it reads unavailable

        async def refresh() -> None:
            await self.hass.services.async_call("homeassistant", "update_entity", target={"entity_id": entity},
                                                blocking=True)

        async def send() -> None:
            await self.hass.services.async_call("select", "select_option", {"option": preset},
                                                target={"entity_id": entity}, blocking=True)

        why = await move_preset(preset, options=options, refresh=refresh, send=send, sleep=asyncio.sleep,
                                hold=lambda: self._urgent([c.key]))
        if why is not None:
            _LOGGER.warning("vigie_alarm: %s -> %s failed: %s", entity, preset, why)
            await self._log(f"⚠️ {c.key}: move to {preset} failed ({why})", rooms=[c.key])
