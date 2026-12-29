"""Vigie's files follow its folder: `storage.root` changed, they are moved to the new one and the journal's paths with them.

The journal's Store keeps the folder it was written with, and its layout (journal.py). At a start with another one, before anything is loaded or
written: Vigie's own files (core/retention.py's `own_files`, the health's, the capture's dated folders) are renamed into the new
folder, which is quick whatever their size, and each path of the journal whose file is now there is changed. What isn't
Vigie's stays: a camera's upload folder, someone's files. A picture loose in the folder (LAYOUT 1) goes to its day in `events/`. Nothing is lost by a stop half-way: the next start goes on.

Only on the same disk: a folder on a network drive may hold more than Home Assistant's own disk could. Else the files stay
in the old folder: still shown, and no longer deleted by Vigie."""

from __future__ import annotations

import errno
import logging
import os
from typing import Any, Callable, Iterator

from .cam_metrics import METRICS_RE
from .capstore import _DAY_RE
from .retention import _DRIVE_RE, _PICTURE_RE, OWN_FOLDERS, _rmdir_if_empty, own_files

_LOGGER = logging.getLogger(__package__)

LAYOUT = 2  # 2: the events' pictures in events/<day>/

__all__ = ["LAYOUT", "follow_root", "same_disk", "change_paths"]


def same_disk(old: str, new: str) -> bool:
    """Whether a file of `old` can be renamed into `new`, there or to be made."""
    while not os.path.exists(new):
        new = os.path.dirname(new)
    return os.stat(old).st_dev == os.stat(new).st_dev


def change_paths(obj: Any, change: Callable[[str], str]) -> None:
    """In place: every text of a journal structure (dicts' values, lists, deques) through `change`."""
    stack = [obj]
    while stack:
        o = stack.pop()
        for k, v in list(o.items()) if isinstance(o, dict) else enumerate(list(o)):
            if isinstance(v, str):
                if (new := change(v)) is not v:
                    o[k] = new
            elif isinstance(v, (dict, list)) or hasattr(v, "appendleft"):
                stack.append(v)


def _place(path: str) -> str:
    """Where a file of Vigie's goes in its folder, from its path there."""
    m = _PICTURE_RE.match(path)  # a name alone: loose
    return f"events/{m[1][:4]}-{m[1][4:6]}-{m[1][6:]}/{path}" if m else path


def _own(root: str) -> Iterator[str]:
    """Vigie's files and the capture's dated folders under `root`, from it."""
    for sub, rule in (("capture", _DAY_RE), ("metrics", METRICS_RE)):
        try:
            yield from (f"{sub}/{n}" for n in os.listdir(f"{root}/{sub}") if rule.match(n))
        except OSError:
            pass
    yield from [p[len(root) + 1:] for p, _ in own_files(root)]


def _move(src: str, dst: str) -> None:
    if not os.path.lexists(dst):
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.rename(src, dst)
    elif os.path.isdir(src) and os.path.isdir(dst):  # a day begun in both
        for name in os.listdir(src):
            _move(f"{src}/{name}", f"{dst}/{name}")
        _rmdir_if_empty(src)


def follow_root(journal: Any, old: str, new: str) -> tuple[int, str]:
    """Executor: Vigie's files of `old` moved to `new` (the same: only those not in their place), and `journal`'s paths (in place): (files and days moved, "" or why some
    were left: "disk", for good, or an error, to try again)."""
    n, why = 0, ""
    if os.path.isdir(old):
        if not same_disk(old, new):
            return 0, "disk"
        for path in _own(old) if old != new else [p for p in os.listdir(old) if _place(p) != p]:
            try:
                _move(f"{old}/{path}", f"{new}/{_place(path)}")
                n += 1
            except OSError as err:
                if err.errno == errno.EXDEV and not n:  # the same disk, mounted twice
                    return 0, "disk"
                why = why or f"{type(err).__name__}: {err.strerror or err}"
                _LOGGER.warning("vigie_alarm: %s/%s not moved to %s: %s", old, path, new, err)
        for top in os.listdir(old):
            if top in OWN_FOLDERS or _DRIVE_RE.match(top):
                for folder, _dirs, _files in os.walk(f"{old}/{top}", topdown=False):
                    _rmdir_if_empty(folder)
    known: dict[str, str] = {}

    def change(text: str) -> str:
        i = len("/media") if text.startswith(f"/media{old}/") else 0  # its URL (util.py's media_url)
        if not i and not text.startswith(old + "/"):
            return text
        if text not in known:
            moved = f"{new}/{_place(text[i + len(old) + 1:])}"
            known[text] = text[:i] + moved if os.path.exists(moved) and not os.path.exists(text[i:]) else text
        return known[text]

    change_paths(journal, change)
    return n, why

