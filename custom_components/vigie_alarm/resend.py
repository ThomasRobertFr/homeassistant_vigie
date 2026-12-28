"""Vigie runtime: what an outage kept from Drive, sent once it answers again (the rules: core/uplink.py).

- A file whose upload is HELD (Drive out of reach, or its four tries used up) stays on disk, claimed in
  `_incident_files`, its path in `_held`: the live capture's pictures, an event's, the backfill's, clips.
- One task runs while something waits or Drive is out of reach: a small request at `resend_pause` intervals, then what is
  held, the newest incident first: its pictures and Frigate's files as `late_<time>.tar.gz` archives of 5 min (core.capstore.late_chunks),
  the newest first, then its clips as they are. They use the backfill's slots: the live pictures go on meanwhile.
- An incident's last report that couldn't be sent is built again then.
- An outage is journalled, and notified if it holds an incident's files: when it starts, and once they are all sent.
- In memory only: a restart forgets what is held (the files stay on disk). During an alarm the backfill runs again then."""

from __future__ import annotations

import asyncio
import os
import time
from typing import Iterable

from homeassistant.util import dt as dt_util

from .base import VigieBase
from .core import FAILED, HELD, SENT, is_clip, late_chunks, no_answer, resend_pause, write_archive
from .core.clients import ApiError
from .util import _remove, day_stats

TAG = "gdrive_upload_error"


def _on_disk(paths: Iterable[str]) -> list[tuple[float, str]]:
    """[(time, path)] of those still there (executor)."""
    out = []
    for p in paths:
        try:
            out.append((os.path.getmtime(p), p))
        except OSError:
            continue
    return out


class ResendMixin(VigieBase):
    """What an outage kept from Drive. Mixed into Vigie (vigie.py)."""

    def _hold(self, paths: Iterable[str], folder: str) -> None:
        """These files of incident `folder` go to Drive later."""
        paths = list(paths)
        if not paths:
            return
        self._held.setdefault(folder, {}).update(dict.fromkeys(paths))
        self._incident_files.setdefault(folder, set()).update(os.path.basename(p) for p in paths)
        if self._uplink.down and self._late_sent is None and not self.duress.hides(folder):
            self._late_sent = 0
            err = (self.uploads.get("last_error") or {}).get("error", "?")
            self._spawn(self._notify(self.cfg.t("journal.drive_down_title"), self.cfg.t("journal.drive_down", error=err),
                                     {"tag": TAG, "level": "important"}, "drive_failed", {"error": err}), "Drive notification")
        self._resend_start()

    def _hold_report(self, folder: str) -> None:
        """This incident's last report couldn't be sent: built again once Drive answers."""
        self._late_reports.add(folder)
        self._resend_start()

    def _link_failed(self, name: str, err: ApiError) -> None:
        if self._uplink.failed(err, time.time()):
            day_stats(self.uploads, ok=0, failed=0, bytes=0)["last_error"] = {"t": time.time(), "file": name,
                                                                              "error": str(err)[:200]}
            if not self.duress_quiet():
                self._spawn(self._log(f"☁️ Drive doesn't answer ({err}): the pictures are kept, sent once it does",
                                      detail=False), "Drive log")
            self._resend_start()

    def _link_answered(self) -> None:
        gap = self._uplink.answered(time.time())
        if gap is not None and not self.duress_quiet():
            self._spawn(self._log(f"☁️ Drive answers again, after {gap / 60:.1f} min", detail=False), "Drive log")

    def _resend_start(self) -> None:
        if self._resending is None or self._resending.done():
            self._resending = self._spawn(self._resend_loop(), "Drive resend")

    async def _resend_loop(self) -> None:
        looks = sendings = 0
        while self._held or self._late_reports or self._uplink.down:  # nothing awaited between its end and the task's
            await asyncio.sleep(resend_pause(looks, sendings))
            if not await self._drive_answers():
                looks += 1
                continue
            looks = 0
            sendings = 0 if await self._resend_all() else sendings + 1

    async def _drive_answers(self) -> bool:
        assert self.drive is not None
        try:
            await self.drive.ping()
        except ApiError as err:
            if no_answer(err):
                return False  # a refusal is an answer: the sending will say what is wrong
        self._link_answered()
        return True

    async def _resend_all(self) -> bool:
        """What is held, sent. False: held again."""
        for folder in sorted(self._held, key=lambda f: f[-15:], reverse=True):  # <kind>_<date>_<time>
            if not await self._resend_folder(folder):
                return False
        for folder in list(self._late_reports):
            self._late_reports.discard(folder)  # once: a report that fails for another reason isn't tried for ever
            await self.incident_report(folder)
        if self._late_sent is not None and not self._held:
            n, self._late_sent = self._late_sent, None
            await self._notify(self.cfg.t("journal.drive_back_title"), self.cfg.t("journal.drive_back", files=n),
                               {"tag": TAG}, "drive_back", {"files": n})
        return True

    async def _resend_folder(self, folder: str) -> bool:
        held, t0 = self._held[folder], time.monotonic()
        waiting = list(held)  # more may come meanwhile: the next round's
        items = await self.hass.async_add_executor_job(_on_disk, waiting)
        there = {p for _, p in items}
        for p in waiting:  # purged since
            if p not in there:
                del held[p]
        sent = lost = archives = size_all = 0

        def done(paths: list[str], outcome: str) -> None:
            nonlocal sent, lost
            for p in paths:
                held.pop(p, None)
            if outcome == SENT:
                sent += len(paths)
            else:
                lost += len(paths)
                self._incident_files.get(folder, set()).difference_update(os.path.basename(p) for p in paths)

        outcome = SENT
        for name, paths in late_chunks(items, dt_util.get_default_time_zone()):
            outcome, _, size = await self._send_archive(name, paths, folder)
            if outcome == HELD:
                break
            done(paths, outcome)
            if outcome == SENT:
                archives, size_all = archives + 1, size_all + size
        if outcome != HELD:
            for p in (p for _, p in sorted(items, reverse=True) if is_clip(p)):
                outcome = await self._try_upload(p, folder, self._backfill_sem)
                if outcome == HELD:
                    break
                done([p], outcome)
        if self._late_sent is not None:
            self._late_sent += sent
        if sent or lost:
            await self._log(f"☁️ incident {folder}: {sent} late files sent ({archives} archives, {size_all / 1e6:.0f} MB) in "
                            f"{time.monotonic() - t0:.0f} s" + (f", ⚠️ {lost} refused" if lost else "")
                            + (f", {len(held)} still waiting" if held else ""), detail=False)
        if not held:
            self._held.pop(folder, None)
        return outcome != HELD

    async def _send_archive(self, name: str, paths: list[str], folder: str) -> tuple[str, int, int]:
        """These pictures as the archive `name` in incident `folder`: (what became of it, pictures, bytes)."""
        if self._uplink.down:
            return HELD, 0, 0  # not worth writing it
        tmp = f"{self.cfg.storage.tmp}/{folder}_{name}"
        try:
            n, size = await self.hass.async_add_executor_job(write_archive, tmp, paths)
            return await self._try_upload(tmp, folder, self._backfill_sem, name), n, size
        except OSError as err:
            await self._log(f"⚠️ incident {folder}: archive {name} not written: {err}", detail=False)
            return FAILED, 0, 0
        finally:
            await self.hass.async_add_executor_job(_remove, tmp)
