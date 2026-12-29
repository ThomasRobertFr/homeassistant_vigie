"""Frigate's continuous footage: the rules, apart from Home Assistant (frigate.py runs them).

A camera with `camera.frigate` is recorded all the time by a Frigate video recorder, which Vigie asks at the configuration's
`frigate.url`; the panel's player goes through Frigate's Home Assistant integration:
- **Which Frigate camera** (`resolve`): `frigate.camera` names it; empty, it is the Frigate camera of the zone's `image`
  entity, from that entity's `camera_name` and `client_id` attributes (Frigate's camera entities have them; while the
  camera is down the entity is unavailable, without attributes: then from its registry entry, `camera_of`). The
  Frigate instance is that entity's, else the only one there is. `frigate.url` is that of the only one too, or of
  `frigate.instance` (`asked_at`).
- **Frigate's API** (`clip_path`, `still_path`): a clip of any past span, and a still frame of any past second.
  Frigate writes 10-s segments and serves only closed ones, so footage is complete only `SETTLE` s after the fact.
- **An incident's files** (`take_segments`): Frigate deletes its footage after its own retention, often sooner than an
  incident is kept, so Vigie keeps it, from `frigate.before` before the incident to its end (at most `frigate.max`), in
  `<storage.root>/footage/<incident>/`. Frigate writes each camera's footage in files of about 10 s,
  `<frigate.files>/<YYYY-MM-DD>/<HH>/<camera>/<MM.SS>.mp4` (UTC), filed in batches up to 30 s after the fact. Vigie takes
  them during the incident, and with Drive those of the backfill before it, without asking Frigate anything: hard-linked
  (copied on another disk) as `<zone>_<date>_<time>_seg.mp4`, their time kept. A file is taken once unchanged for
  `FILE_DONE` s: Frigate may still be writing it. Frigate's own files are never touched.
- **Clips instead** (`copy_windows`), for a camera whose files Vigie can't read (Frigate on another machine): once the
  incident is over, the same footage asked from Frigate, in clips of `WINDOW` s. Each clip's file time is set to a moment
  inside the incident (`file_time`), so the purge keeps it with the incident (core/retention.py's spans).
- **Privacy** (`recording_action`): a private camera (its shutter closed, or kept private by Vigie) is not recorded:
  Vigie turns its Frigate recording off while it is private and on again when it isn't (`frigate.pause_in_privacy`).
- **Frigate's detections** (`frigate.events`, `review_event`): each ended review item of the camera becomes one of its
  events, built as a camera's own recording is (mode and why `recording`, a trace: no LLM, kept
  `retention.recordings`), with `source: frigate`, what Frigate saw (`label`) and Frigate's thumbnail copied under
  `<storage.root>/frigate/<day>/` (Frigate deletes its own); the panel's ▶ plays its footage. When Frigate's own sensor
  is one of the zone's, the same detection already made an event (its check, or its pictures): the review item joins it
  (`sensor_event`, `join_review`: `frigate_id`, `frigate_label`, its thumbnail after the event's pictures) and makes none.
- **Missing footage** (`footage_minutes`, `PauseLog`): how much of each minute Frigate recorded, for the cameras' health
  (core/cam_metrics.py), kept by Vigie: Frigate forgets its own. Measured as it goes, up to the newest segment filed
  (`footage_window`: a minute can come in several parts); with nothing filed since, up to `FOOTAGE_SETTLE` s ago. A gap of up to `FOOTAGE_JOIN` s between two segments is normal. A minute in which the camera's
  Frigate recording was off (privacy, or by hand), or within `PAUSE_PAD` s of it, isn't measured: nothing is missing.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import time
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from typing import Any, Collection, Iterable, Mapping, Optional, Sequence

from .capstore import SEGMENT_SUFFIX

__all__ = ["FOOTAGE_CATCH_UP", "SEGMENTS_BEFORE", "SEGMENTS_LOOK", "SEGMENTS_SETTLE", "take_segments", "FOOTAGE_MARGIN", "FOOTAGE_SETTLE", "PauseLog", "camera_of", "footage_minutes", "footage_window",
           "recordings_path", "segments", "FrigateRef", "REVIEW_BACKFILL", "SETTLE", "WINDOW", "new_reviews", "review_event", "sensor_event", "join_review", "thumb_file", "thumb_path", "clip_name", "clip_path", "copy_rooms", "copy_start", "copy_windows",
           "file_time", "footage_dir", "recording_action", "recordings_suffix", "asked_at", "resolve", "still_path", "vod_path"]

SETTLE = 30  # s after the end of a span before Frigate serves all of its footage (10-s segments, closed ones only)
WINDOW = 300  # s of footage per copied clip (~6.5 MB in SD): a failed one is fetched again alone
FILE_DONE = 4  # s without a change before one of Frigate's files is taken
SEGMENTS_LOOK = 5  # s between two looks for new files during an incident
SEGMENTS_SETTLE = 50  # s after an incident ends before its last files are there
SEGMENTS_BEFORE = 60  # s before an incident from which its files are taken one by one (filed late, the backfill misses some)
REVIEW_MATCH = 5.0  # s around a review item in which Frigate's sensor turned on for it
REVIEW_BACKFILL = 6 * 3600  # s: at startup, the review items this recent become events (older ones: missed)
FOOTAGE_SETTLE = 40  # s without a newer segment before that time counts as missing: Frigate files its 10-s segments within ~15 s
FOOTAGE_CATCH_UP = 6 * 3600  # s measured at most after Frigate didn't answer: well under its shortest retention (a day)
FOOTAGE_JOIN = 3.0  # s between two segments that is no gap (footage.js FOOT_JOIN)
FOOTAGE_MARGIN = 60  # s asked on each side of what is measured: a gap across its edge is seen whole
PAUSE_PAD = 30  # s around a pause: Frigate drops the segment in progress, and starts again a little later
PAUSE_MIN = 5  # s: a shorter pause isn't one (the switch reads off for an instant when Home Assistant restarts)


@dataclass(frozen=True)
class FrigateRef:
    """A camera in Frigate: its Frigate instance (`client_id`, which the integration's URLs and websocket
    commands take) and its Frigate name."""
    instance: str
    camera: str

    def as_dict(self) -> dict:
        return {"instance": self.instance, "camera": self.camera}


def resolve(configured: Optional[str], image_attrs: Optional[Mapping[str, Any]],
            instances: list[str]) -> tuple[Optional[FrigateRef], str]:
    """The Frigate camera of a zone: (its FrigateRef, "") or (None, why). `configured`: `frigate.camera`;
    `image_attrs`: the state attributes of the zone's `image` entity (None: no state); `instances`: the Frigate
    instances (client ids) Home Assistant has."""
    attrs = image_attrs or {}
    own_name, own_instance = attrs.get("camera_name"), attrs.get("client_id")
    if not instances:
        return None, "no_frigate"
    if configured:
        if own_instance and str(own_instance) in instances:
            return FrigateRef(str(own_instance), configured), ""
        if len(instances) == 1:
            return FrigateRef(instances[0], configured), ""
        return None, "which_frigate"
    if not own_name or not own_instance:
        return None, "not_frigate"
    if str(own_instance) not in instances:
        return None, "no_frigate"
    return FrigateRef(str(own_instance), str(own_name)), ""


def asked_at(instance: Optional[str], ref: FrigateRef, instances: Iterable[str]) -> bool:
    """Whether `frigate.url` is the address of this camera's Frigate: `instance` (`frigate.instance`) says which one it is; unset,
    there must be only one in Home Assistant."""
    return ref.instance == instance if instance else {ref.instance, *instances} == {ref.instance}


def camera_of(unique_id: str) -> Optional[str]:
    """The Frigate name of a Frigate camera entity, from its `unique_id` (Frigate's integration: `<entry>:camera:<camera>`)."""
    _entry, kind, name = (unique_id.split(":", 2) + ["", ""])[:3]
    return name if kind == "camera" and name else None


def clip_path(camera: str, start: float, end: float) -> str:
    """Frigate's API path of a clip of continuous footage (an mp4 a plain <video> plays)."""
    return f"api/{camera}/start/{start:.0f}/end/{end:.0f}/clip.mp4"


def still_path(camera: str, t: float, height: Optional[int] = None) -> str:
    """Frigate's API path of the frame its footage has at second `t` (decoded on demand: ~0.1-0.2 s)."""
    return f"api/{camera}/recordings/{t:.0f}/snapshot.jpg" + (f"?height={int(height)}" if height else "")


def vod_path(camera: str, start: float, end: float) -> str:
    """The path (after Frigate's integration's `/api/frigate/<instance>/`, or Frigate's own root) of the HLS
    playlist of a camera's footage from `start` to `end`: its 10-s segments, gaps skipped."""
    return f"vod/{camera}/start/{start:.0f}/end/{end:.0f}/master.m3u8"


def copy_windows(start: float, end: float, before: float, most: float, window: float = WINDOW) -> list[tuple[int, int]]:
    """An incident from `start` to `end`: the spans of footage to copy, [(s, e)] in whole seconds, from `before`
    before its start, at most `most` s in all, by `window`."""
    t0 = int(start - before)
    t1 = int(min(end, t0 + most) + 0.999)
    out = []
    s = t0
    while s < t1:
        e = min(s + int(window), t1)
        out.append((s, e))
        s = e
    return out


def copy_rooms(copying: list[str], captured: set[str], test: bool) -> list[str]:
    """The cameras whose footage an ended incident copies, of those with `frigate.copy` (`copying`): all of them for a
    real incident, captured or not; for a test capture, only those it captured."""
    return [r for r in copying if not test or r in captured]


def copy_start(from_folder: Optional[float], capture_started: float) -> float:
    """When the copied footage of an incident starts (before `frigate.before`): the incident's start, from its
    folder's name; after a restart during the alarm the capture restarted later, while Frigate kept recording."""
    return min(from_folder, capture_started) if from_folder is not None else capture_started


def footage_dir(root: str, incident: str) -> str:
    """The folder of an incident's copied footage (under storage.root: Vigie's retention)."""
    return f"{root.rstrip('/')}/footage/{incident}"


def clip_name(room: str, start: float, tz: Any = None) -> str:
    """A copied clip's file name: the zone and the local time it starts (sorts in time)."""
    return f"{room}_{time.strftime('%Y%m%d_%H%M%S', _local(start, tz))}.mp4"


_SEGMENT_RE = re.compile(r"^(\d{2})\.(\d{2})\.mp4$")


def take_segments(files: str, camera: str, room: str, since: float, until: float, out: str, tz: Optional[tzinfo],
                  now: float, done: set[str]) -> list[tuple[float, str]]:
    """Executor: Frigate's files of this camera started in [since, until), not in `done` yet and complete, now also in the
    folder `out`: [(start, path there)], oldest first. A folder or file that isn't there (or no longer) is skipped."""
    found: list[tuple[float, str]] = []
    for hour in range(int(since // 3600), int(until // 3600) + 1):
        d = datetime.fromtimestamp(hour * 3600, timezone.utc)
        folder = f"{files.rstrip('/')}/{d:%Y-%m-%d}/{d:%H}/{camera}"
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for name in names:
            m, src = _SEGMENT_RE.match(name), f"{folder}/{name}"
            start = hour * 3600 + int(m[1]) * 60 + int(m[2]) if m else -1
            if not since <= start < until or src in done:
                continue
            dst = f"{out}/{room}_{time.strftime('%Y%m%d_%H%M%S', _local(start, tz))}{SEGMENT_SUFFIX}"
            try:
                st = os.stat(src)
                if now - st.st_mtime < FILE_DONE or not st.st_size:
                    continue
                if not os.path.exists(dst):
                    os.makedirs(out, exist_ok=True)
                    try:
                        os.link(src, dst)
                    except FileNotFoundError:
                        raise
                    except OSError:  # another disk, or one without hard links
                        shutil.copy2(src, dst + ".part")
                        os.replace(dst + ".part", dst)
            except OSError:
                continue  # Frigate just deleted it, or a full disk: looked at again next time
            done.add(src)
            found.append((float(start), dst))
    return found


def file_time(s: float, e: float, incident_start: float, incident_end: float) -> float:
    """The time given to a copied clip's file: its middle, held inside the incident, so the purge sees it as the
    incident's (core/retention.py, by file time)."""
    return min(max((s + e) / 2, incident_start), incident_end)


def _local(t: float, tz: Any) -> time.struct_time:
    if tz is None:
        return time.localtime(t)
    return datetime.fromtimestamp(t, tz).timetuple()


def new_reviews(items: Any, seen: set, now: float, since: float) -> list[dict]:
    """Frigate's review items (`api/review`'s answer) that become events now: ended, not seen, started after
    `since`; oldest first."""
    out = []
    for it in items if isinstance(items, list) else ():
        if not isinstance(it, dict) or not it.get("id") or it["id"] in seen or it.get("end_time") is None:
            continue
        try:
            t0 = float(it["start_time"])
        except (KeyError, TypeError, ValueError):
            continue
        if since <= t0 <= now:
            out.append(it)
    return sorted(out, key=lambda it: float(it["start_time"]))


def thumb_path(item: dict) -> Optional[str]:
    """The Frigate path (from its root) of a review item's thumbnail: `thumb_path` is where it sits on Frigate's
    disk (…/clips/review/thumb-<camera>-<id>.webp); Frigate serves its `clips/` folder."""
    p = str(item.get("thumb_path") or "")
    i = p.find("/clips/")
    return p[i + 1:] if i >= 0 and ".." not in p.split("/") else None


def thumb_file(root: str, room: str, item: dict, tz: Any = None) -> str:
    """Where Vigie keeps a review item's thumbnail: `<root>/frigate/<day>/<zone>_<HHMMSS>_<id>.webp`."""
    t = float(item["start_time"])
    day = time.strftime("%Y-%m-%d", _local(t, tz))
    safe = "".join(ch for ch in str(item["id"]) if ch.isalnum() or ch in "-.")[:40]
    return f"{root.rstrip('/')}/frigate/{day}/{room}_{time.strftime('%H%M%S', _local(t, tz))}_{safe}.webp"


def review_label(item: dict) -> str:
    """What Frigate saw in a review item: "person", "person, dog"."""
    data = item.get("data") or {}
    labels = dict.fromkeys([*(data.get("objects") or ()), *(data.get("sub_labels") or ()), *(data.get("audio") or ())])
    return ", ".join(str(x).replace("_", " ") for x in labels)


def sensor_event(item: dict, events: Iterable[dict], sensors: Collection[str]) -> Optional[dict]:
    """The event that one of Frigate's sensors (`sensors`: entities) already made for this review item: the first one
    started during it that has no review item yet. None: nothing was done about it, it becomes an event of its own."""
    t0, t1 = float(item["start_time"]), float(item.get("end_time") or item["start_time"])
    found = [e for e in events if e.get("sensor") in sensors and not e.get("frigate_id")
             and t0 - REVIEW_MATCH <= float(e.get("t") or 0) <= t1 + REVIEW_MATCH]
    return min(found, key=lambda e: float(e.get("t") or 0), default=None)


def join_review(ev: dict, item: dict, thumb: Optional[str]) -> None:
    """A review item joins the event its detection made: what Frigate saw, its thumbnail after the event's pictures."""
    ev.update({"frigate_id": str(item["id"]), "frigate_label": review_label(item)})
    if thumb:
        ev["frigate_thumb"] = thumb
        ev["frames"] = [*(ev.get("frames") or ()), thumb]


def review_event(item: dict, thumb: Optional[str], status: str) -> dict:
    """A review item -> a camera event (a camera's own recording's shape: journal, retention and report treat it so)."""
    data = item.get("data") or {}
    t0, t1 = float(item["start_time"]), float(item.get("end_time") or item["start_time"])
    return {"t": t0, "done": t1, "end": t1, "mode": "recording", "why": "recording", "status": status,
            "source": "frigate", "frigate_id": str(item["id"]), "severity": str(item.get("severity") or ""),
            "label": review_label(item), "zones": list(data.get("zones") or ()),
            "frames": [thumb] if thumb else [], "video": None, "files": [thumb] if thumb else []}


def recordings_suffix(camera: str) -> str:
    """The end of the `unique_id` of a Frigate camera's "recordings" switch (Frigate's integration: `<entry>:switch:<camera>_recordings`)."""
    return f":switch:{camera}_recordings"


def recording_action(privacy: Optional[str], recordings: Optional[str]) -> Optional[str]:
    """What to do to a Frigate camera's recordings switch so that it follows its privacy shutter: "turn_off" while the
    shutter is closed (`privacy` "on"), "turn_on" while it is open ("off"); None when it already does, or when either
    state isn't known (unavailable, unknown, missing): then nothing changes, and a recording is never cut on a doubt."""
    if privacy not in ("on", "off") or recordings not in ("on", "off"):
        return None
    want = "off" if privacy == "on" else "on"
    return None if recordings == want else f"turn_{want}"


# ---------------------------------------------------------------------------- missing footage (the cameras' health)
Span = tuple[float, float]


def recordings_path(camera: str, after: float, before: float) -> str:
    """Frigate's API path of the segments a camera has between two times."""
    return f"api/{camera}/recordings?after={after:.0f}&before={before:.0f}"


def segments(answer: Any) -> Optional[list[Span]]:
    """`recordings_path`'s answer as (start, end) spans; None when it isn't a list of segments (not an answer: an empty
    list is one, and means nothing was recorded)."""
    if not isinstance(answer, list):
        return None
    try:
        return [(float(s["start_time"]), float(s["end_time"])) for s in answer]
    except (KeyError, TypeError, ValueError):
        return None


def footage_window(cursor: float, now: float, segs: Iterable[Span] = ()) -> Optional[tuple[int, int]]:
    """What to measure now, [t0, t1): from `cursor` (the first second not measured yet) to the end of the newest segment
    filed, or to `FOOTAGE_SETTLE` s ago when it is older (nothing came since: missing). The oldest beyond
    `FOOTAGE_CATCH_UP` is given up. None: nothing yet."""
    newest = max((b for _a, b in segs), default=0.0)
    t1 = int(max(min(newest, now), now - FOOTAGE_SETTLE))
    t0 = max(math.ceil(cursor), t1 - FOOTAGE_CATCH_UP)
    return (t0, t1) if t0 < t1 else None


def footage_minutes(segs: Iterable[Span], t0: int, t1: int, paused: Sequence[Span] = ()) -> dict[int, list[int]]:
    """{minute: [s recorded, s missing]} of [t0, t1), only their part of it for its first and last minutes, from the
    segments of that span and `FOOTAGE_MARGIN` s on each side; the minutes near a pause are left out."""
    gaps: list[Span] = []
    at = float(t0 - FOOTAGE_MARGIN)
    for a, b in [*sorted(segs), (float(t1 + FOOTAGE_MARGIN),) * 2]:
        if a - at > FOOTAGE_JOIN:
            gaps.append((at, a))
        at = max(at, b)
    out = {}
    for m in range(t0 // 60 * 60, t1, 60):
        lo, hi = max(m, t0), min(m + 60, t1)
        if any(a - PAUSE_PAD < hi and b + PAUSE_PAD > lo for a, b in paused):
            continue
        missing = round(sum(max(0.0, min(b, hi) - max(a, lo)) for a, b in gaps))
        out[m] = [hi - lo - missing, missing]
    return out


class PauseLog:
    """When a camera's Frigate recording was off, from its recordings switch's states."""

    def __init__(self) -> None:
        self._off: Optional[float] = None  # off since
        self._spans: list[Span] = []

    def state(self, state: Optional[str], since: float) -> None:
        """The switch reads `state` since `since`. Neither on nor off (unavailable: Frigate or MQTT away): as before."""
        if state == "off" and self._off is None:
            self._off = since
        elif state == "on" and self._off is not None:
            if since - self._off >= PAUSE_MIN:
                self._spans.append((self._off, since))
            self._off = None

    def spans(self, now: float) -> list[Span]:
        """The pauses, the one going on up to `now`."""
        return [*self._spans, (self._off, now)] if self._off is not None else list(self._spans)

    def forget(self, before: float) -> None:
        """Drops the pauses that ended before `before`."""
        self._spans = [s for s in self._spans if s[1] >= before]
