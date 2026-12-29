"""A camera's own recordings (its FTP uploads), grouped into events.

A camera uploads clips (.mp4) and pictures (.jpg) into a folder, with its local time in each file name.
The layout is configurable (`recordings: {path, folders, time}`; what `time` lacks of the date comes from `folders`); the defaults are a Reolink camera's:
`Front door_00_YYYYMMDDHHMMSS.mp4` (the clip, named after its start) and `Front door_00_YYYYMMDDHHMMSS.jpg`
(a picture a few seconds later) in `<path>/YYYY/MM/DD/`. Vigie shows each clip + picture as one trace on the
timeline. The pairing windows below were tuned on a Reolink camera.

Such a camera isn't regular about it: a clip that follows another closely comes without a picture
(the HA layer then takes a frame from the clip), and a second detection during a clip adds a picture
of its own, a minute later. Such a lone picture joins the clip it belongs to (see `group_recordings`).

The camera's folder isn't Vigie's: Vigie takes each file into its own (`clip_path`: `<storage.root>/clips/<zone>/<day>/`), where its
retention applies. `recordings.files` says how (`take_clip`): `copy` (the default) never touches the camera's file, `move` takes it
away. A copy is a hard link, a second name of the same data, which stays when the first is deleted and takes no room beside it; on
another disk, a real copy."""

from __future__ import annotations

import errno
import filecmp
import functools
import logging
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from typing import Mapping, Optional

_LOGGER = logging.getLogger(__package__)

DEFAULT_FOLDERS = "%Y/%m/%d"  # the day sub-folder under `recordings.path` ("": the files are in `path` itself)
DEFAULT_TIME = "%Y%m%d%H%M%S"  # the start time in a file name
# The directives `folders` and `time` may use, and what each matches in a name.
TIME_DIRECTIVES = {"Y": r"\d{4}", "y": r"\d{2}", "m": r"\d{2}", "d": r"\d{2}", "H": r"\d{2}", "M": r"\d{2}",
                   "S": r"\d{2}"}
FOLDER_DIRECTIVES = ("Y", "y", "m", "d")
EXTENSIONS = {"jpg": "jpg", "jpeg": "jpg", "mp4": "mp4"}
PAIR_WITHIN = 30.0  # s: a picture and a clip this close are the same event
DURING_WITHIN = 120.0  # s: a lone picture this soon after a clip's start was taken during it
BEFORE_WITHIN = 60.0  # s: a lone picture this soon before a clip without its own picture is that clip's
KEEP_FREE = 2 * 10**9  # bytes: a real copy never leaves less than this on Vigie's disk
SETTLED_AFTER = 30.0  # s without any change to its files before an event is recorded (uploads finished)


@dataclass
class Recording:
    """One event: a clip, a picture, or both."""
    start: datetime  # naive, the camera's local time (the first file's name)
    jpg: Optional[str] = None
    mp4: Optional[str] = None
    mtime: float = 0.0  # epoch of the latest change to its files
    extra: list[str] = field(default_factory=list)  # more pictures taken during the clip

    @property
    def names(self) -> list[str]:
        return [n for n in (self.jpg, *self.extra, self.mp4) if n]


def check_time_format(fmt: str, allowed: tuple = tuple(TIME_DIRECTIVES)) -> Optional[str]:
    """What is wrong with a strftime format made of `allowed` directives and plain text (None: fine)."""
    for m in re.finditer(r"%(.?)", fmt):
        if m.group(1) not in allowed:
            return f"%{m.group(1)} is not supported (only {', '.join('%' + d for d in allowed)})"
    return None


@functools.lru_cache(maxsize=8)
def _time_re(fmt: str) -> re.Pattern:
    """The regex of a `time` format: its digits not preceded by another digit, anywhere in the name."""
    parts = re.split(r"(%.)", fmt)
    body = "".join(TIME_DIRECTIVES[p[1]] if p.startswith("%") else re.escape(p) for p in parts if p)
    return re.compile(rf"(?<!\d)({body})")


