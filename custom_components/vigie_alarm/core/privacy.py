"""Camera privacy's steps (privacy.py runs them), without Home Assistant.

- Opening (arming): a shutter already open is left alone, and its camera moves to its normal preset at once;
  a closed one (or one whose switch doesn't answer) opens, and the camera moves 5 s later (`open_steps`).
  The capture goes on meanwhile: an image taken while the camera turns is fine.
- A preset move (`move_preset`) is a camera command (camcommand.py: up to 3 tries, the capture held off the
  camera from the first failure). A Tapo's preset select only sends a preset it knows (it just logs an unknown
  one, as if it had moved): a preset missing from the select's options refreshes the select, then counts as
  a failed try. The answer says why the last try failed.
"""

from __future__ import annotations

from typing import AsyncContextManager, Awaitable, Callable, Iterable, Optional

from .camcommand import send_with_tries

__all__ = ["SHUTTER_WAIT", "open_steps", "move_preset"]

SHUTTER_WAIT = 5.0  # s: a shutter that just opened, before the camera can move


def open_steps(switch_state: Optional[str], move: bool) -> tuple[bool, bool]:
    """Opening one camera: (turn its privacy switch off, wait SHUTTER_WAIT before the move). `switch_state`: the
    switch's HA state; only "off" (open) is left alone. `move`: the camera goes to its normal preset."""
    close = switch_state != "off"
    return close, close and move


async def move_preset(preset: str, *, options: Callable[[], Iterable[str]], refresh: Callable[[], Awaitable[None]],
                      send: Callable[[], Awaitable[None]], sleep: Callable[[float], Awaitable[None]],
                      hold: Callable[[], AsyncContextManager[None]]) -> Optional[str]:
    """Move one camera to `preset`: None once the camera took the command, else why the last try failed.
    `options()`: the presets its select knows now; `refresh()`: re-read them from the camera; `send()`: the move
    (raises on failure); `hold()`: keeps the capture off the camera."""
    async def attempt() -> None:
        if preset not in options():
            await refresh()
            if preset not in options():
                raise LookupError(f"preset {preset!r} unknown to the camera")
        await send()

    return await send_with_tries(attempt, sleep=sleep, hold=hold)
