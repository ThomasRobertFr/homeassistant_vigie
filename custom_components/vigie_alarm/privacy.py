"""Vigie runtime: camera privacy (shutters and presets).

Armed: every camera's privacy opens, then it goes to its `normal_preset`: at once if the shutter was already
open, else 5 s later (a Tapo's preset select reads `unavailable` while private, but the move is sent anyway).
The capture goes on meanwhile. Disarmed with house privacy on: every camera goes to its `private_preset`, then
privacy on; the capture skips it meanwhile. The rules per state: docs/how-it-works.md.

A preset move is a camera command (core/camcommand.py: up to 3 tries, the capture held off the camera after a
failure); one that still fails goes to the journal (core/privacy.py).

One sequence per camera: for a camera, the latest request wins (it cancels that camera's sequence still
running) and a repeat is ignored; a request never cancels another camera's.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from .base import VigieBase
from .core import DISARMED, SHUTTER_WAIT, move_preset, open_steps

_LOGGER = logging.getLogger(__package__)


class PrivacyMixin(VigieBase):
    """Camera privacy (shutters and presets). Mixed into Vigie (vigie.py)."""

    def set_house_privacy(self, on: bool, source: str = "") -> None:
        """House privacy (switch.vigie_privacy, for guests; visitor mode doesn't touch it). On: every camera
        goes private at each disarm, and now if disarmed. Off: none does, and the private ones open now if
        disarmed. Armed, nothing changes (every camera is open anyway)."""
        if self.house_privacy == on:
            return
        self.house_privacy = on
        self._save(1)
        self._spawn(self._log(("🙈 house privacy on" if on else "👁️ house privacy off") + (f" ({source})" if source else "")),
                    "privacy log")
        if self.engine.state == DISARMED:
            self.request_privacy(on, False)
        self.refresh()

    def request_privacy(self, on: bool, away: bool, rooms: Optional[list] = None) -> None:
        """All cameras open at arming; at a disarm every camera closes with house privacy on
        (`house_privacy`), none without. `rooms`: just these (the panel's toggle, the service), whatever it is.

        One sequence per camera. For a camera, the latest request wins (it cancels that camera's
        sequence still running) and a repeat of the one running is ignored (e.g. "active" at arming and
        again at armed_away). A request never touches the other cameras' sequences."""
        cams = [c for c in self.cfg.privacy if (c.key in rooms if rooms else (self.house_privacy or not on))]
        todo = []
        for c in cams:
            running = self._privacy_tasks.get(c.key)
            if running is not None and not running.done():
                if self._privacy_want.get(c.key) == (on, away):
                    continue
                running.cancel()
            todo.append(c)
        if not todo:
            return
        what = ("🙈 cameras private" if on else "👁️ cameras active" + (" (away)" if away else ""))
        self._spawn(self._log(what + (f" ({', '.join(rooms)})" if rooms else ""), action="privacy", rooms=[c.key for c in todo]),
                    "privacy log")
        for c in todo:
            self._privacy_want[c.key] = (on, away)
            self._privacy_tasks[c.key] = self._spawn(self._privacy(c, on, away), f"privacy {c.key}")

    # ------------------------------------------------------------------ privacy
    async def _privacy(self, c, on: bool, away: bool) -> None:
        if on:
            async with self._urgent([c.key]):  # no image of the room while the camera turns away
                if c.preset_select and c.private_preset:
                    await self._move(c, c.private_preset)
                    await asyncio.sleep(SHUTTER_WAIT)  # let the camera move before closing the shutter
                await self.hass.services.async_call("switch", "turn_on", target={"entity_id": c.switch},
                                                    blocking=True)
            return
        # Opening: the capture goes on (an image taken while the camera turns is fine).
        move = bool(c.preset_select) and (c.normal_when == "armed" or away)
        sw = self.hass.states.get(c.switch)
        close, wait = open_steps(sw.state if sw else None, move)
        if close:
            await self.hass.services.async_call("switch", "turn_off", target={"entity_id": c.switch},
                                                blocking=True)
        if wait:
            # The shutter opens before the camera can move. (The Tapo preset select shows
            # `unavailable` while private, but only as its state: the move is still sent.)
            await asyncio.sleep(SHUTTER_WAIT)
        if move:
            await self._move(c, c.normal_preset)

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