def _digits(fmt: str, text: str) -> dict[str, int]:
    """What each directive of `fmt` reads in `text`, which it wrote: {"Y": 2026, "m": 12…}, the year always "Y"."""
    names = re.findall(r"%(.)", fmt)
    m = re.fullmatch("".join(f"({TIME_DIRECTIVES[p[1]]})" if p.startswith("%") else re.escape(p) for p in re.split(r"(%.)", fmt) if p), text)
    out = {k: int(v) for k, v in zip(names, m.groups())} if m else {}
    if "y" in out:
        out.setdefault("Y", 2000 + out.pop("y"))
    return out


def folder_day(sub: str, folders: str = DEFAULT_FOLDERS) -> dict[str, int]:
    """What a day sub-folder's name says of the date, for the file names that lack it."""
    return _digits(folders.strip("/"), sub) if folders else {}


def date_in(*formats: str) -> bool:
    """Whether these formats, together, hold a whole date."""
    said = {d for f in formats for d in re.findall(r"%(.)", f)}
    return {"m", "d"} <= said and bool({"Y", "y"} & said)


def parse_recording_name(name: str, time: str = DEFAULT_TIME, day: Optional[Mapping[str, int]] = None) -> Optional[tuple[datetime, str]]:
    """(local time, "jpg" | "mp4") of a recording's file name, None for any other file. The time is the
    last match of the `time` format in the name (its extension removed); `day` (folder_day): what completes it."""
    stem, dot, ext = name.rpartition(".")
    kind = EXTENSIONS.get(ext.lower()) if dot else None
    if kind is None:
        return None
    for m in reversed(list(_time_re(time).finditer(stem))):
        got = {**(day or {}), **_digits(time, m.group(1))}
        try:
            return datetime(got["Y"], got["m"], got["d"], got["H"], got["M"], got["S"]), kind
        except (KeyError, ValueError):
            continue
    return None


# ---------------------------------------------------------------------------- Vigie's own copy

_CLIP_RE = re.compile(r"^[a-z0-9_]+?_(\d{8}_\d{6})_clip(?:_\d+)?(?:_frame)?\.(?:mp4|jpg)(?:\.part)?$")


def clip_path(root: str, room: str, at: datetime, kind: str, n: int = 1, frame: bool = False) -> str:
    """Where Vigie keeps a recording's file of local time `at`: `<root>/clips/<zone>/<day>/<zone>_<date>_<time>_clip.<mp4|jpg>`. `n`:
    the n-th one of that second. `frame`: the picture Vigie takes from a clip that came with none."""
    return (f"{root.rstrip('/')}/clips/{room}/{at:%Y-%m-%d}/{room}_{at:%Y%m%d_%H%M%S}_clip{f'_{n}' if n > 1 else ''}"
            f"{'_frame' if frame else ''}.{kind}")


def clip_time(name: str, tz: tzinfo) -> Optional[float]:
    """The time (epoch) in the name of one of Vigie's own clip files, None for any other file."""
    m = _CLIP_RE.match(name)
    try:
        return datetime.strptime(m[1], "%Y%m%d_%H%M%S").replace(tzinfo=tz).timestamp() if m else None
    except ValueError:
        return None


def take_clip(src: str, root: str, room: str, at: datetime, kind: str, move: bool) -> str:
    """Executor: a camera's file taken into Vigie's folder: where it is now. One already there with the same content (a start
    after a power cut) isn't taken twice. Raises OSError (a full disk…): the camera's file is then as it was."""
    src, n = os.path.realpath(src), 1
    dst = clip_path(root, room, at, kind, n)
    while os.path.exists(dst):
        if os.path.samefile(src, dst) or filecmp.cmp(src, dst, shallow=False):
            if move:
                _drop(src)
            return dst
        n += 1
        dst = clip_path(root, room, at, kind, n)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        (os.rename if move else os.link)(src, dst)
    except FileNotFoundError:
        raise
    except OSError:  # another disk, or one without hard links
        part = dst + ".part"
        if shutil.disk_usage(os.path.dirname(dst)).free - os.path.getsize(src) < KEEP_FREE:
            raise OSError(errno.ENOSPC, "not enough free space") from None
        try:
            shutil.copy2(src, part)
            if os.path.getsize(part) != os.path.getsize(src):
                raise OSError(f"{src}: not copied whole")
            os.replace(part, dst)
        except OSError:
            if os.path.exists(part):
                os.remove(part)
            raise
        if move:
            _drop(src)
    return dst


