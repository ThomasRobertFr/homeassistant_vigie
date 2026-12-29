"""Vigie's own ping of the cameras: when a camera counts as down.

The HA layer (ping.py) sends one ping per camera every PING_EVERY s, no answer within PING_TIMEOUT s being a lost
one, and feeds the outcomes here. A camera is down after LOST_PINGS lost in a row, up again at the first answer: a
single ping lost on a busy Wi-Fi is no news. What follows a camera down (the tampering alert after
`tamper.lost_after`) is the engine's.
"""

from __future__ import annotations

import re
from typing import Iterable, Optional

__all__ = ["PING_EVERY", "PING_TIMEOUT", "LOST_PINGS", "PingWatch", "signal_dbm"]

PING_EVERY = 5  # s
PING_TIMEOUT = 2  # s
LOST_PINGS = 3
HOST_RE = re.compile(r"[A-Za-z0-9_.:-]+")


def signal_dbm(state: Optional[str]) -> Optional[int]:
    """A signal sensor's state in dBm. None: no number, or not dBm (a percentage is never negative)."""
    try:
        v = round(float(state or ""))
    except (ValueError, OverflowError):
        return None
    return v if -120 <= v < 0 else None


class PingWatch:
    """Each camera up or down, from its pings one after the other."""

    def __init__(self, rooms: Iterable[str]) -> None:
        self.lost = {r: 0 for r in rooms}  # pings lost in a row
        self.up: dict[str, bool] = {}  # room -> its last state (absent: not known yet)
        self.since: dict[str, float] = {}

    def result(self, room: str, answered: bool, now: float) -> Optional[bool]:
        """One ping's outcome -> the camera's new state when it changed (or is known for the first time)."""
        self.lost[room] = 0 if answered else self.lost.get(room, 0) + 1
        if not answered and self.lost[room] < LOST_PINGS:
            return None
        if self.up.get(room) is answered:
            return None
        self.up[room], self.since[room] = answered, now
        return answered
