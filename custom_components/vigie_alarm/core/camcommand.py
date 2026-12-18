"""A command to a camera (a preset move, an LED), without Home Assistant.

The capture goes on while the camera is told something: an image request and a command at the same time are
fine most of the time. A command the camera refuses or doesn't answer is tried again, up to COMMAND_TRIES
times, COMMAND_GAP s apart; from the first failure on the capture leaves the camera alone (`hold`), so the
next tries have it to themselves.
"""

from __future__ import annotations

import contextlib
from typing import AsyncContextManager, Awaitable, Callable, Optional

__all__ = ["COMMAND_TRIES", "COMMAND_GAP", "send_with_tries"]

COMMAND_TRIES = 3  # tries of one command
COMMAND_GAP = 2.0  # s between two tries


async def send_with_tries(send: Callable[[], Awaitable[None]], *, sleep: Callable[[float], Awaitable[None]],
                          hold: Callable[[], AsyncContextManager[None]], tries: int = COMMAND_TRIES,
                          gap: float = COMMAND_GAP) -> Optional[str]:
    """`send()` (raises on failure) until it works: None then, else why the last try failed. `hold()` keeps the
    capture off the camera, entered at the first failure and left at the end. A cancellation stops it at once."""
    why = "no try"
    async with contextlib.AsyncExitStack() as held:
        for n in range(tries):
            if n:
                if n == 1:
                    await held.enter_async_context(hold())
                await sleep(gap)
            try:
                await send()
                return None
            except Exception as err:  # noqa: BLE001 - a failed try, told in the answer
                why = f"{type(err).__name__}: {err}"[:160]
    return why
