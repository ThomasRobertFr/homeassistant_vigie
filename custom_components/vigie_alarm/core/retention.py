"""How long camera pictures and journal entries are kept (the configuration's `retention:`, core/config.py's Retention).

Capture images (core/capstore.py), by age:
- up to `full` (1 h): all of them;
- up to `thin_until` (24 h): one per camera per `thin_every` (30 min): the first HD frame of each such
  stretch, else its first image (a camera without HD frames);
- up to `keep` (45 days): only those an event points to (`protected`: the journal's paths) and those of an
  incident or a hazard (`spans`: from the backfill before it to its end, what went to its Drive folder); those of a visit
  (from the backfill before it to its end) only up to `visit` (15 days);
- after `keep`: none.

Vigie's other files (`own_files`: person checks, checks, door pictures): kept while `protected` or in
a span, else up to `thin_until`; after `keep`, none. A camera's own recordings, as Vigie took them into its folder
(`zones.<name>.camera.recordings`, core/recordings.py; `recording`): up to `recordings` (7 days), longer only in a span.
Only files Vigie wrote are ever deleted or counted, known by their folder and their name: any other in `storage.root`, and a
camera's upload folder, are left alone.
An incident's copied Frigate footage (`footage/<incident>/`, core/frigate.py) is dated inside the incident, so it
goes with the incident.

The journal (sessions, events outside them, camera events, Gemini calls) is kept `keep`; the cameras'
recording events `recordings`.

The cameras' health files (core/cam_metrics.py: `<root>/metrics/<YYYY-MM-DD>.jsonl`): a day's file goes once the
day ended more than `metrics` (30 days) ago.

Drive (drive.cleanup): Vigie's sub-folders, by the date in their name: an incident's or a test alarm's
(`incident_` / `drill_` / `hazard_` + date) after `keep`, a visit's (`visit_`) after `visit`, the others (test captures `test_`, garden checks
`garden_`) after `thin_until`. Others (`tests`) are left alone.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import time
from datetime import datetime, timezone, tzinfo
from typing import Any, Iterable, Iterator, Optional, Sequence

from .cam_metrics import METRICS_RE
from .capstore import _DAY_RE, parse_image_name
from .config import Retention
from .recordings import clip_time

_LOGGER = logging.getLogger(__package__)

__all__ = ["capture_deletions", "file_deletion", "in_spans", "media_paths", "drive_folder_expired",
           "metrics_expired", "own_files", "foreign_file", "purge_files", "storage_usage", "STORAGE_CATEGORIES"]

DAY = 86400


Span = tuple  # (t0, t1): an incident's, kept to retention.keep; (t0, t1, max_age): a visit's, retention.visit


def in_spans(t: float, spans: Sequence[Span], now: Optional[float] = None) -> bool:
    """Whether `t` is in a span that still protects it: an incident's (t0, t1) until `keep`; a visit's
    (t0, t1, max_age) only while `t` is younger than max_age (`now` given)."""
    for sp in spans:
        if sp[0] <= t <= sp[1] and (len(sp) < 3 or now is None or now - t <= sp[2]):
            return True
    return False


def capture_deletions(images: Iterable[tuple[int, bool]], now: float, rules: Retention,
                      protected: set[int], spans: Sequence[Span]) -> list[int]:
    """One camera's capture images [(ms, hd)] -> the times (ms) of those to delete."""
    imgs = sorted(images)
    kept_in_bucket: dict[int, tuple[int, bool]] = {}  # bucket -> the image kept for it (thinned zone)
    for ms, hd in imgs:
        age = now - ms / 1000
        if not rules.full < age <= rules.thin_until:
            continue
        b = int(ms / 1000 // rules.thin_every)
        cur = kept_in_bucket.get(b)
        if cur is None or (hd and not cur[1]):
            kept_in_bucket[b] = (ms, hd)
    thin_keep = {ms for ms, _ in kept_in_bucket.values()}
    out = []
    for ms, _hd in imgs:
        t = ms / 1000
        age = now - t
        if age > rules.keep:
            out.append(ms)
        elif age <= rules.full or ms in protected or in_spans(t, spans, now):
            continue
        elif age <= rules.thin_until and ms in thin_keep:
            continue
        else:
            out.append(ms)
    return out


def file_deletion(t: float, now: float, rules: Retention, protected: bool, spans: Sequence[Span],
                  recording: bool = False) -> bool:
    """Whether a file other than a capture image goes (`t`: when it was written)."""
    age = now - t
    if age > rules.keep:
        return True
    if in_spans(t, spans, now):
        return False
    if recording:
        return age > rules.recordings
    return not protected and age > rules.thin_until


def metrics_expired(name: str, now: float, rules: Retention, tz: tzinfo) -> Optional[bool]:
    """Whether a health day file goes: its day ended more than retention.metrics ago. None: not such a file."""
    m = METRICS_RE.match(name)
    if m is None:
        return None
    try:
        day = datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=tz)
    except ValueError:
        return None
    return now - (day.timestamp() + DAY) > rules.metrics  # the day's end, within an hour across a DST change