def _drop(src: str) -> None:
    """A camera's file whose copy is safe, deleted."""
    try:
        os.remove(src)
    except OSError as err:
        _LOGGER.warning("vigie_alarm: recording %s: copied, but not deleted: %s", src, err)


def clip_span(name: str, time: str, tz: tzinfo, length: float) -> Optional[list[float]]:
    """[start, end] (epoch) of a clip `length` s long, from the time in its own name: its event's time may be an
    earlier picture's. None: no time in the name, or no length."""
    got = parse_recording_name(name, time)
    if got is None or length <= 0:
        return None
    start = got[0].replace(tzinfo=tz).timestamp()
    return [start, start + length]


def clip_length(said: str) -> float:
    """A clip's length in s, from what `ffmpeg -i <clip>` says of it (0: unknown)."""
    m = re.search(r"Duration: (\d+):(\d\d):(\d\d(?:\.\d+)?)", said)
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]) if m else 0.0


def same_media(a: str, b: str) -> bool:
    """Whether two files hold the same video and sound, from what ffmpeg's framehash says of each: a line per packet
    (its stream, times, size and SHA-256), in any order, and the streams' own (codec, size, sample rate). A packet's
    side data (`, S=…`: how much of the last sound to play) depends on the file's packaging: left out."""
    said = [sorted(line.split(", S=")[0] for line in x.splitlines()) for x in (a, b)]
    return "\n0," in a and said[0] == said[1]


def recording_subs(days: list[datetime], folders: str = DEFAULT_FOLDERS) -> list[str]:
    """The sub-folders to list for these days, without repeats ([""]: the folder itself)."""
    return list(dict.fromkeys(d.strftime(folders).strip("/") for d in days)) if folders else [""]


def recording_path(base: str, sub: str, name: str) -> str:
    return f"{base}/{sub}/{name}" if sub else f"{base}/{name}"


def group_recordings(files: list[tuple[str, float]], time: str = DEFAULT_TIME, day: Optional[Mapping[str, int]] = None) -> list[Recording]:
    """Events from (file name, mtime) pairs of one folder (`day`: its folder_day), oldest first.

    A file joins the latest event when that one has no file of its kind yet and starts at most
    PAIR_WITHIN s earlier; else it starts a new one (two clips in a row are two events)."""
    parsed = sorted(((p[0], p[1], name, mtime) for name, mtime in files if (p := parse_recording_name(name, time, day))),
                    key=lambda x: (x[0], x[2]))
    out: list[Recording] = []
    for stamp, kind, name, mtime in parsed:
        last = out[-1] if out else None
        if last is not None and getattr(last, kind) is None and (stamp - last.start).total_seconds() <= PAIR_WITHIN:
            setattr(last, kind, name)
            last.mtime = max(last.mtime, mtime)
        else:
            rec = Recording(start=stamp, mtime=mtime)
            setattr(rec, kind, name)
            out.append(rec)
    return _attach_lone_pictures(out)


def _attach_lone_pictures(recs: list[Recording]) -> list[Recording]:
    """A picture without a clip goes to the next clip if that one has no picture and starts within
    BEFORE_WITHIN, else to the previous clip if it started within DURING_WITHIN (a second detection
    during it). Otherwise it stays an event of its own."""
    out: list[Recording] = []
    for i, rec in enumerate(recs):
        if rec.mp4 is not None or rec.jpg is None or rec.extra:
            out.append(rec)
            continue
        nxt = recs[i + 1] if i + 1 < len(recs) else None
        prev = out[-1] if out else None
        if nxt is not None and nxt.mp4 and nxt.jpg is None and (nxt.start - rec.start).total_seconds() <= BEFORE_WITHIN:
            nxt.jpg, nxt.start, nxt.mtime = rec.jpg, rec.start, max(nxt.mtime, rec.mtime)
        elif prev is not None and prev.mp4 and (rec.start - prev.start).total_seconds() <= DURING_WITHIN:
            if prev.jpg is None:
                prev.jpg = rec.jpg
            else:
                prev.extra.append(rec.jpg)
            prev.mtime = max(prev.mtime, rec.mtime)
        else:
            out.append(rec)
    return out


def settled(rec: Recording, now: float) -> bool:
    """Its files stopped changing: the upload is over."""
    return now - rec.mtime >= SETTLED_AFTER
