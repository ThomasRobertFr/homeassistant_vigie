"""Is this image live? And which cameras have none (no Home Assistant import; capture.py and sources.py run it).

A video recorder (Frigate) keeps answering when a camera's stream stops, or when it is stuck itself: its last frame, then
an older preview, then a "no frames" picture, each time the same one, as a success. Taken for live, such an image says
"nobody" of a room someone is in. So:
- **a still image must be a picture** (`is_picture`): an error's text isn't one;
- **a frozen image is a failure** (`LiveCheck`): the bytes of a live one change all the time (its clock, its noise), if not
  within a second. The same bytes as an image received FROZEN_AFTER s before or more: frozen. In doubt (the first image,
  after a failure, after privacy, or a request that must be sure: `prove`), another one is asked PROVE_WAITS s later: it
  must differ. A frozen camera is live again the same way: one change is only the recorder going from its last frame to a
  preview;
- for the cameras whose `image` is Frigate's (`camera.frozen` says otherwise): some integrations keep a still on purpose.

`SourceWatch`: from where each camera's images come (its `image`, only its `fallback` or HD frames, nowhere), for how
long, and what to say about it while armed.
"""

from __future__ import annotations

import hashlib
from typing import Collection, Mapping, Optional

__all__ = ["is_picture", "LiveCheck", "SourceWatch", "PROVE_WAITS", "FROZEN_AFTER", "blind_after", "BACKUP_AFTER", "SOURCE_GRACE",
           "SOURCE_IMAGE", "SOURCE_BACKUP", "SOURCE_BLIND"]

FROZEN_AFTER = 5.0  # s: the same bytes as an image received this long before: frozen
PROVE_WAITS = (1.1, 1.5)  # s before each other image asked in doubt: over a second, for the camera's clock to change
CHANGE_WITHIN = 10.0  # s: an image that differs from one looked at this recently is proved by it
STALE_MARGIN = 1.0  # s after an image's first appearance: its copies saved since are frozen ones
STALE_SLACK = 0.5  # s after an image was last taken for a live one: its copies are saved by then
BLIND_AFTER = 60  # s without any live image: Vigie doesn't see there. At least (`blind_after`)
BLIND_PACES = 2.5  # that many times the pace its images come at, for a slow capture: two missed ones
BACKUP_AFTER = 90  # s without its `image` before it is a problem: Frigate restarts in about 50 s
SOURCE_GRACE = 90  # s after a start, or a camera leaving privacy, before its images are judged

SOURCE_IMAGE, SOURCE_BACKUP, SOURCE_BLIND = "image", "backup", "blind"

OK, DOUBT, FROZEN = "ok", "doubt", "frozen"


def blind_after(pace: float) -> float:
    """How long without any live image before Vigie doesn't see there, with one expected every `pace` s."""
    return max(BLIND_AFTER, BLIND_PACES * pace)


def is_picture(data: Optional[bytes]) -> bool:
    """These bytes are a picture (JPEG, PNG, GIF or WebP), not the text of an error."""
    b = data or b""
    return b[:3] == b"\xff\xd8\xff" or b[:4] == b"\x89PNG" or b[:4] == b"GIF8" or (b[:4] == b"RIFF" and b[8:12] == b"WEBP")


class LiveCheck:
    """One camera's still images: live or frozen."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        """Nothing known (a start, privacy): the next image must be proved."""
        self.digest = b""
        self.since = 0.0  # epoch the last image was first received
        self.served = 0.0  # epoch it was last taken for a live one
        self.frozen = False
        self.doubt = True
        self.looked = 0.0  # epoch of the last image looked at
        self.changed = False  # the last one differed from one received shortly before: live for sure

    def differs(self, data: bytes) -> bool:
        return hashlib.sha1(data).digest() != self.digest

    def look(self, data: bytes, now: float) -> str:
        """A new image: "ok", "doubt" (ask another one) or "frozen"."""
        recent, self.looked = now - self.looked <= CHANGE_WITHIN, now
        self.changed = False
        if self.differs(data):
            self.changed = recent and not (self.doubt or self.frozen)
            self.digest, self.since = hashlib.sha1(data).digest(), now
            return self._answer(self.doubt or self.frozen, now)
        if self.frozen or now - self.since >= FROZEN_AFTER:
            self.frozen = True
            return FROZEN
        return self._answer(self.doubt, now)

    def _answer(self, doubt: bool, now: float) -> str:
        if doubt:
            return DOUBT
        self.served = now
        return OK

    def proved(self, data: bytes, now: float) -> None:
        """An image that differs from the one just before: live."""
        self.digest, self.since, self.looked, self.served = hashlib.sha1(data).digest(), now, now, now
        self.frozen = self.doubt = False

    def stale_span(self) -> tuple[float, float]:
        """The images saved in this span are copies of a frozen one: from soon after it first came to the last time it was
        taken for a live one. Those saved later come from elsewhere (`fallback`)."""
        return self.since + STALE_MARGIN, self.served + STALE_SLACK


class SourceWatch:
    """The cameras without their usual image. `update` is called every few seconds."""

    def __init__(self) -> None:
        self._bad: dict[str, float] = {}  # camera -> since when its `image` gives nothing
        self.backup: set[str] = set()  # without their `image` for BACKUP_AFTER s, seen another way
        self.blind: set[str] = set()  # no live image from anywhere
        self.recorder = False  # Frigate itself: two of its cameras or more at once
        self._told_blind: set[str] = set()
        self._told_recorder: set[str] = set()  # the cameras Frigate was told down for

    def update(self, sources: Mapping[str, str], recorded: Collection[str], armed: bool, now: float) -> list[tuple[str, list[str]]]:
        """`sources`: camera -> SOURCE_* now, without those not to judge (private, just started, unreachable: told
        elsewhere). `recorded`: those whose `image` is Frigate's. What to tell: [(notification kind, zones)]."""
        self._bad = {r: self._bad.get(r, now) for r, s in sources.items() if s != SOURCE_IMAGE}
        late = {r for r, t in self._bad.items() if now - t >= BACKUP_AFTER}
        self.blind = {r for r, s in sources.items() if s == SOURCE_BLIND}
        self.backup = late - self.blind
        down = [r for r in self._bad if r in recorded and r in late]
        self.recorder = len(down) >= 2 or (self.recorder and bool(down))
        if not armed:
            self._told_blind, self._told_recorder = set(), set()
            return []
        out: list[tuple[str, list[str]]] = []
        if self.recorder:
            if not self._told_recorder:
                out.append(("frigate_down", sorted(down)))
            self._told_recorder |= set(down)
        elif self._told_recorder and not any(r in recorded for r in self._bad):
            # back once one of them is seen live: gone private or offline, they say nothing of Frigate
            back = sorted(r for r in self._told_recorder if sources.get(r) == SOURCE_IMAGE)
            if back:
                self._told_recorder = set()
                out.append(("frigate_back", back))
        if self.blind - self._told_blind:
            self._told_blind |= self.blind
            out.append(("camera_blind", sorted(self.blind)))
        elif self._told_blind and not self.blind:
            back = sorted(self._told_blind & set(sources))
            self._told_blind = set()
            if back:  # else they went private: nothing to say
                out.append(("camera_sees", back))
        return out
