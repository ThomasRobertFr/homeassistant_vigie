"""Vigie runtime: a camera's own recordings (its FTP uploads) become camera events.

`cameras.<name>.recordings` is a folder the camera uploads into (by default `YYYY/MM/DD/*.jpg|mp4`). Every
`RECORDINGS_POLL` s today's and yesterday's folders are listed; a clip and its picture, once their
upload has settled, become one event of that camera: in its history (the events database, so in the Store,
the panel's timelines and ◀ ▶), not in the arm session's journal (like the periodic snapshots). A `trace`: no LLM.
Its files are first taken into Vigie's own folder (core/recordings.py's `take_clip`), where purge.py deletes them after
retention.recordings: copied, the camera's never touched, or with `recordings.files: move` taken away (those that come from
then on: the ones Vigie already has a copy of stay in the camera's folder). The event points to Vigie's and
keeps where each came from (`sources`: {the camera's file: Vigie's}), so that none is taken twice. One that can't be taken (a
full disk) stays where it is, its event pointing there.
The first look at a camera's folder (`_discover`, once per folder) goes back over all of retention.recordings, the others over
RECORDINGS_BACKFILL: what is there already is copied, even with `move`, and so are the clips the journal knew where they were.
A picture that comes after its event was recorded is added to it; a clip without any picture gets a
frame taken from it with ffmpeg, beside Vigie's clip. Its clip's exact span goes on the event (`clip`:
[start, end], its length read by ffmpeg): the panel plays it as the camera's footage there (www/js/footage.js).

`recordings.events`: `person` or `motion` is written on the event (`detected`: a label, it triggers nothing). false: the
clip is kept the same way as `footage` (core/sessions.py FOOTAGE), which no list of events shows and no session holds.

`recordings.reindex`: before that, each new clip is rewritten with its index first (`_reindex`), nothing re-encoded: a
browser opens it in one request instead of about twenty. Only Vigie's file is rewritten, never the camera's (its hard link is
left with the data it had), and only replaced by one proven to hold the same
packets; its event (and its Drive upload, during an incident) never waits for it."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import time
from datetime import datetime, timedelta
from typing import Any, Mapping, Optional

from homeassistant.core import callback
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.util import dt as dt_util

from .base import VigieBase
from .const import RECORDINGS_BACKFILL, RECORDINGS_LIVE, RECORDINGS_POLL
from .core import FOOTAGE, SENSOR_KINDS, STATUS_TRACE, Recording, clip_length, clip_span, group_recordings, is_recording, recording_path, recording_subs, same_media, settled
from .core.moving import change_paths
from .core.recordings import DEFAULT_FOLDERS, clip_path, clip_time, folder_day, parse_recording_name, take_clip
from .core.retention import media_paths
from .util import _list_recordings, _remove

_LOGGER = logging.getLogger(__package__)
CLIP_SPANS_A_LOOK = 10  # clips whose length is read, or a frame taken from, at each look, the newest first (a week of them after an update)


class RecordingsMixin(VigieBase):
    """Recordings folders -> camera events. Mixed into Vigie (vigie.py)."""

    def _start_recordings(self) -> None:
        if not any(c.recordings for c in self.cfg.cameras.values()):
            return
        for room, hist in self.history.items():  # what a previous run already recorded
            for ev in hist:
                if is_recording(ev):
                    self._rec_seen.setdefault(room, set()).update(_sources(ev))

        @callback
        def _tick(_now: Any = None) -> None:
            self._spawn(self._scan_recordings(), "recordings scan")

        self._unsubs.append(async_track_time_interval(self.hass, _tick, timedelta(seconds=RECORDINGS_POLL)))
        self._unsubs.append(async_call_later(self.hass, 20, _tick))  # and soon after start

    async def _scan_recordings(self) -> None:
        if self._scanning_recordings:
            return
        self._scanning_recordings = True
        try:
            today = dt_util.now()
            for room, cam in self.cfg.cameras.items():
                if cam.recordings:
                    if self.clips_known.get(room) != cam.recordings and room not in self._discovered:
                        self._discovered.add(room)  # once per run, whatever happens
                        await self._discover(room, cam)
                    subs = recording_subs([today - timedelta(days=1), today], cam.recordings_folders)
                    await self._scan_room(room, cam.recordings, subs, cam.recordings_time, cam.recordings_reindex,
                                          cam.recordings_events, cam.recordings_folders, cam.recordings_move)
                    if cam.recordings_move and len(subs) > 1 and today.hour >= 1:  # yesterday's folder, emptied
                        await self.hass.async_add_executor_job(_remove_empty, cam.recordings, subs[0])
            # clips still in a history (the others can't come back: no unbounded growth)
            clips = {ev.get("video") for h in self.history.values() for ev in h if ev.get("video")}
            self._frame_tried &= clips
            self._span_tried &= clips
        finally:
            self._scanning_recordings = False

    async def _scan_room(self, room: str, base: str, subs: list[str], time_format: str, reindex: bool = False,
                         events: str = "recording", folders: str = DEFAULT_FOLDERS, move: bool = False,
                         backfill: float = RECORDINGS_BACKFILL) -> None:
        tz = dt_util.get_default_time_zone()
        listing = [f for f in await self.hass.async_add_executor_job(_list_recordings, base, subs)
                   if clip_time(f[1], tz) is None]  # an upload folder inside Vigie's own: never its own clips
        seen = self._rec_seen.setdefault(room, set())
        taken = {src for ev in self.history.get(room, ()) if is_recording(ev) for src in _sources(ev)}
        now = time.time()
        for sub in subs:
            # every file of the day, seen or not, moved away since or not: a late picture joins the event its clip already made
            files = {name: mtime for d, name, mtime in listing if d == sub}
            for src in taken:
                if os.path.dirname(src) == (f"{base}/{sub}" if sub else base):
                    files.setdefault(os.path.basename(src), 0.0)
            day = folder_day(sub, folders)
            for rec in group_recordings(list(files.items()), time_format, day):
                paths = [recording_path(base, sub, n) for n in rec.names]
                if all(p in seen for p in paths) or not settled(rec, now):
                    continue  # nothing new, or still being uploaded: next time
                t = dt_util.as_timestamp(rec.start.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE))
                old = self._recording_event(room, paths) if any(p in seen for p in paths) else None
                known = _sources(old) if old is not None else {}
                seen.update(paths)
                if old is None and now - t > backfill:
                    continue
                where = {p: await self._take_recording(room, p, time_format, day, move) for p in paths if p not in known}
                if old is not None:
                    self._extend_recording(old, where, rec, now)
                else:
                    self._record_recording(room, where, recording_path(base, sub, rec.mp4) if rec.mp4 else None, rec.mtime, t, now, events)
        # Only the listed files (today's and yesterday's sub-folders), and those moved away, can come again: forget the others.
        self._rec_seen[room] = seen & ({recording_path(base, d, name) for d, name, _ in listing} | taken | {
            src for ev in self.history.get(room, ()) if is_recording(ev) for src in _sources(ev)})
        await self._clip_frames(room)
        await self._clip_spans(room, time_format, reindex)

    async def _discover(self, room: str, cam: Any) -> None:
        """The first look at this folder: copies of what is there. First of the files the journal knows, incidents' older than
        retention.recordings included (its paths are changed), then of the others, as events."""
        base, began = cam.recordings, len(self.history.get(room, ()))
        journal = [self.history, self.door_events, self.area_events, self.sessions.sessions, self.sessions.system_events, self.llm_calls,
                   self.last_summary or {}]
        where: dict[str, str] = {}
        for src in sorted(media_paths(journal, prefix=base + "/")):
            sub = os.path.dirname(src)[len(base):].strip("/")
            day = folder_day(os.path.dirname(sub) if os.path.basename(sub) == "frames" else sub, cam.recordings_folders)  # frames/: Vigie's
            if clip_time(os.path.basename(src), dt_util.get_default_time_zone()) is None \
                    and (dst := await self._take_recording(room, src, cam.recordings_time, day, False)) != src:
                where[src] = dst
        for ev in self.history.get(room, ()):
            if is_recording(ev) and not ev.get("sources") and (own := {p: where[p] for p in ev.get("files") or () if p in where}):
                ev["sources"] = own
        change_paths(journal, lambda text: where.get(text, text))
        now, days = dt_util.now(), int(self.cfg.retention.recordings // 86400) + 1
        subs = recording_subs([now - timedelta(days=n) for n in range(days, -1, -1)], cam.recordings_folders)
        await self._scan_room(room, base, subs, cam.recordings_time, cam.recordings_reindex, cam.recordings_events, cam.recordings_folders,
                              backfill=self.cfg.retention.recordings)
        if room in self.history:  # the older ones came last
            evs = sorted(self.history[room], key=lambda e: float(e.get("t") or 0))
            self.history[room].clear()
            self.history[room].extend(evs)
        self.clips_known[room] = base
        new = len(self.history.get(room, ())) - began
        if where or new:
            await self._log(f"🎞️ {base}: {len(where)} files the journal knew copied into Vigie's folder, {new} new events", detail=False, rooms=[room])
        self._save(1)
        self.refresh()

    async def _take_recording(self, room: str, src: str, time_format: str, day: Mapping[str, int], move: bool) -> str:
        """A camera's file taken into Vigie's folder: where it is now (still `src` when it can't be)."""
        got = parse_recording_name(os.path.basename(src), time_format, day)
        if got is None:
            return src
        try:
            return await self.hass.async_add_executor_job(take_clip, src, self.cfg.storage.root, room, *got, move)
        except FileNotFoundError:  # deleted meanwhile
            return src
        except OSError as err:
            _LOGGER.warning("vigie_alarm: recording %s: left where it is, not %s: %s", src, "moved" if move else "copied", err)
            return src

    def _recording_event(self, room: str, paths: list[str]) -> Optional[dict]:
        """The recording event already holding one of these camera's files."""
        for ev in reversed(self.history.get(room, ())):
            if is_recording(ev) and any(p in _sources(ev) for p in paths):
                return ev
        return None

    def _extend_recording(self, ev: dict, where: Mapping[str, str], rec: Recording, now: float) -> None:
        """A file arrived after its event was recorded: a picture taken later in the clip, or the clip
        of a picture that came first. `where`: {the camera's file: where it is now}."""
        new = list(where.values())
        ev["sources"] = {**_sources(ev), **where}
        ev["files"] = [*(ev.get("files") or ()), *new]
        jpgs = [p for p in new if not p.lower().endswith(".mp4")]
        frames = [f for f in ev.get("frames") or () if not ev.get("frame_from_clip")] + jpgs
        if frames:
            ev["frames"], ev["frame_from_clip"] = frames, False
        if not ev.get("video") and (clip := next((p for p in new if p.lower().endswith(".mp4")), None)):
            ev["video"] = clip
        ev["done"] = max(float(ev.get("done") or 0), rec.mtime)
        self._save(1)
        self.refresh()
        if now - float(ev.get("t", 0)) <= RECORDINGS_LIVE and self.engine.capture:
            self._spawn(self._ensure_in_folder(new, self.engine.capture), "Drive upload")

    def _record_recording(self, room: str, where: Mapping[str, str], clip: Optional[str], done: float, t: float, now: float,
                          events: str = "recording") -> None:
        """`where`: {the camera's file: where it is now}; `clip`: which one is the clip."""
        live = now - t <= RECORDINGS_LIVE  # an older one (after a restart) isn't part of what is happening now
        jpgs = [p for src, p in where.items() if src != clip]
        mp4 = where[clip] if clip else None
        files = [*jpgs, *([mp4] if mp4 else [])]
        kind = "recording" if events else FOOTAGE
        self._history_add(room, {
            "t": t, "done": done, "mode": kind, "why": kind, "status": STATUS_TRACE,
            "frames": jpgs, "video": mp4, "files": files, "sources": dict(where),
            "alarm": self.engine.state if live else None,
            **({"detected": events} if events in SENSOR_KINDS else {}),
        }, record_session=bool(events) and live and self.sessions.active is not None)  # an arm session's event (journal, band,
        # incident report); disarmed (about 200 a day), only on the camera's timeline
        self._save(1)  # a moved file is only known from its event
        if live and self.engine.capture:  # an incident runs: its evidence goes to the incident's folder
            self._spawn(self._ensure_in_folder(files, self.engine.capture), "Drive upload")

    async def _clip_spans(self, room: str, time_format: str, reindex: bool) -> None:
        """Each clip's exact span, on its event: `clip` [start, end], read once. A new one is reindexed first: the panel
        plays it only once it has its span, so never while its file is replaced."""
        todo = [ev for ev in reversed(self.history.get(room, ())) if is_recording(ev) and ev.get("video")
                and not ev.get("clip") and ev["video"] not in self._span_tried][:CLIP_SPANS_A_LOOK]
        found = False
        for ev in todo:
            video = ev["video"]
            self._span_tried.add(video)
            if not await self.hass.async_add_executor_job(_nonempty, video):
                continue
            code, said = await self._ffmpeg("-hide_banner", "-i", video)  # no output asked: it only describes the file
            if code is None:
                continue  # ffmpeg didn't run: said there
            tz, length = dt_util.get_default_time_zone(), clip_length(said)
            start = clip_time(os.path.basename(video), tz)  # None: the camera's own file, from before or not taken
            span = clip_span(os.path.basename(video), time_format, tz, length) if start is None else [start, start + length] if length > 0 else None
            if span is None:
                _LOGGER.warning("recording %s: no length read from it, played only in the viewer", video)
                continue
            if reindex and start is not None and time.time() - span[0] <= RECORDINGS_BACKFILL:  # not a week of them when it is turned on
                began = time.monotonic()
                if await self._reindex(video):
                    ev["reindexed"] = round(time.monotonic() - began, 2)  # the s it took
            ev["clip"], found = span, True
        if found:
            self._save()
            self.refresh()

    async def _reindex(self, video: str) -> bool:
        """Replace a clip of Vigie's by a copy with its index first, if it holds the very same packets. Else it stays."""
        tmp = f"{video}.part"  # not a clip's name: never taken for one
        try:
            code, said = await self._ffmpeg("-v", "error", "-y", "-i", video, "-map", "0", "-c", "copy",
                                            "-movflags", "+faststart", "-f", "mp4", tmp)
            hashes = []
            for f in (video, tmp) if code == 0 else ():
                code, out = await self._ffmpeg("-v", "error", "-i", f, "-map", "0", "-c", "copy", "-f", "framehash", "-")
                hashes.append(out if code == 0 else "")
            if len(hashes) == 2 and same_media(*hashes):
                await self.hass.async_add_executor_job(_replace, tmp, video)
                return True
            _LOGGER.warning("recording %s: not reindexed, left as it is (%s)", video, "the copy differs" if hashes else said[-300:])
        except OSError as e:
            _LOGGER.warning("recording %s: not reindexed, left as it is: %s", video, e)
        finally:
            await self.hass.async_add_executor_job(_remove, tmp)
        return False

    async def _clip_frames(self, room: str) -> None:
        """A clip the camera sent no picture with: a frame from it, in Vigie's folder, once."""
        todo = [ev for ev in reversed(self.history.get(room, ())) if is_recording(ev) and ev.get("video") and not ev.get("frames")
                and ev["video"] not in self._frame_tried][:CLIP_SPANS_A_LOOK]
        for ev in todo:
            video = ev["video"]
            self._frame_tried.add(video)
            tz = dt_util.get_default_time_zone()
            out = f"{os.path.splitext(video)[0]}_frame.jpg" if clip_time(os.path.basename(video), tz) is not None else clip_path(
                self.cfg.storage.root, room, datetime.fromtimestamp(ev["t"], tz), "jpg", frame=True)
            if await self.hass.async_add_executor_job(_nonempty, video) and await self._grab_frame(video, out):
                ev["frames"], ev["frame_from_clip"] = [out], True
                self._save()
                self.refresh()

    async def _grab_frame(self, video: str, out: str) -> bool:
        """One frame from a clip with HA's ffmpeg: 4 s in (where the camera's own picture usually is),
        else the first one (a shorter clip)."""
        if not await self.hass.async_add_executor_job(_prepare_frame, out):
            return True  # already there (a previous run)
        for seek in ("4", "0"):
            code, err = await self._ffmpeg("-hide_banner", "-loglevel", "error", "-y", "-ss", seek, "-i", video,
                                           "-frames:v", "1", "-q:v", "3", out)
            if code is None:
                return False
            if code == 0 and await self.hass.async_add_executor_job(_nonempty, out):
                return True
            _LOGGER.debug("recording frame of %s at %s s: %s", video, seek, err[-300:])
        _LOGGER.warning("recording frame of %s: ffmpeg gave no image", video)
        return False

    async def _ffmpeg(self, *args: str) -> tuple[Optional[int], str]:
        """HA's ffmpeg: (its return code, what it said and wrote to its output), or (None, "") when it didn't run or not end within 30 s (logged)."""
        try:
            from homeassistant.components.ffmpeg import get_ffmpeg_manager
            binary = get_ffmpeg_manager(self.hass).binary
        except (ImportError, ValueError) as e:  # an after_dependency on purpose: ffmpeg failing must never keep the alarm from starting
            if not self._ffmpeg_missing:
                self._ffmpeg_missing = True
                _LOGGER.warning("Home Assistant's ffmpeg integration isn't loaded (%s): the cameras' own clips only open in "
                                "the viewer, and those sent without a picture have none. Add `ffmpeg:` to configuration.yaml", e)
            return None, ""
        try:
            proc = await asyncio.create_subprocess_exec(
                binary, *args, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        except OSError as e:
            _LOGGER.warning("ffmpeg %s: %s", " ".join(args), e)
            return None, ""
        try:
            out, err = await asyncio.wait_for(proc.communicate(), 30)
        except TimeoutError:  # never left running in the background
            _LOGGER.warning("ffmpeg %s: still running after 30 s, killed", " ".join(args))
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            return None, ""
        return proc.returncode, (out + err).decode(errors="replace")


def _sources(ev: Mapping[str, Any]) -> dict[str, str]:
    """{the camera's file: Vigie's} of a recording's event; one from before it kept them points to the camera's own."""
    return ev.get("sources") or {p: p for p in ev.get("files") or ()}


def _remove_empty(base: str, sub: str) -> None:
    """The day's folder and its parents, up to the camera's own, if they are empty."""
    while sub:
        try:
            os.rmdir(f"{base}/{sub}")
        except OSError:
            return  # not empty, or gone
        sub = os.path.dirname(sub)


def _prepare_frame(out: str) -> bool:
    """Make its folder; False if the frame already exists."""
    if _nonempty(out):
        return False
    os.makedirs(os.path.dirname(out), exist_ok=True)
    return True


def _replace(new: str, old: str) -> None:
    """`new` takes the place of `old`, with its date (the purge goes by it) and rights. On the disk first: a power cut leaves one or the other."""
    shutil.copystat(old, new)
    with open(new, "rb") as f:
        os.fsync(f.fileno())
    os.replace(new, old)


def _nonempty(path: str) -> bool:
    try:
        return os.path.getsize(path) > 0
    except OSError:
        return False
