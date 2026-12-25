"""One camera's image requests (capture.py's `_get`), without Home Assistant.

Nobody asking for an image is turned away because the camera is busy:
- `pick_image`: an image recent enough in memory is served as is; a request of an accepted kind
  already running or waiting is joined (one camera request, several callers, the same image);
- `CamQueue`: otherwise a new request waits its turn. One request at a time per camera; the alarm's
  requests (`high`) go before the background ones waiting (the panel, the periodic snapshots), first
  come first served within each. A background request waits at most `wait` s (QueueTimeout), unless
  an alarm request joined it meanwhile (`Req.high` set): then it waits like one.
- `lane`, `leave_alone`: which queue a kind of image waits in, and when a background request isn't made.
  By default both kinds reach the camera itself: one queue (lane "camera"), and an HD frame still running
  or a backoff of either kind holds both. With `separate` (the still images come from elsewhere, e.g. a
  video recorder that already holds the camera's stream), each kind has its own queue and only holds itself;
  an HD frame still running holds the HD lane only. An urgent action on the camera (privacy closing, a
  command retried) holds both either way.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any, AsyncIterator, Iterable, Mapping, Optional

__all__ = ["Req", "CamQueue", "QueueTimeout", "pick_image", "lane", "leave_alone"]


class QueueTimeout(Exception):
    """A background request that didn't get its turn in time (not a camera failure)."""


class Req:
    """One request to a camera, shared by everyone who joins it."""

    __slots__ = ("kind", "high", "prove", "go", "task", "sent")

    def __init__(self, kind: str, high: bool, prove: bool = False) -> None:
        self.kind = kind
        self.prove = prove  # its image must be proved live (core/live_image.py)
        self.high = high  # an alarm request (or one an alarm request joined)
        self.go: Optional[asyncio.Future] = None  # set when its turn comes
        self.task: Any = None  # the asyncio task running it (capture.py)
        self.sent: Optional[float] = None  # epoch its turn came (the camera was asked)


class CamQueue:
    """One request at a time; `high` ones first."""

    def __init__(self) -> None:
        self.running: Optional[Req] = None
        self.waiting: list[Req] = []

    @property
    def busy(self) -> bool:
        return self.running is not None or bool(self.waiting)

    def _dispatch(self) -> None:
        if self.running is not None or not self.waiting:
            return
        req = next((r for r in self.waiting if r.high), self.waiting[0])
        self.waiting.remove(req)
        self.running = req
        req.sent = time.time()
        if req.go is not None and not req.go.done():
            req.go.set_result(None)

    def _release(self, req: Req) -> None:
        if self.running is req:
            self.running = None
        self._dispatch()

    async def _acquire(self, req: Req, wait: Optional[float]) -> None:
        loop = asyncio.get_running_loop()
        req.go = loop.create_future()
        self.waiting.append(req)
        self._dispatch()
        deadline = None if wait is None else loop.time() + wait
        try:
            while not req.go.done():
                timeout = None if (req.high or deadline is None) else deadline - loop.time()
                if timeout is not None and timeout <= 0:
                    raise QueueTimeout
                await asyncio.wait({req.go}, timeout=timeout)
        except BaseException:  # timed out or cancelled: out of the line, or hand the camera on
            if req in self.waiting:
                self.waiting.remove(req)
            else:
                self._release(req)
            raise

    @contextlib.asynccontextmanager
    async def turn(self, req: Req, wait: Optional[float] = None) -> AsyncIterator[None]:
        """The camera is this request's while inside. `wait`: how long a background request waits."""
        await self._acquire(req, None if req.high else wait)
        try:
            yield
        finally:
            self._release(req)


def pick_image(mem: Mapping[str, tuple[Any, float]], inflight: Mapping[str, Req], kinds: Iterable[str],
               max_age: Optional[float], now: float, since: Optional[float] = None,
               separate: bool = False) -> Optional[tuple[str, str]]:
    """How a request for one of `kinds` is served without a new camera request:
    ("mem", kind): the newest image of these kinds in memory (`mem`: kind -> (image, epoch taken)),
    if `max_age` is given and it's at most that old; ("join", kind): a request of these kinds already
    running (preferred) or waiting; None: a new request is needed (of kinds[0], the preferred kind).
    `since` (epoch: the alarm's requests, an image taken after the event): a running request joined
    only if the camera was asked at or after it (a waiting one always is). `separate` (each kind its own
    queue): only a request of the preferred kind is joined, since a new one of it doesn't wait for the others."""
    kinds = tuple(kinds)
    if max_age is not None:
        best = max(((k, mem[k][1]) for k in kinds if k in mem), key=lambda x: x[1], default=None)
        if best is not None and now - best[1] <= max_age:
            return "mem", best[0]
    def running(r: Req) -> bool:
        return r.go is not None and r.go.done()

    live = [k for k in (kinds[:1] if separate else kinds) if k in inflight
            and not (since is not None and running(inflight[k]) and (inflight[k].sent or 0) < since)]
    for k in live:
        if running(inflight[k]):
            return "join", k
    return ("join", live[0]) if live else None


def lane(kind: str, separate: bool) -> str:
    """The queue a request of this kind waits in: "camera" (both kinds, the default), else the kind's own."""
    return kind if separate else "camera"


def leave_alone(kind: str, separate: bool, urgent: bool, hd_busy: bool, backoff_until: Mapping[str, float],
                now: float) -> bool:
    """Whether a background request (the capture, the panel) of this kind isn't made now: an urgent action on
    the camera, an HD frame given up on still running (its stream is open: on a shared lane the still images
    wait too), or a backoff (on a shared lane, the still images' backoff holds the HD frames too)."""
    if urgent or now < backoff_until.get(kind, 0.0):
        return True
    if separate:
        return kind == "hd" and hd_busy
    return hd_busy or (kind == "hd" and now < backoff_until.get("direct", 0.0))
