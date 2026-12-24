"""Camera health over time: every image request and capture slot, counted per camera and per minute, kept in
day files and read back in bins for the panel's Camera health card and the camera timelines.

`CamMetrics` holds the minute in progress. The HA layer feeds it (capture.py: each request's outcome and duration,
each capture slot not taken; listeners.py: the camera pings) and, every minute, takes the finished minutes
(`take`) and appends them to `<storage.root>/metrics/<YYYY-MM-DD>.jsonl` (local day of the minute), one JSON line
each: `{"t": minute start (epoch s), "c": {room: bucket}}`. A line is written every minute Vigie runs, even with no
camera in it: a minute without a line is a minute Vigie wasn't running ("no data", not a failure).
What is only known later (Frigate's footage, frigate.py) comes in a second line for the same minute, `{"t": …, "late":
{room: bucket}}` (`late_lines`): its buckets add to the minute's, and it says nothing about Vigie running.

A bucket (only its non-zero keys):
- `d`, `h`: direct and HD requests [ok, failed]; `dt`, `ht`: their successful durations, a histogram over
  DUR_EDGES (counts per bucket, trailing zeros dropped);
- `p`, `s`, `m`: capture slots not taken: private (privacy on, not an error), skipped (backoff, an urgent action,
  an HD frame still running), missed (a slow request ran past them);
- `x`: minutes the camera's ping said it was down (at any moment of the minute);
- `e`: failures by class (`error_class`): timeout, empty, hd_busy, else the exception's type;
- `f`: s of Frigate footage [recorded, missing] (cameras with `frigate`; none where it wasn't measured);
- `n` (in bins only): minutes with any of the above but `f`.

`read_health` bins the files between two times: per bin the minutes Vigie ran (`run`) and each camera's bucket,
plus each camera's total. A finished day is binned by the hour once and kept in memory (`HealthCache`): the long
ranges then read no file but today's. The day files go after `retention.metrics` (core/retention.py).
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
from bisect import bisect_left
from datetime import date, datetime, timedelta, tzinfo
from typing import Any, Iterable, Optional

__all__ = ["CamMetrics", "HealthCache", "DUR_EDGES", "MAX_BINS", "error_class", "merge_bucket", "metrics_file",
           "append_lines", "late_lines", "read_health", "parse_day_file", "METRICS_RE"]

DUR_EDGES = (0.15, 0.25, 0.4, 0.6, 1, 1.5, 2, 2.5, 3, 4, 6, 10)  # s: each histogram bucket's upper edge (last: more)
MAX_BINS = 1500
METRICS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.jsonl$")
_GAP_FILL = 60  # finished minutes written at most at once (HA stalled meanwhile): older ones stay "no data"

Bucket = dict[str, Any]


def error_class(err: str) -> str:
    """A failure's class, from the error text capture.py keeps."""
    if err == "timeout":
        return "timeout"
    if "empty image" in err:
        return "empty"
    if "previous HD frame still running" in err:
        return "hd_busy"
    return (err.split(":", 1)[0].strip() or "other")[:40]


def _hist_add(hist: list[int], secs: float) -> None:
    i = bisect_left(DUR_EDGES, secs)
    while len(hist) <= i:
        hist.append(0)
    hist[i] += 1


def _add_list(into: list[int], other: list[int]) -> None:
    while len(into) < len(other):
        into.append(0)
    for i, v in enumerate(other):
        into[i] += v


def merge_bucket(into: Bucket, b: Bucket) -> None:
    """Adds bucket `b` to `into` (counts summed, histograms and error classes merged)."""
    for k, v in b.items():
        if isinstance(v, list):
            _add_list(into.setdefault(k, []), v)
        elif isinstance(v, dict):
            e = into.setdefault(k, {})
            for c, n in v.items():
                e[c] = e.get(c, 0) + n
        else:
            into[k] = into.get(k, 0) + v


