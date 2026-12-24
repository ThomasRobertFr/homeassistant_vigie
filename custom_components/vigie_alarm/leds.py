"""Vigie runtime: the cameras' indicator LEDs, lit while the alarm is pending or triggered.

They go on with the capture (a countdown or the alarm) and off when it ends, whatever they were before;
pending then triggered doesn't toggle them. Done in the background, at most twice per camera; the capture
goes on meanwhile, and a switch the camera refuses is tried again with the capture held off it
(core/camcommand.py). Skipped in the silent alarm and visits.
"""

from __future__ import annotations

import asyncio

from .base import VigieBase
from .core import send_with_tries
from .sirens import run_each


class LedsMixin(VigieBase):
    """Camera indicator LEDs. Mixed into Vigie (vigie.py)."""

    def request_leds(self, on: bool) -> None:
        """In the background (a slow camera must not delay the countdown messages); the latest request
        replaces one still running, a repeat of the current one is ignored."""
        task = self._leds_task
        if on == self._leds_want and task is not None and not task.done():
            return
        if task is not None and not task.done():
            task.cancel()
        self._leds_want = on
        self._leds_task = self._spawn(self._leds(on), "camera LEDs")

    async def _leds(self, on: bool) -> None:
        targets = self.cfg.leds_for()
        if not targets:
            return
        word = "on" if on else "off"
        await self._log(f"💡 camera LEDs {word}: {', '.join(room for room, _ in targets)}", detail=False)
        await run_each(self._log, f"LED {word}", {room: self._led(room, entity, on) for room, entity in targets})

    async def _led(self, room: str, entity: str, on: bool) -> None:
        """A camera command (core/camcommand.py): the capture goes on, up to 3 tries with the capture held off
        the camera after a failure; still failing, it raises (`run_each` journals it)."""
        async def send() -> None:
            await self.hass.services.async_call("switch", "turn_on" if on else "turn_off",
                                                target={"entity_id": entity}, blocking=True)

        why = await send_with_tries(send, sleep=asyncio.sleep, hold=lambda: self._urgent([room]))
        if why is not None:
            raise RuntimeError(why)
