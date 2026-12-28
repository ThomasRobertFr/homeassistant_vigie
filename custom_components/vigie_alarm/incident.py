"""Vigie runtime: what runs for the whole incident (from the countdown on): the Gemini summaries, the
upload of the last `drive.backfill` s of images and clips to the incident's Drive folder, and the incident report (an
HTML page of the session's events in that folder, core/report.py).

- Backfill: at the incident's start, every local image and clip of the last `drive.backfill` s (capture,
  person checks, door pictures, camera recordings, Frigate's files), newest first, pictures as 5-min archives then the
  clips (cloud.py). The journal gives the count and how long it took. After a restart during the alarm it
  runs again; what the folder already holds is skipped. What an outage keeps from Drive waits (resend.py), the last
  report too.
- Summaries, only while the alarm goes off: `summary.first_after` after the trigger, then every
  `summary.every`, up to `summary.max_images` pictures since the last one (core.pick_pictures), with a
  legend, the session's events meanwhile and the previous summary, to the `strong` models. One at a time;
  a result for an incident that has ended is dropped.
- Restart during an alarm: the incident (id, night or not, start, last human sign) is in the Store. If the
  alarm is still triggered, it resumes once HA has started: same id and Drive folder, one "alarm still
  going off" notification, and the sirens only if a human sign is less than `sustain` old (at night,
  what is left of `night.sirens_for`). A saved incident older than 1 h starts a new one."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import time
from typing import Any, Optional


from homeassistant.util import dt as dt_util

from .base import VigieBase
from .core import (
    is_recording,
    ARMED_NIGHT,
    FAILED,
    HELD,
    NIGHT_MODES,
    PENDING,
    SENT,
    GroupPost,
    STATUS_HUMAN,
    STATUS_LIKELY_HUMAN,
    TRIGGERED,
    Picture,
    Summary,
    alarm_for,
    likelihood_label,
    pick_pictures,
    summary_prompt,
    summary_schema,
)
from .const import BACKFILL_PARALLEL
from .core.capstore import backfill_chunks
from .core.clients import ApiError
from .core.report import MODES, REPORT_NAME, build_report, extra_camera_events, folder_start, pick_session
from .core.whatsapp import summary_text, summary_tiles
from .util import media_url

_LOGGER = logging.getLogger(__package__)

HUMAN_STATUSES = (STATUS_HUMAN, STATUS_LIKELY_HUMAN)
REPORT_EVERY = 60  # s: the incident report is rebuilt (and uploaded if it changed) this often while the capture runs
REPORT_FINAL_AFTER = 20  # s after the capture ends: the last version (the disarm, late checks)


class IncidentMixin(VigieBase):
    """Incident summaries and the past-hour upload. Mixed into Vigie (vigie.py)."""

    # ------------------------------------------------------------------ past-hour upload
    def _recent_items(self, since: float) -> list[tuple[float, str]]:
        """Every local image and clip of the cameras since `since` [(t, path)], newest first: the capture's
        images, the camera events' (person checks, checks, the cameras' own recordings) and the door events'."""
        files: list[tuple[float, str]] = [(t, p) for t, p, _room, _hd in self.capture_paths(since, time.time())]
        for room in self.cfg.cameras:
            for ev in [*self.door_events.get(room, ()), *self.history.get(room, ())]:
                if ev.get("t", 0) < since:
                    continue
                for p in [*(ev.get("frames") or ()), ev.get("hd"), ev.get("video"), *(ev.get("files") or ())]:
                    if p:
                        files.append((ev["t"], p))
        seen: set[str] = set()
        out = []
        for t, p in sorted(files, reverse=True):
            if p not in seen and p.startswith("/media/"):
                seen.add(p)
                out.append((t, p))
        return out

    def _report_state(self, folder: str) -> dict:
        return self._reports.setdefault(folder, {"id": None, "key": None, "listed": False, "fails": 0})

    async def _incident_folder(self, folder: str) -> str:
        """The incident's Drive folder id. Listed once (after a restart, or for a past incident): its files go
        to `_incident_files` (never sent again), its report's id to the report state."""
        assert self.drive is not None
        st = self._report_state(folder)
        parent = await self.drive.subfolder(folder)
        if not st["listed"]:
            self._incident_files.setdefault(folder, set()).update(await self.drive.list_names(parent))
            st["id"] = await self.drive.find(REPORT_NAME, parent)
            st["listed"] = True
        return parent

    async def upload_recent(self, folder: str, seconds: int) -> None:
        """An incident starts: the last `seconds` of evidence to its Drive folder. The pictures as tar.gz
        archives of BACKFILL_CHUNK s each (core.capstore.backfill_chunks), newest first, built here and streamed
        one at a time, and Frigate's files of that time the same way; then the clips as they are. Each picture is claimed in `_incident_files` (the live
        uploads and the report never send it again); an archive Drive refuses is sent once more, then given up; the
        pictures of one an outage stops wait (`_hold`).
        After a restart during the alarm it runs again: an archive the folder already holds is skipped."""
        if not self.drive:
            return
        t0 = time.monotonic()
        try:  # after a restart: what the folder already holds, before deciding what to send
            await self._incident_folder(folder)
        except Exception as err:  # noqa: BLE001 - Drive down: send everything, the uploads retry on their own
            _LOGGER.warning("vigie_alarm: incident folder %s not listed: %s", folder, err)
        tz = dt_util.get_default_time_zone()
        items = self._recent_items(time.time() - seconds)
        sent = self._incident_files.setdefault(folder, set())
        chunks = backfill_chunks([(t, p) for t, p in items if os.path.basename(p) not in sent], tz)
        videos = [p for _, p in items if p.endswith(".mp4")]
        n_pics = sum(len(c) for _, c in chunks)
        segments = [(t, p) for t, p in await self.recent_segments(folder, seconds) if os.path.basename(p) not in sent]
        footage = backfill_chunks(segments, tz, prefix="backfill_footage")
        # by stretch, the newest first, its pictures before its footage (the names end with the stretch's time)
        chunks = sorted([*chunks, *footage], key=lambda c: c[0][-20:], reverse=True)
        await self._log(f"☁️ incident {folder}: uploading the last {seconds // 60} min ({n_pics} pictures"
                        + (f" and {len(segments)} of Frigate's files" if segments else "")
                        + f" in {len(chunks)} archives, {len(videos)} videos)")
        ok = files = size_all = late = 0
        total = len(chunks)
        for name, paths in chunks:
            if name in sent:
                sent.update(os.path.basename(p) for p in paths)
                continue
            claimed = [p for p in paths if os.path.basename(p) not in sent]
            if not claimed:  # the live uploads took them all meanwhile
                total -= 1
                continue
            sent.update(os.path.basename(p) for p in claimed)
            sent.add(name)
            outcome, n, size = await self._send_archive(name, claimed, folder)
            if outcome == FAILED:
                await self._log(f"⚠️ incident {folder}: archive {name} not sent, sending it again", detail=False)
                outcome, n, size = await self._send_archive(name, claimed, folder)
            if outcome == SENT:
                ok += 1
                files += n
                size_all += size
            elif outcome == HELD:
                sent.discard(name)
                self._hold(claimed, folder)
                late += len(claimed)
            else:
                sent.discard(name)
                sent.difference_update(os.path.basename(p) for p in claimed)
                await self._log(f"⚠️ incident {folder}: archive {name} not sent ({len(claimed)} pictures)", detail=False)
        exists = await self.hass.async_add_executor_job(lambda: [p for p in videos if os.path.exists(p)])
        n_vid = await self._ensure_in_folder(exists, folder)
        dt = time.monotonic() - t0
        await self._log(f"☁️ incident {folder}: past {seconds // 60} min uploaded in {dt / 60:.1f} min: "
                        f"{ok}/{total} archives ({files} files, {size_all / 1e6:.0f} MB), "
                        f"{n_vid}/{len(exists)} videos" + (f", {late} files waiting for Drive" if late else ""))

    # ------------------------------------------------------------------ incident report
    async def _ensure_in_folder(self, paths: list[str], folder: str) -> int:
        """These local files into the incident's Drive folder, unless already there (claimed before the
        upload, so the backfill and the report never send one twice), in this order: the pictures
        BACKFILL_PARALLEL at a time (their own slots: the live images go on), then the videos one by one (never two
        clips at once). Returns how many were sent; what an outage stops waits (`_hold`)."""
        sent = self._incident_files.setdefault(folder, set())
        ok = 0

        async def one(p: str) -> None:
            nonlocal ok
            name = os.path.basename(p)
            if name in sent:
                return
            sent.add(name)
            outcome = await self._try_upload(p, folder, self._backfill_sem)
            if outcome == SENT:
                ok += 1
            elif outcome == HELD:
                self._hold([p], folder)
            else:
                sent.discard(name)

        pics = [p for p in paths if not p.endswith(".mp4")]
        queue = iter(pics)

        async def worker() -> None:
            for p in queue:  # shared: each picture taken once, in order
                await one(p)

        await asyncio.gather(*(worker() for _ in range(min(BACKFILL_PARALLEL, len(pics)))))
        for p in paths:
            if p.endswith(".mp4"):
                await one(p)
        return ok

    def _capture_entry(self, since: float, until: float) -> dict:
        """The capture's images from `since` to `until`, for the report: {"t0", "t1", "rooms": {room: [[t, name, hd]]}}."""
        rooms: dict[str, list] = {}
        for t, path, room, hd in self.capture_paths(since, until):
            rooms.setdefault(room, []).append([t, os.path.basename(path), hd])
        ts = [i[0] for imgs in rooms.values() for i in imgs]
        return {"t0": min(ts), "t1": max(ts), "rooms": rooms} if ts else {}

    async def _report_loop(self, inc: dict) -> None:
        """While this incident runs: the report every REPORT_EVERY s; then its last version."""
        folder = inc["folder"]
        while any(x is inc for x in self.incident_captures()):
            await self.incident_report(folder, running=True)
            for _ in range(REPORT_EVERY):
                if not any(x is inc for x in self.incident_captures()):
                    break
                await asyncio.sleep(1)
        await asyncio.sleep(REPORT_FINAL_AFTER)
        if not await self.incident_report(folder, running=False):
            self._hold_report(folder)

    async def incident_report(self, folder: str, running: bool = False) -> bool:
        """Build the report of incident `folder` and put it in its Drive folder (created once, then updated
        when its content changed), with the pictures it shows. Also for a past incident (vigie_alarm.incident_report).
        Never raises; a failure is logged once per incident, then counted."""
        if not self.drive:
            return False
        st = self._report_state(folder)
        try:
            parent = await self._incident_folder(folder)
            t0 = folder_start(folder) or time.time()
            sessions = list(self.sessions.sessions)
            sess = pick_session(sessions, t0, folder)
            end = (time.time() if running or any(x["folder"] == folder for x in self.incident_captures())
                   else (sess.get("ended") if sess else None) or time.time())
            entry = self._capture_entry(t0 - self.cfg.drive.backfill, end)
            events: list[dict] = list(sess.get("events") or ()) if sess else [
                e for e in self.sessions.system_events if t0 - self.cfg.drive.backfill <= e.get("t", 0) <= end + 60]
            # the cameras' own recordings and the door events the session doesn't hold (the backfill before)
            events += extra_camera_events(events, dict(self.history), dict(self.door_events), t0 - self.cfg.drive.backfill,
                                          end, sess["started"] if sess else None)
            rep = build_report(folder=folder, t0=t0, session=sess, events=events, captures=entry, updated=time.time(),
                               running=running, image_since=t0 - self.cfg.drive.backfill,
                               folder_files=self._incident_files.get(folder),
                               names={k: z.name for k, z in self.cfg.zones.items()})
            if rep.key != st["key"]:
                content = rep.html.encode()
                if st["id"]:
                    try:
                        await self.drive.update(st["id"], content, "text/html")
                    except ApiError as err:
                        if err.status != 404:
                            raise
                        st["id"] = None  # deleted in Drive: created again below
                if not st["id"]:
                    async with self._upload_sem:
                        st["id"] = await self.drive.upload(REPORT_NAME, content, "text/html", parent)
                st["key"] = rep.key
            exists = await self.hass.async_add_executor_job(lambda: [p for p in rep.images if os.path.exists(p)])
            await self._ensure_in_folder(exists, folder)
            if st["fails"]:
                await self._log(f"📄 incident report {folder}: updated again after {st['fails']} failure(s)")
                st["fails"] = 0
            return True
        except Exception as err:  # noqa: BLE001 - the report must never disturb the incident
            st["fails"] += 1
            if st["fails"] == 1:
                _LOGGER.warning("vigie_alarm: incident report %s: %s", folder, err)
                await self._log(f"⚠️ incident report {folder} not updated: {err}", detail=False)
            return False

    # ------------------------------------------------------------------ summaries
    def _summary_pictures(self, since: float, until: float) -> list[Picture]:
        out: list[Picture] = []
        for t, path, room, hd in self.capture_paths(since, until, [r for r, c in self.cfg.cameras.items() if c.summary]):
            out.append(Picture(path, t, room, hd, False, "capture"))
        for room, cam in self.cfg.cameras.items():
            if not cam.summary:
                continue  # summary: false (e.g. a camera that sees the street)
            for ev in [*self.history.get(room, ()), *self.door_events.get(room, ())]:
                t = ev.get("t", 0)
                if not since <= t <= until or is_recording(ev) and not ev.get("frames"):
                    continue
                human = ev.get("status") in HUMAN_STATUSES
                v = ev.get("verdict") or {}
                note: str = MODES.get(ev.get("mode", ""), str(ev.get("mode") or ""))
                if v.get("description"):
                    note += f" (analysis: {str(v['description'])[:120]})"
                if ev.get("burglary") and v.get("changes"):
                    note += f" (possible burglary sign: {str(v['changes'])[:120]})"
                imgs = [*(ev.get("frames") or ())]
                if ev.get("mode") == "check" and len(imgs) > 1:
                    imgs = imgs[-1:]  # a check's first image is its previous one
                for p in imgs:
                    out.append(Picture(p, t, room, False, human, note))
                if ev.get("hd"):
                    out.append(Picture(ev["hd"], t, room, True, human, note))
        return out

    def _summary_events(self, since: float) -> list[str]:
        """The arm session's own events since `since`, in a few words each (doors, alarm, tampering)."""
        sess = self.sessions.active
        out = []
        for ev in (sess or {}).get("events", ()):
            t = ev.get("t", 0)
            if t < since:
                continue
            hm = time.strftime("%H:%M:%S", time.localtime(t))
            kind = ev.get("kind")
            if kind == "contact":
                out.append(f"{hm} {ev.get('label')} opened")
            elif kind == "alarm" and ev.get("milestone"):
                out.append(f"{hm} alarm: {ev['milestone']}" + (f" ({ev['reason']})" if ev.get("reason") else ""))
            elif kind == "tamper":
                where = [ev.get("siren"), ev.get("entity"), ev.get("room"), *(ev.get("contacts") or ev.get("sirens") or ev.get("rooms") or ())]
                out.append(" ".join([f"{hm} {ev.get('event')}", *dict.fromkeys(str(w) for w in where if w)]))
            elif kind == "garden":
                out.append(f"{hm} garden watch {ev.get('milestone')}")
            elif kind == "camera" and ev.get("burglary"):
                out.append(f"{hm} possible burglary sign on camera {ev.get('room')}: "
                           + str((ev.get("verdict") or {}).get("changes") or "?")[:120]
                           + (", a person is there" if ev.get("status") in HUMAN_STATUSES else ""))
            elif (kind == "camera" and ev.get("status") in HUMAN_STATUSES
                  and getattr(self.cfg.cameras.get(ev.get("room") or ""), "summary", False)):
                out.append(f"{hm} person on camera {ev.get('room')}")
        return out

    async def summarize(self, incident: str, test: bool = False) -> None:
        """Key pictures since the last summary (or the incident's start) -> Gemini -> notification.
        `test`: the vigie_alarm.summary_test service (no incident: the last 15 min)."""
        if self._summarizing or self.vision is None:
            return
        self._summarizing = True
        try:
            await self._summarize(incident, test)
        finally:
            self._summarizing = False

    async def _summarize(self, incident: str, test: bool = False) -> None:
        now, prev = time.time(), self.last_summary or {}
        same = prev.get("incident") == incident
        inc = self.incident_capture()
        since = prev["t"] if same else (inc["started"] if inc is not None and not test else now - 15 * 60)
        since = max(since - 5, now - 15 * 60)
        picked = pick_pictures(self._summary_pictures(since, now), self.cfg.summary.max_images,
                               [r for r, c in self.cfg.cameras.items() if c.summary])
        exists = await self.hass.async_add_executor_job(lambda: [os.path.exists(p.path) for p in picked])
        picked = [p for p, ok in zip(picked, exists) if ok]
        if not picked:
            await self._log("🧠 summary: no picture since the last one, skipped")
            return
        state = self.engine.state
        e = self.engine
        situation = (alarm_for(e.clock() - e.incident_started, e.trigger_reason if e.unarmed_alarm else None) if state == TRIGGERED else
                     "an entry countdown is running (the alarm goes off unless disarmed)" if state == PENDING
                     else f"the alarm is {state}") + (f" — {'night mode, ' if self.engine.arm_mode == ARMED_NIGHT else ''}the owner is inside" if self.engine.incident_night
                                                      or self.engine.arm_mode in NIGHT_MODES else "")
        notes = {r: c.note for r, c in self.cfg.cameras.items() if c.note and c.summary}
        prompt = summary_prompt(picked, situation, self._summary_events(since),
                                prev.get("text", "") if same else "", notes, template=self.cfg.prompts.summary,
                                household=self.cfg.prompts.household, language=self.cfg.language_name)
        ctx: dict[str, Any] = {"kind": "summary", "room": None}
        res: Optional[Summary] = await self._chain(self.strong_models(), prompt, [p.path for p in picked],
                                                   summary_schema(self.cfg.language_name), Summary.from_dict, budget=60, per_call=40, ctx=ctx)
        if self.engine.capture != incident and not test:
            return  # the incident ended meanwhile
        if res is None:
            await self._log(f"🧠 summary: Gemini unavailable ({len(picked)} pictures)")
            return
        key = picked[min(res.key_image, len(picked)) - 1]
        self.last_summary = {"incident": incident, "t": now, "text": res.text, "likelihood": res.likelihood,
                             "humans": res.humans, "model": res.model, "image": key.path,
                             "images": [p.path for p in picked],
                             # what the WhatsApp alert groups gets with it
                             "group_images": [list(x) for x in summary_tiles(key.path, picked,
                                                                             self.cfg.whatsapp.summary_collages)]}
        self.sessions.record_event({"kind": "summary", **{k: v for k, v in self.last_summary.items() if k != "t"},
                                    "calls": ctx.get("calls", []),
                                    "pictures": [dataclasses.asdict(p) for p in picked]})
        await self._log(f"🧠 summary ({res.model}, burglary {res.likelihood:.0%}): {res.text}", detail=False)
        if not test:
            self._emit("summary", {"likelihood": res.likelihood, "text": res.text, "image": media_url(key.path)})
        await self._notify(("🧪 " if test else "") + self.cfg.t("journal.summary_title", label=likelihood_label(res.likelihood, self.cfg.language),
                                                               likelihood=res.likelihood), res.text,
                           {"tag": "vigie_summary", "image": media_url(key.path), "url": "/vigie_alarm",
                            **({"actions": self.engine.alarm_buttons()} if not test and self.engine.state == TRIGGERED
                               else {}),
                            "level": "alarm" if res.likelihood >= 0.4 else "important"}, "" if test else "summary",
                           {"label": likelihood_label(res.likelihood, self.cfg.language), "likelihood": res.likelihood,
                            "text": res.text})
        if not test and self.engine.group_started:  # the alert groups, once told (if allowed: Vigie.handle)
            await self.handle([GroupPost(summary_text(res.likelihood, res.text, self.cfg.language), tuple(tuple(x) for x in self.last_summary["group_images"]),
                                         kind="summary", incident=self.engine.group_incident or "")])
        self._save()
        self.refresh()
