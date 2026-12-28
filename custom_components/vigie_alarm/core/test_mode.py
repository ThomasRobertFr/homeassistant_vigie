"""Test mode: the alarm works as usual, but the alert groups are never told and the noise is limited. Pure.

For a new installation (the alarm really arms, for days, without waking the neighbours), and to see a whole alarm on
purpose: a test alarm (drill.py) and simulated events (testing.py) are only possible while it is on. It never ends by
itself. On after a first installation. Off, everything sounds, always loud.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = ["NOISE_NONE", "NOISE_VOICE", "NOISE_QUIET", "NOISES", "TestMode"]

NOISE_NONE = "none"  # nothing sounds
NOISE_VOICE = "voice"  # the spoken messages and the chimes; the sirens and the alarm sounds are muted
NOISE_QUIET = "quiet"  # everything, the speakers' alarm sound being the quiet file
NOISES = (NOISE_NONE, NOISE_VOICE, NOISE_QUIET)


@dataclass(frozen=True)
class TestMode:
    __test__ = False  # not a test class, for pytest

    on: bool = True
    noise: str = NOISE_VOICE  # one of NOISES; kept while it is off, for the next time

    @property
    def sirens(self) -> bool:
        """The sirens and the alarm sounds really sound."""
        return not self.on or self.noise == NOISE_QUIET

    @property
    def voice(self) -> bool:
        """The spoken messages and the chimes are heard."""
        return not self.on or self.noise != NOISE_NONE

    def dump(self) -> dict:
        return {"on": self.on, "noise": self.noise}

    @classmethod
    def load(cls, data: Any, sounds_on: Any = None) -> "TestMode":
        """From the Store. `sounds_on`: what 2.4.0 and before kept instead; its sounds off are test mode, the voice heard."""
        if isinstance(data, dict) and isinstance(data.get("on"), bool):
            return cls(data["on"], data["noise"] if data.get("noise") in NOISES else NOISE_VOICE)
        return cls(not sounds_on) if isinstance(sounds_on, bool) else cls()