class CamMetrics:
    """The minute in progress, per camera. Times are epoch seconds; a minute is named by its start."""

    def __init__(self, now: float) -> None:
        self.t = int(now // 60 * 60)
        self.cur: dict[str, Bucket] = {}
        self.down: set[str] = set()
        self._done: list[dict] = []

    def _b(self, room: str, now: float) -> Bucket:
        self._roll(now)
        return self.cur.setdefault(room, {})

    def request(self, room: str, kind: str, secs: float, err: Optional[str], now: float) -> None:
        """One image request's outcome: `kind` direct or hd, `err` None when it worked."""
        b, k = self._b(room, now), "d" if kind == "direct" else "h"
        cnt = b.setdefault(k, [0, 0])
        if err is None:
            cnt[0] += 1
            _hist_add(b.setdefault(k + "t", []), secs)
        else:
            cnt[1] += 1
            e = b.setdefault("e", {})
            c = error_class(err)
            e[c] = e.get(c, 0) + 1

    def slot(self, room: str, what: str, now: float, n: int = 1) -> None:
        """Capture slots not taken: `what` private, skipped or missed."""
        if n > 0:
            b, k = self._b(room, now), {"private": "p", "skipped": "s", "missed": "m"}[what]
            b[k] = b.get(k, 0) + n

    def ping(self, room: str, up: bool, now: float) -> None:
        """The camera's ping changed: a minute it is down in at any moment counts as down."""
        self._roll(now)
        if up:
            self.down.discard(room)
        else:
            self.down.add(room)
            self.cur.setdefault(room, {})["x"] = 1

    def _roll(self, now: float) -> None:
        t = int(now // 60 * 60)
        if t <= self.t:
            return
        self._done.append({"t": self.t, "c": self.cur})
        start = max(self.t + 60, t - _GAP_FILL * 60)
        for m in range(start, t, 60):  # minutes without a call (HA busy): written, with only the pings in them
            self._done.append({"t": m, "c": {r: {"x": 1} for r in self.down}})
        self.t = t
        self.cur = {r: {"x": 1} for r in self.down}

    def take(self, now: float) -> list[dict]:
        """The minutes finished by `now` not taken yet, oldest first (the lines to write)."""
        self._roll(now)
        done, self._done = self._done, []
        return done

    def current(self) -> list[dict]:
        """The minutes not written yet: those finished and not taken, then the one in progress."""
        return [*self._done, {"t": self.t, "c": self.cur}]


def late_lines(key: str, minutes: dict[str, dict[int, Any]]) -> list[dict]:
    """The lines of what was measured after the fact: `minutes` {room: {minute: value}}, under `key` in the buckets."""
    by: dict[int, dict[str, Bucket]] = {}
    for room, values in minutes.items():
        for t, v in values.items():
            by.setdefault(t, {})[room] = {key: v}
    return [{"t": t, "late": rooms} for t, rooms in sorted(by.items())]


# ---------------------------------------------------------------------------- the files
def metrics_file(root: str, t: float, tz: tzinfo) -> str:
    return os.path.join(root, datetime.fromtimestamp(t, tz).strftime("%Y-%m-%d") + ".jsonl")


def append_lines(root: str, lines: list[dict], tz: tzinfo) -> None:
    """Executor: appends each minute to its day's file."""
    by: dict[str, list[str]] = {}
    for line in lines:
        by.setdefault(metrics_file(root, line["t"], tz), []).append(json.dumps(line, separators=(",", ":")))
    os.makedirs(root, exist_ok=True)
    for path, rows in by.items():
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(rows) + "\n")


def parse_day_file(path: str) -> list[dict]:
    """A day file's minutes; a damaged line (a write cut short) is skipped."""
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for row in f:
                try:
                    line = json.loads(row)
                    if isinstance(line, dict) and isinstance(line.get("t"), (int, float)) \
                            and isinstance(line.get("late" if "late" in line else "c"), dict):
                        out.append(line)
                except ValueError:
                    continue
    except OSError:
        return []
    return out


Record = tuple[float, int, dict[str, Bucket]]  # (start, minutes Vigie ran in it, {room: bucket with n})


def _minute_records(lines: Iterable[dict]) -> list[Record]:
    return [(line["t"], 0, line["late"]) if "late" in line
            else (line["t"], 1, {r: {**b, "n": 1} for r, b in line["c"].items()}) for line in lines]


def _hourly(lines: Iterable[dict]) -> list[Record]:
    hours: dict[int, tuple[list[int], dict[str, Bucket]]] = {}
    for t, run, rooms in _minute_records(lines):
        h = hours.setdefault(int(t // 3600 * 3600), ([0], {}))
        h[0][0] += run
        for r, b in rooms.items():
            merge_bucket(h[1].setdefault(r, {}), b)
    return [(t, run[0], rooms) for t, (run, rooms) in sorted(hours.items())]


class HealthCache:
    """Finished days binned by the hour: {path: ((size, mtime), records)}. Today's file is read each time."""

    def __init__(self) -> None:
        self.days: dict[str, tuple[tuple[int, float], list[Record]]] = {}
        self._lock = threading.Lock()  # read_health runs in the executor: two panels can ask at once

    def hourly(self, path: str) -> list[Record]:
        try:
            st = os.stat(path)
        except OSError:
            with self._lock:
                self.days.pop(path, None)
            return []
        key = (st.st_size, st.st_mtime)
        with self._lock:
            hit = self.days.get(path)
        if hit is None or hit[0] != key:
            hit = (key, _hourly(parse_day_file(path)))  # outside the lock: the same day parsed twice at worst
            with self._lock:
                self.days[path] = hit
        return hit[1]

    def forget_missing(self) -> None:
        with self._lock:
            paths = list(self.days)
        gone = [p for p in paths if not os.path.exists(p)]
        with self._lock:
            for path in gone:
                self.days.pop(path, None)


def _days(since: float, until: float, tz: tzinfo) -> list[date]:
    d0, d1 = datetime.fromtimestamp(since, tz).date(), datetime.fromtimestamp(until, tz).date()
    return [d0 + timedelta(days=i) for i in range((d1 - d0).days + 1)]


def read_health(root: str, tz: tzinfo, since: float, until: float, step: int, now: float,
                live: list[dict], cache: Optional[HealthCache] = None) -> dict:
    """Executor: the bins of [since, until) `step` s each (a multiple of 60; at most MAX_BINS of them).
    `live`: the minutes not written yet (CamMetrics.current). {since, step, edges, run: [minutes Vigie ran per
    bin], rooms: {room: [bucket or None per bin]}, total: {room: bucket}}."""
    if step < 60 or step % 60:
        raise ValueError("step: a multiple of 60 s")
    n = math.ceil((until - since) / step)
    if n < 1 or n > MAX_BINS:
        raise ValueError(f"between 1 and {MAX_BINS} bins")
    if cache is not None:
        cache.forget_missing()  # the days purged meanwhile
    hourly = cache is not None and step % 3600 == 0 and since % 3600 == 0
    today = datetime.fromtimestamp(now, tz).date()
    live_t = {line["t"] for line in live}
    records: list[Record] = []
    for d in _days(since, until, tz):
        path = os.path.join(root, d.isoformat() + ".jsonl")
        if hourly and d < today and cache is not None:
            records += cache.hourly(path)
        else:
            records += _minute_records(line for line in parse_day_file(path)
                                       if "late" in line or line["t"] not in live_t)
    records += _minute_records(live)
    run = [0] * n
    rooms: dict[str, list[Optional[Bucket]]] = {}
    total: dict[str, Bucket] = {}
    for t, ran, cams in records:
        if t < since or t >= until:
            continue
        i = int((t - since) // step)
        run[i] += ran
        for r, b in cams.items():
            bins = rooms.setdefault(r, [None] * n)
            cell = bins[i]
            if cell is None:
                cell = bins[i] = {}
            merge_bucket(cell, b)
            merge_bucket(total.setdefault(r, {}), b)
    return {"since": since, "step": step, "edges": list(DUR_EDGES), "run": run, "rooms": rooms, "total": total}
