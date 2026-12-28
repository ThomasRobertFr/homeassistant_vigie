"""Camera privacy's decisions and steps (privacy.py runs them), without Home Assistant.

- Which cameras watch (`watch_situation`, `watches`): the alarm's situation (disarmed, home_and_night, away, vacation,
  visit) against each camera's `privacy.watch_during`; all of them while the alarm goes off (triggered). A visit wins over the mode; the
  exit delay follows the mode being armed, the entry countdown the armed mode. House privacy off: every camera
  watches. The engine asks for a new look (commands.Privacy) whenever the situation changes.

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
from .const import ARMED_VACATION, ARMING, DISARMED, NIGHT_MODES, PENDING, TRIGGERED

__all__ = ["SHUTTER_WAIT", "open_steps", "move_preset", "watch_situation", "watches", "privacy_plan"]

_VISIT_STATE = "armed_custom_bypass"  # the alarm panel shows a visit so


def watch_situation(state: Optional[str], arm_mode: Optional[str], visitor: bool) -> str:
    """The alarm's situation for the cameras' privacy (config.WATCH_SITUATIONS, or `triggered`)."""
    if state == TRIGGERED:
        return "triggered"
    if state in (None, DISARMED):
        return "disarmed"
    if visitor or state == _VISIT_STATE:
        return "visit"
    mode = arm_mode if state in (ARMING, PENDING) else state
    if mode in NIGHT_MODES:
        return "home_and_night"
    return "vacation" if mode == ARMED_VACATION else "away"


def watches(watch_during: Iterable[str], situation: str, house_privacy: bool) -> bool:
    """A camera Vigie drives watches now (else it is private)."""
    return not house_privacy or situation == "triggered" or situation in watch_during


def privacy_plan(cams: Iterable[tuple[str, Iterable[str], Optional[bool]]], prev: Optional[str], situation: str,
                 house_privacy: bool, unknown: bool = True, switched: bool = False) -> tuple[list[str], list[str]]:
    """The cameras Vigie drives to make private and to open: (close, open), their keys. `cams`: (key,
    watch_during, private now: True, False or None when not known). A camera already as wanted is left alone,
    except that at an arming (`prev` disarmed) one watching goes back to its normal preset. A camera whose
    privacy isn't known is set as wanted, or left alone with `unknown` False (a restart: its switch may not be
    there yet). House privacy off, a disarm or a restart while disarmed changes nothing: a camera closed by hand
    stays closed while someone is home, until the next arming. `switched`: house privacy was just turned on or off,
    and turning it off does open them."""
    if not house_privacy and situation == "disarmed" and not switched:
        return [], []
    arming = prev == "disarmed" and situation != "disarmed"
    close, open_ = [], []
    for key, watch_during, now in cams:
        if now is None and not unknown:
            continue
        if watches(watch_during, situation, house_privacy):
            if now is not False or arming:
                open_.append(key)
        elif now is not True:
            close.append(key)
    return close, open_

SHUTTER_WAIT = 5.0  # s: a shutter that just opened, before the camera can move


def open_steps(switch_state: Optional[str], move: bool, shutter: bool = True) -> tuple[bool, bool]:
    """Opening one camera: (turn its privacy switch off, wait SHUTTER_WAIT before the move). `switch_state`: the
    switch's HA state; only "off" (open) is left alone. `move`: the camera goes to its normal preset. `shutter`
    False: a camera Vigie keeps private itself, nothing to wait for."""
    close = switch_state != "off"
    return close, close and move and shutter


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
