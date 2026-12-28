"""Durations as the configuration writes them: `45 d`, `2 h`, `20 min`, `30 s`, or a plain number in the setting's own
unit (seconds, but where its help says days or hours). A setting is a duration when its declared `unit` is in PLAIN."""

from __future__ import annotations

import re
from typing import Any

SECONDS = {"s": 1, "min": 60, "h": 3600, "d": 86400}  # the units a duration is written in
PLAIN = {"s": "s", "h": "h", "days": "d"}  # a setting's declared unit -> that of its plain numbers
_TEXT = re.compile(r"\s*([+-]?\d+(?:\.\d+)?)\s*(s|min|h|d)\s*")


def _whole(v: float) -> Any:
    v = round(v, 6)
    return int(v) if v == int(v) else v


def written(v: Any) -> bool:
    """Whether `v` is a duration with its unit ("20 min")."""
    return isinstance(v, str) and _TEXT.fullmatch(v) is not None


def plain(v: Any, unit: str = "s") -> Any:
    """A duration as a number in the setting's declared `unit`; anything else is left as it is, for its reader to check.
    A list's items and a mapping's values too."""
    if isinstance(v, (list, tuple)):
        return type(v)(plain(x, unit) for x in v)
    if isinstance(v, dict):
        return {k: plain(x, unit) for k, x in v.items()}
    m = _TEXT.fullmatch(v) if isinstance(v, str) else None
    return v if m is None else _whole(float(m[1]) * SECONDS[m[2]] / SECONDS[PLAIN[unit]])


def text(v: Any, unit: str = "s") -> Any:
    """A number in the setting's `unit` as a duration, in the largest unit it is a whole number of: 1200 -> "20 min",
    90 -> "90 s". What isn't a number is left as it is."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return v
    s = _whole(v * SECONDS[PLAIN[unit]])
    best = next((u for u in ("d", "h", "min") if s and s % SECONDS[u] == 0), "s")
    return f"{_whole(s / SECONDS[best])} {best}"