def media_paths(obj: object, out: set[str] | None = None, prefix: str = "/media/") -> set[str]:
    """Every string under `prefix` in a journal structure (dicts, lists): the pictures it points to."""
    if out is None:
        out = set()
    stack = [obj]
    while stack:
        o = stack.pop()
        if isinstance(o, str):
            if o.startswith(prefix):
                out.add(o)
        elif isinstance(o, dict):
            stack.extend(o.values())
        elif isinstance(o, (list, tuple)):
            stack.extend(o)
        elif hasattr(o, "__iter__") and not isinstance(o, (bytes, bytearray)):
            stack.extend(list(o))  # type: ignore[call-overload]  # deques
    return out


_DRIVE_RE = re.compile(r"^(?P<kind>incident|drill|hazard|visit|test|garden)_(?P<day>\d{8})(?:_\d{6})?$")


def drive_folder_expired(name: str, now: float, rules: Retention, tz: tzinfo) -> Optional[bool]:
    """Whether Vigie's Drive sub-folder `name` is past its time (None: not one of its dated folders)."""
    m = _DRIVE_RE.match(name)
    if not m:
        return None
    try:
        day = datetime.strptime(m["day"], "%Y%m%d")
    except ValueError:
        return None
    end_of_day = day.replace(tzinfo=tz).timestamp() + DAY
    keep = (rules.keep if m["kind"] in ("incident", "drill", "hazard") else rules.visit if m["kind"] == "visit"
            else rules.thin_until)
    return now - end_of_day > keep


def _rmdir_if_empty(path: str) -> None:
    try:
        os.rmdir(path)
    except OSError:
        pass  # not empty (or gone)


# Vigie's files under storage.root, but the capture's (core/capstore.py) and the health's (core/cam_metrics.py): each
# sub-folder, and the names in it.
_ROOM = r"[a-z0-9_]+"
_PICTURE_RE = re.compile(rf"^{_ROOM}_(\d{{8}})_\d{{6}}(?:_\d{{6}})?_(?:hd|trace|door_\d|\d{{1,2}})(?:_hd)?\.jpg$")  # person checks, doors
_FOOTAGE_RE = re.compile(rf"^{_ROOM}_\d{{8}}_\d{{6}}(?:_seg)?\.mp4(?:\.part)?$")  # core/frigate.py
_THUMB_RE = re.compile(rf"^{_ROOM}_\d{{6}}_[A-Za-z0-9.-]+\.webp(?:\.part)?$")
_ARCHIVE_RE = re.compile(r"^(?:incident|drill|hazard|visit|test)_\d{8}_\d{6}_[a-z_]+_\d{8}_\d{4,6}\.tar\.gz$")  # resend.py
_TEST_RE = re.compile(r"^drive_test_\d{8}_\d{6}\.txt$")
OWN_FOLDERS = ("capture", "clips", "events", "footage", "frigate", "metrics", "tests", "tmp")


def _own_kind(parts: Sequence[str]) -> Optional[str]:
    """What a file of storage.root is ("clip", "temporary" or "other"), from its folders and name there; None: not Vigie's."""
    name, first = parts[-1], parts[0]
    if len(parts) == 1 or (len(parts) == 3 and first == "events" and _DAY_RE.match(parts[1])):  # loose: from before `events/`
        return "other" if _PICTURE_RE.match(name) else None
    if len(parts) == 2 and _DRIVE_RE.match(first):  # an incident's checks
        return "other" if name.startswith(first + "_") and name.endswith(".jpg") else None
    if len(parts) == 2:
        known = {"tmp": _ARCHIVE_RE, "tests": _TEST_RE}.get(first)
        return "temporary" if known and known.match(name) else None
    if len(parts) == 3 and first == "footage":
        return "other" if _DRIVE_RE.match(parts[1]) and _FOOTAGE_RE.match(name) else None
    if len(parts) == 3 and first == "frigate":
        return "other" if _DAY_RE.match(parts[1]) and _THUMB_RE.match(name) else None
    if len(parts) == 4 and first == "clips":
        return "clip" if _DAY_RE.match(parts[2]) and name.startswith(parts[1] + "_") and clip_time(name, timezone.utc) is not None else None
    return None


def _walk(root: str) -> Iterator[tuple[str, list[str], list[str]]]:
    """storage.root's folders that can hold Vigie's files (the capture and the health apart): (path, its parts from the root, files)."""
    root = root.rstrip("/")
    for dirpath, dirnames, filenames in os.walk(root):
        parts = dirpath[len(root):].strip("/").split("/") if dirpath != root else []
        if not parts:
            dirnames[:] = [d for d in dirnames if (d in OWN_FOLDERS and d not in ("capture", "metrics")) or _DRIVE_RE.match(d)]
        yield dirpath, parts, filenames


def own_files(root: str) -> Iterator[tuple[str, str]]:
    """(path, "clip", "temporary" or "other") of each file Vigie wrote under storage.root, but the capture's and the health's."""
    for dirpath, parts, filenames in _walk(root):
        for name in filenames:
            if (kind := _own_kind([*parts, name])) is not None:
                yield os.path.join(dirpath, name), kind


def foreign_file(root: str, uploads: Sequence[str] = ()) -> Optional[str]:
    """Executor: a file under `root` that isn't Vigie's (hidden ones and the cameras' `uploads` folders aside), None: only
    Vigie's, or nothing."""
    root, ups = root.rstrip("/"), {u.rstrip("/") for u in uploads}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and os.path.join(dirpath, d) not in ups]
        parts = dirpath[len(root):].strip("/").split("/") if dirpath != root else []
        for name in filenames:
            if name.startswith("."):
                continue
            if parts[:1] == ["capture"]:
                own = len(parts) == 3 and parse_image_name(name, timezone.utc) is not None
            elif parts == ["metrics"]:
                own = METRICS_RE.match(name) is not None
            else:
                own = _own_kind([*parts, name]) is not None
            if not own:
                return os.path.join(dirpath, name)
    return None


def purge_files(media: str, capture_root: str, tz: tzinfo, now: float,
                rules: Retention, protected: set[str], spans: Sequence[Span],
                dry_run: bool = False, metrics_root: str = "") -> dict:
    """Executor: apply the rules under `media`; `metrics_root`, the health day files, by their own rule.
    {"capture": {room: {ms deleted}}, "files", "bytes", "errors",
    "by": {category: [files, bytes]}}. `dry_run`: nothing deleted, only counted."""
    stats: dict[str, Any] = {"capture": {}, "files": 0, "bytes": 0, "errors": 0, "by": {}, "dry_run": dry_run}

    def remove(path: str, category: str) -> bool:
        try:
            size = os.stat(path).st_size
            if not dry_run:
                os.remove(path)
        except OSError as err:
            if not dry_run:
                stats["errors"] += 1
                if stats["errors"] <= 3:
                    _LOGGER.warning("vigie_alarm: purge: %s not deleted: %s", path, err)
            return False
        stats["files"] += 1
        stats["bytes"] += size
        c = stats["by"].setdefault(category, [0, 0])
        c[0] += 1
        c[1] += size
        return True

    prot_ms: dict[str, set[int]] = {}
    for p in protected:
        if p.startswith(capture_root + "/"):
            parsed = parse_image_name(os.path.basename(p), tz)
            if parsed is not None:
                prot_ms.setdefault(parsed[0], set()).add(parsed[1])
    # 1. The capture: only day folders with an image older than retention.full.
    try:
        days = sorted(e for e in os.listdir(capture_root) if _DAY_RE.match(e))
    except OSError:
        days = []
    for day in days:
        try:
            start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=tz).timestamp()
        except ValueError:
            continue
        if now - start <= rules.full:  # nothing in it is older than retention.full
            continue
        day_dir = os.path.join(capture_root, day)
        try:
            rooms = os.listdir(day_dir)
        except OSError:
            continue
        for room in rooms:
            room_dir = os.path.join(day_dir, room)
            try:
                names = os.listdir(room_dir)
            except OSError:
                continue
            items: dict[int, str] = {}
            hds: list[tuple[int, bool]] = []
            for name in names:
                parsed = parse_image_name(name, tz)
                if parsed is None or parsed[0] != room:
                    continue
                items[parsed[1]] = name
                hds.append((parsed[1], parsed[2]))
            for ms in capture_deletions(hds, now, rules, prot_ms.get(room, set()), spans):
                old = now - ms / 1000 > rules.thin_until
                if remove(os.path.join(room_dir, items[ms]), "capture, events only" if old else "capture, thinned"):
                    stats["capture"].setdefault(room, set()).add(ms)
            if not dry_run:
                _rmdir_if_empty(room_dir)
        if not dry_run:
            _rmdir_if_empty(day_dir)
    # 2. The cameras' health files, by their day.
    met = metrics_root.rstrip("/")
    if met:
        try:
            names = os.listdir(met)
        except OSError:
            names = []
        for name in names:
            if metrics_expired(name, now, rules, tz):
                remove(os.path.join(met, name), "camera health")
    # 3. Vigie's other files, by their age.
    for path, kind in own_files(media):
        try:
            t = clip_time(os.path.basename(path), tz) if kind == "clip" else None
            if t is None:
                t = os.stat(path).st_mtime
        except OSError:
            continue
        if file_deletion(t, now, rules, path in protected, spans, kind == "clip"):
            remove(path, "camera recordings" if kind == "clip" else "other pictures")
    if not dry_run:
        for dirpath, parts, _files in reversed(list(_walk(media))):  # the deepest first
            if parts:
                _rmdir_if_empty(dirpath)
    return stats


# What storage_usage() counts, in the order the panel shows them (the panel words them, with the rules' durations).
STORAGE_CATEGORIES = ("capture_full", "capture_thinned", "capture_old", "recordings", "metrics", "other", "temporary")


def storage_usage(media: str, capture_root: str, now: float, rules: Retention, metrics_root: str = "") -> dict:
    """Executor: what each retention category of Vigie's files takes on disk under `media`, by file age like purge_files:
    {"by": {category: [files, bytes]}, "files", "bytes", "disk": [total, used, free] | None, "took": s}.
    Every key of STORAGE_CATEGORIES is there (0 when empty); nothing is deleted."""
    t0 = time.monotonic()
    by: dict[str, list[int]] = {k: [0, 0] for k in STORAGE_CATEGORIES}

    def count(path: str, category: Optional[str]) -> None:  # None: a capture image, by its age
        try:
            st = os.stat(path)
        except OSError:
            return
        if category is None:
            age = now - st.st_mtime
            category = "capture_full" if age <= rules.full else "capture_thinned" if age <= rules.thin_until else "capture_old"
        by[category][0] += 1
        by[category][1] += st.st_size

    for root, category in ((capture_root, None), (metrics_root, "metrics")):
        for dirpath, _dirs, filenames in os.walk(root) if root else ():
            for name in filenames:
                count(os.path.join(dirpath, name), category)
    for path, kind in own_files(media):
        count(path, "recordings" if kind == "clip" else kind)
    try:
        du = shutil.disk_usage(media)
        disk: Optional[list[int]] = [du.total, du.used, du.free]
    except OSError:
        disk = None
    return {"by": by, "files": sum(v[0] for v in by.values()), "bytes": sum(v[1] for v in by.values()),
            "disk": disk, "took": round(time.monotonic() - t0, 1)}
