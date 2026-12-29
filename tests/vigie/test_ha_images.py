"""What Vigie does when a camera's images fail, inside a real Home Assistant: Frigate frozen, in error, stopped or
slow, with the capture running or not, with a backup image, an HD frame, or nothing."""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from homeassistant.helpers import entity_registry as er  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from test_config_store import _custom  # noqa: E402,F401
from test_ha_safety import house  # noqa: E402,F401

from custom_components.vigie_alarm import cameras, capture, recordings, sources  # noqa: E402
from custom_components.vigie_alarm.core import RecordEvent, Verdict, live_image  # noqa: E402

JPEG = b"\xff\xd8\xff"
SENSOR = "binary_sensor.yard_person"
WAYS = ["frozen", "error", "refused", "slow", "gone"]


async def _fail(v, how, way, running):
    """The yard's usual image fails. Frozen with the capture running: its last image has just been taken once."""
    how["yard"] = way
    if way == "frozen" and running:
        await _until(lambda: not v._cam("yard").live.differs(JPEG + b"old"))


async def _until(cond, secs=8.0):
    end = time.monotonic() + secs
    while not cond():
        assert time.monotonic() < end, "timed out"
        await asyncio.sleep(0.01)


@pytest.fixture
async def yard(hass, house, monkeypatch, tmp_path):
    """The yard's camera, Frigate's: `how[entity]` is what each of its entities does. Times shortened."""
    v, *_ = house
    cam = v.cfg.cameras["yard"]
    er.async_get(hass).async_get_or_create("camera", "frigate", "yard", suggested_object_id="yard")
    for k, x in {"hd": "camera.yard_hd", "fallback": "camera.yard_own", "separate_queues": True, "every": 0.1, "hd_every": 0.3,
                 "direct_timeout": 0.3}.items():
        object.__setattr__(cam, k, x)
    object.__setattr__(v.cfg.storage, "root", str(tmp_path / "cameras"))
    monkeypatch.setattr(live_image, "FROZEN_AFTER", 0.35)
    monkeypatch.setattr(live_image, "STALE_MARGIN", 0.02)
    monkeypatch.setattr(live_image, "STALE_SLACK", 0.02)
    monkeypatch.setattr(capture, "PROVE_WAITS", (0.03, 0.03))
    monkeypatch.setattr(capture, "BACKOFF_BASE", 0.3)
    monkeypatch.setattr(capture, "BACKOFF_MAX", 0.3)
    monkeypatch.setattr(capture, "BACKUP_EVERY", 0.6)
    monkeypatch.setattr(cameras, "PERSON_CAPTURE_BEFORE", 0.6)
    monkeypatch.setattr(cameras, "PERSON_CAPTURE_WAIT", 0.25)
    how, n, asked, told, calls = {"yard": "live", "yard_hd": "live", "yard_own": "live"}, itertools.count(), [], [], []

    class Cam:
        def __init__(self, name):
            self.name = name

        async def async_camera_image(self):
            way = how[self.name]
            calls.append(self.name)
            if way == "refused":
                raise ConnectionError("refused")
            if way == "slow":
                await asyncio.sleep(5)
            if way == "error":
                return b'{"success":false}'
            if way == "frozen":
                return JPEG + b"old"
            return JPEG + f"{self.name} {next(n)}".encode()

    def entity(e):
        if how[e.split(".")[1]] == "gone":
            raise HomeAssistantError("Camera not found")
        return Cam(e.split(".")[1])

    async def verdict(models, images, *a, **k):
        asked.append([open(p, "rb").read()[3:].decode() for p in images])
        return Verdict(False, 0.0, False, "Nobody.", "fast")

    async def notify(title, message, data=None, kind="", fields=None, targets=None):
        told.append(kind)

    monkeypatch.setattr(v, "_camera_entity", entity)
    monkeypatch.setattr(v, "_llm_verdict", verdict)
    monkeypatch.setattr(v, "_notify", notify)
    await v.alarm_request("arm", "armed_away", by="Alice")
    await v.handle(v.engine.timer_fired("alarm_exit"))
    told.clear()

    async def detect():
        n0 = len(v.history["yard"])
        await v.handle(v.engine.person_detected("yard", sensor=SENSOR))
        await _until(lambda: len(v.history["yard"]) > n0 and not v.history["yard"][-1].get("pending"))
        return v.history["yard"][-1]

    async def capturing():
        object.__setattr__(v.cfg.capture, "rooms", ("yard",))
        v._start_continuous()
        await _until(lambda: v.capture_index.count("yard") >= 4)

    yield v, how, detect, capturing, asked, told, calls
    v._capture = None


@pytest.mark.parametrize("running", [True, False], ids=["capture", "no capture"])
@pytest.mark.parametrize("way", WAYS)
async def test_a_check_uses_the_backup_image(yard, way, running):
    v, how, detect, capturing, asked, told, _ = yard
    if running:
        await capturing()
    else:
        await v._fetch("yard", "direct")
    await _fail(v, how, way, running)
    ev = await detect()
    assert ev["status"] == "false_positive" and not told
    seen = asked[0]
    if way == "frozen" and running:  # not known yet: an HD frame taken since does as well
        assert any(x.startswith(("yard_own", "yard_hd")) for x in seen), seen
    else:
        assert ev["backup"] and any(x.startswith("yard_own") for x in seen), seen
    assert seen and "success" not in " ".join(seen) and seen.count("old") <= 1, seen


@pytest.mark.parametrize("running", [True, False], ids=["capture", "no capture"])
@pytest.mark.parametrize("way", WAYS)
async def test_without_a_backup_a_new_hd_frame_is_judged(yard, way, running):
    v, how, detect, capturing, asked, told, calls = yard
    how["yard_own"] = "refused"
    if running:
        await capturing()
    how["yard"] = way
    if running:
        await _until(lambda: v._cam("yard").fails["direct"] >= 2)
    calls.clear()
    await detect()
    assert "yard_hd" in calls and any(x.startswith("yard_hd") for x in asked[0]) and "old" not in asked[0] and not told


@pytest.mark.parametrize("running", [True, False], ids=["capture", "no capture"])
@pytest.mark.parametrize("way", WAYS)
async def test_no_live_image_at_all_is_never_nobody(yard, way, running):
    v, how, detect, capturing, asked, told, _ = yard
    if running:
        await capturing()
    how.update(yard_own="refused", yard_hd="refused")
    await asyncio.sleep(0.7 if running else 0)  # its HD frames from before are too old
    await _fail(v, how, way, running)
    ev = await detect()
    assert ev["status"] == "possible_human" and not asked and told == ["no_image"]


@pytest.mark.parametrize("way", ["live", "stuck", "refused"])
async def test_a_check_after_a_detection_sees_a_newer_image(yard, monkeypatch, tmp_path, way):
    """While the alarm goes off: the capture's image of after the detection, else a new one, never one of before."""
    v, how, _d, capturing, _a, _t, calls = yard
    monkeypatch.setattr(cameras, "CHECK_FRAME_WAIT", 0.6)
    await capturing()
    if way != "live":  # the capture takes nothing any more
        for task in v._capture["tasks"].values():
            task.cancel()
    if way == "refused":
        how.update(yard="refused", yard_own="refused", yard_hd="refused")
    await asyncio.sleep(0.05)
    assert v._fresh_frame("yard", None)  # a round of its own would take this one
    calls.clear()
    at = time.time()
    got = await v._check_image("yard", str(tmp_path / "check.jpg"), None, at)
    if way == "refused":
        assert got is None  # no image: the engine then believes a person sensor
    else:
        assert got[2] >= at and (way == "live" or calls)


async def test_a_frozen_image_leaves_the_capture_and_comes_back(yard):
    v, how, _, capturing, *_ = yard
    await capturing()
    st = v._cam("yard")
    t0 = time.time()
    how["yard"] = "frozen"
    await _until(lambda: v._on_backup("yard"))
    summary = v.camera_summary("yard")
    assert summary["backup"] and summary["failing"] and summary["every"] == pytest.approx(0.1)
    await _until(lambda: st.fallback_at > t0)
    kept = [open(p, "rb").read()[3:] for _t, p, _r, hd in v.capture_paths(t0, time.time(), ["yard"]) if not hd]
    assert kept.count(b"old") <= 1 and any(x.startswith(b"yard_own") for x in kept)  # its first copy was a new image
    how["yard"] = "live"
    await _until(lambda: not v._on_backup("yard"))
    assert not st.live.frozen and not v.camera_summary("yard")["backup"]


async def test_a_preview_after_the_last_frame_is_not_live(yard):
    v, how, *_ = yard
    await v._fetch("yard", "direct")
    how["yard"] = "frozen"
    assert await v._fetch("yard", "direct") and v._cam("yard").mem["direct"][0] == JPEG + b"old"
    await asyncio.sleep(0.4)
    how["yard_own"] = "refused"
    assert await v._fetch("yard", "direct") is None  # frozen
    v._cam("yard").live.digest = b"the last frame"  # the recorder now serves another old image
    assert await v._fetch("yard", "direct") is None and v._cam("yard").live.frozen


async def test_a_private_camera_is_not_asked_through_its_backup(hass, yard):
    v, how, *_, calls = yard
    object.__setattr__(v.cfg.cameras["yard"], "privacy_switch", "switch.yard_privacy")
    how["yard"] = "refused"
    hass.states.async_set("switch.yard_privacy", "on")
    assert await v._fetch("yard", "direct") is None and calls == ["yard"]
    hass.states.async_set("switch.yard_privacy", "unavailable")  # in doubt, an alarm request tries
    assert await v._fetch("yard", "direct") and calls[-1] == "yard_own"


async def test_a_late_check_uses_the_pictures_of_its_moment(yard):
    v, how, detect, _c, asked, told, calls = yard
    await detect()
    await detect()  # within the lock: its pictures only
    ev = v.history["yard"][-1]
    taken = [open(p, "rb").read()[3:].decode() for p in ev["frames"]]
    calls.clear()
    await v.handle(v.engine.timer_fired("person_recheck_yard"))
    await _until(lambda: ev["mode"] == "llm" and not ev.get("pending"))
    assert asked[-1] == [*taken, open(ev["frames"][-1], "rb").read()[3:].decode()][-4:] and not calls and ev["status"] == "false_positive"


async def test_a_late_check_without_them_never_says_nobody(yard):
    v, how, detect, _c, asked, told, _ = yard
    await detect()
    how.update(yard="refused", yard_own="refused", yard_hd="refused")
    await detect()
    how.update(yard="live", yard_own="live", yard_hd="live")  # back, but the moment is gone
    ev = v.history["yard"][-1]
    await v.handle(v.engine.timer_fired("person_recheck_yard"))
    await _until(lambda: ev["mode"] == "llm" and not ev.get("pending"))
    assert ev["status"] == "possible_human" and ev["verdict"] is None and told == ["no_image"]


async def test_an_image_that_is_not_frigates_may_stay_the_same(hass, yard):
    v, how, *_ = yard
    er.async_get(hass).async_remove("camera.yard")
    how["yard"] = "frozen"
    for _ in range(3):
        assert await v._fetch("yard", "direct")
        await asyncio.sleep(0.2)
    object.__setattr__(v.cfg.cameras["yard"], "frozen", True)
    how["yard_own"] = "refused"
    assert await v._fetch("yard", "direct") is None


async def test_what_is_told_when_the_images_stop(hass, yard):
    v, how, _d, capturing, _a, told, _ = yard
    await capturing()
    now, st = time.time(), v._cam("yard")
    v._look_at_sources(now + 60)
    assert not v.sources.blind  # just started: not judged yet
    st.live_at = now
    v._look_at_sources(now + 95)
    await _until(lambda: told)
    assert told == ["camera_blind"] and v.source_issues() == ["blind:yard"]
    v.engine.cam_up["yard"] = False  # it doesn't answer pings either: camera_lost says it
    v._look_at_sources(now + 100)
    assert v.source_issues() == []
    v.engine.cam_up["yard"] = True
    object.__setattr__(v.cfg.cameras["yard"], "privacy_switch", "switch.yard_privacy")
    hass.states.async_set("switch.yard_privacy", "on")
    v._look_at_sources(now + 200)
    hass.states.async_set("switch.yard_privacy", "off")
    v._look_at_sources(now + 260)
    assert v.source_issues() == [] and v._cam("yard").live.doubt


async def test_a_camera_that_restarts_is_not_blind(yard):
    v, how, _d, capturing, _a, told, _ = yard
    await capturing()
    now, st = time.time(), v._cam("yard")
    v._capture["tasks"]["yard"].cancel()
    v.engine.cam_up["yard"] = False
    st.live_at = now
    for s in range(0, 125, 5):
        v._look_at_sources(now + s)
    v.engine.cam_up["yard"] = True  # up again, its last image long ago
    for s in range(125, 205, 5):
        v._look_at_sources(now + s)
    assert not v.source_issues() and not told
    v._look_at_sources(now + 215)  # still none
    await _until(lambda: told)
    assert told == ["camera_blind"]


async def test_a_camera_whose_privacy_switch_does_not_answer_is_told(hass, yard):
    """Nothing of it is captured then (it may be private): the phone says so."""
    v, how, _d, capturing, _a, told, _ = yard
    object.__setattr__(v.cfg.cameras["yard"], "privacy_switch", "switch.yard_privacy")
    hass.states.async_set("switch.yard_privacy", "off")
    await capturing()
    now = time.time()
    hass.states.async_set("switch.yard_privacy", "unavailable")
    v._look_at_sources(now + 1)
    v._look_at_sources(now + 100)
    await _until(lambda: told)
    assert told == ["camera_blind"] and v.source_issues() == ["blind:yard"]


async def test_a_late_check_without_an_answer_blames_the_model(yard, monkeypatch):
    v, how, detect, _c, asked, told, _ = yard
    await detect()
    how.update(yard="refused", yard_own="refused", yard_hd="refused")
    await detect()
    how.update(yard="live", yard_own="live", yard_hd="live")

    async def none(*a, **k):
        return None

    monkeypatch.setattr(v, "_llm_verdict", none)
    ev = v.history["yard"][-1]
    await v.handle(v.engine.timer_fired("person_recheck_yard"))
    await _until(lambda: ev["mode"] == "llm" and not ev.get("pending"))
    assert told == ["llm_unavailable"]


async def _watch(v, secs):
    end = time.time() + secs
    while time.time() < end:
        v._look_at_sources(time.time())
        await asyncio.sleep(0.03)


@pytest.fixture
def judged_fast(monkeypatch):
    """A camera is judged and blind 100 times sooner."""
    monkeypatch.setattr(live_image, "BLIND_AFTER", 0.6)
    monkeypatch.setattr(sources, "SOURCE_GRACE", 0.9)


def _capture(v, **cam):
    for k, x in cam.items():
        object.__setattr__(v.cfg.cameras["yard"], k, x)
    object.__setattr__(v.cfg.capture, "rooms", ("yard",))
    v._start_continuous()


async def test_a_slow_capture_that_works_tells_nothing(yard, judged_fast):
    v, _how, _d, _c, _a, told, _ = yard
    _capture(v, every=1.2, hd_every=1.2, hd=None)  # an image every 120 s
    await _watch(v, 4)
    assert v._cam("yard").live_at and not told and not v.source_issues()


async def test_the_hd_frames_left_alone_are_all_taken(yard, judged_fast):
    v, how, _d, _c, _a, told, calls = yard
    how.update(yard="refused", yard_own="refused")
    _capture(v, every=0.1, hd_every=0.3)  # HD every 30 s: one in three would be blind in between
    await _watch(v, 4)
    assert calls.count("yard_hd") >= 9 and not told and not v._on_backup("yard")


@pytest.mark.parametrize("fallback", [None, "camera.yard_own"])
async def test_a_recorder_down_does_not_hold_the_hd_frames(yard, monkeypatch, fallback):
    """One queue for both, the default pace (10 / 20 s) and pauses (15 s), 50 times faster."""
    v, how, *_, calls = yard
    how.update(yard="refused", yard_own="refused")
    _capture(v, every=0.2, hd_every=0.4, separate_queues=False, fallback=fallback)
    await asyncio.sleep(3)
    assert calls.count("yard_hd") >= 5


async def test_the_backup_images_before_a_frozen_one_are_kept(yard):
    """Frigate fails, then answers again with its last frame: what its backup gave meanwhile is live."""
    v, how, *_ = yard
    how.update(yard="refused", yard_hd="refused")
    st = v._cam("yard")
    st.live.proved(JPEG + b"old", time.time())
    t0 = time.time()
    _capture(v)

    def saved():
        return [p for _t, p, _r, _hd in v.capture_paths(t0, time.time(), ["yard"])]

    await _until(lambda: len(saved()) >= 2)
    before = saved()
    how["yard"] = "frozen"
    await _until(lambda: st.live.frozen)
    assert set(before) <= set(saved()) and st.mem["direct"][0].startswith(JPEG + b"yard_own") and st.mem["direct"][1] > st.live.since
    assert "direct" in st.latest


@pytest.mark.parametrize("other", [True, False])
async def test_frigate_down_says_what_is_left(yard, monkeypatch, other):
    v, *_ = yard
    if not other:
        object.__setattr__(v.cfg.cameras["yard"], "fallback", None)
        object.__setattr__(v.cfg.cameras["yard"], "hd", None)
    sent = []
    monkeypatch.setattr(v, "_run", sent.extend)
    monkeypatch.setattr(v.sources, "update", lambda *a: [("frigate_down", ["yard"])])
    v._look_at_sources(time.time())
    assert ("own images" in sent[0].message) is other and ("no other image" in sent[0].message) is not other


async def test_a_lost_camera_leaves_its_last_picture(yard):
    """On its event in the journal, so the purge keeps it; and in the panel's state while it doesn't answer."""
    from custom_components.vigie_alarm.core.retention import media_paths

    v, _how, _detect, capturing, *_ = yard
    await capturing()
    await v.handle([RecordEvent({"kind": "tamper", "event": "camera_lost", "room": "yard", "alarm": "armed_away"})])
    ev = v.sessions.active["events"][-1]
    assert ev["event"] == "camera_lost" and os.path.isfile(ev["last_image"]) and time.time() - ev["last_image_t"] < 5
    assert ev["last_image"] in media_paths(v.sessions.sessions, prefix=v.cfg.storage.root)
    assert v.area_events["yard"][-1]["last_image"] == ev["last_image"]


async def test_an_uploaded_clip_gets_its_span(hass, house, monkeypatch, tmp_path):
    """New or from before an update: its start from its name, its length from ffmpeg, asked once."""
    v, *_ = house
    asked = []

    async def ffmpeg(*args):
        asked.append(args)
        return 1, "" if Path(args[-1]).read_bytes() == b"broken" else "  Duration: 00:00:42.50, start: 0.000000"

    async def no_frame(*_a):
        return False

    monkeypatch.setattr(v, "_ffmpeg", ffmpeg)
    monkeypatch.setattr(v, "_grab_frame", no_frame)
    object.__setattr__(v.cfg.storage, "root", str(tmp_path / "vigie"))
    start = int(time.time()) - 300
    stamp = lambda t: dt_util.as_local(dt_util.utc_from_timestamp(t)).strftime("%Y%m%d%H%M%S")  # noqa: E731
    for f in (f"door_{stamp(start)}.mp4", f"door_{stamp(start - 4)}.jpg", f"broken_{stamp(start - 200)}.mp4", f"old_{stamp(start - 9000)}.mp4"):
        (tmp_path / f).write_bytes(f.split("_")[0].encode())
        os.utime(tmp_path / f, (start + 50,) * 2)
    old = str(tmp_path / f"old_{stamp(start - 9000)}.mp4")
    v._rec_seen["yard"] = {old}
    v._history_add("yard", {"t": start - 9000, "why": "recording", "mode": "recording", "status": "trace", "video": old, "files": [old]})
    for _ in range(2):
        await v._scan_room("yard", str(tmp_path), [""], "%Y%m%d%H%M%S")
    clips = {os.path.basename(next(p for p in e.get("sources") or [e["video"]] if p.endswith(".mp4"))).split("_")[0]: (e["t"], e.get("clip"))
             for e in v.history["yard"] if e.get("video")}
    assert clips["door"] == (start - 4, [start, start + 42.5])  # its picture came first: the event's time isn't the clip's
    assert clips["old"][1] == [start - 9000, start - 9000 + 42.5]
    assert clips["broken"][1] is None and len(asked) == 3


async def test_clips_without_home_assistants_ffmpeg(hass, house, tmp_path, caplog):
    """Its integration not loaded: the clips are events all the same, the look ends, and it is said once."""
    v, *_ = house
    object.__setattr__(v.cfg.storage, "root", str(tmp_path / "vigie"))
    hass.data.pop("ffmpeg", None)
    start = int(time.time()) - 900
    for i in range(3):
        f = tmp_path / f"door_{dt_util.as_local(dt_util.utc_from_timestamp(start + 200 * i)):%Y%m%d%H%M%S}.mp4"
        f.write_bytes(b"x")
        os.utime(f, (start + 200 * i + 50,) * 2)
    for _ in range(2):
        await v._scan_room("yard", str(tmp_path), [""], "%Y%m%d%H%M%S")
    clips = [e for e in v.history["yard"] if e.get("video")]
    assert len(clips) == 3 and not any(e.get("clip") or e.get("frames") for e in clips)
    assert caplog.text.count("ffmpeg integration isn't loaded") == 1
    assert "ffmpeg gave no image" not in caplog.text and "no length read" not in caplog.text


@pytest.fixture
def clip(hass, house, monkeypatch, tmp_path):
    """A real clip as a Reolink writes them (fragmented, no index), 300 s ago, and HA's ffmpeg."""
    object.__setattr__(house[0].cfg.storage, "root", str(tmp_path / "vigie"))
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    start = int(time.time()) - 300
    f = tmp_path / f"door_{dt_util.as_local(dt_util.utc_from_timestamp(start)):%Y%m%d%H%M%S}.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=64x48:r=10:d=3", "-f", "lavfi", "-i", "sine=d=3",
                    "-g", "10", "-pix_fmt", "yuv420p", "-movflags", "frag_keyframe+empty_moov", str(f)], check=True)
    os.utime(f, (start + 50,) * 2)
    monkeypatch.setattr("homeassistant.components.ffmpeg.get_ffmpeg_manager", lambda _h: SimpleNamespace(binary="ffmpeg"))
    return f


@pytest.mark.parametrize("events,mode,detected", [("recording", "recording", None), ("person", "recording", "person"), ("", "footage", None)])
async def test_what_a_clip_becomes(hass, house, clip, monkeypatch, events, mode, detected):
    """recordings.events: a typed event, or footage only: in no session, still sent to the incident's folder, never made twice."""
    v, *_ = house
    session, sent = [], []

    async def to_folder(files, _folder):
        sent.extend(files)

    monkeypatch.setattr(type(v.sessions), "active", {"id": "s", "events": []})
    monkeypatch.setattr(v.sessions, "record_event", session.append)
    monkeypatch.setattr(v.engine, "capture", "incident_x")
    monkeypatch.setattr(v, "_ensure_in_folder", to_folder)
    for _ in range(2):
        await v._scan_room("yard", str(clip.parent), [""], "%Y%m%d%H%M%S", False, events)
    await hass.async_block_till_done()
    (ev,) = [e for e in v.history["yard"] if e.get("video")]
    assert (ev["mode"], ev.get("detected"), ev["status"]) == (mode, detected, "trace") and ev["clip"]
    assert bool(session) is bool(events) and sent == [ev["video"]] == ev["files"] and ev["sources"] == {str(clip): ev["video"]}


@pytest.mark.parametrize("on", [True, False])
async def test_a_new_clip_is_reindexed(hass, house, clip, on):
    v, *_ = house
    before, dated = clip.read_bytes(), clip.stat().st_mtime
    await v._scan_room("yard", str(clip.parent), [""], "%Y%m%d%H%M%S", on)
    (ev,) = [e for e in v.history["yard"] if e.get("video")]
    kept = Path(ev["video"])
    after = kept.read_bytes()
    assert clip.read_bytes() == before and kept.samefile(clip) is not on  # the camera's own is never rewritten
    assert round(ev["clip"][1] - ev["clip"][0]) == 3 and ("reindexed" in ev) is on
    assert b"moof" in before and (b"moof" in after) is not on and (after == before) is not on
    if on:
        assert after.index(b"moov") < after.index(b"mdat")
    assert kept.stat().st_mtime == clip.stat().st_mtime == dated and not list(clip.parent.rglob("*.part"))


@pytest.mark.parametrize("why", ["differs", "fails", "full"])
async def test_a_clip_not_proven_the_same_stays(hass, house, clip, monkeypatch, caplog, why):
    v, *_ = house
    before, real = clip.read_bytes(), v._ffmpeg

    async def ffmpeg(*args):
        if "+faststart" in args and why == "fails":
            return 1, "No space left on device"
        code, said = await real(*args)
        return code, said.replace("a", "b") if why == "differs" and "framehash" in args and args[3].endswith(".part") else said

    def full(*_a):
        raise OSError("disk full")

    monkeypatch.setattr(v, "_ffmpeg", ffmpeg)
    if why == "full":
        monkeypatch.setattr(recordings, "_replace", full)
    await v._scan_room("yard", str(clip.parent), [""], "%Y%m%d%H%M%S", True)
    (ev,) = [e for e in v.history["yard"] if e.get("video")]
    assert Path(ev["video"]).read_bytes() == clip.read_bytes() == before and ev["clip"] and "reindexed" not in ev  # still played
    assert "left as it is" in caplog.text and not list(clip.parent.rglob("*.part"))


@pytest.fixture
def uploads(hass, house, monkeypatch, tmp_path):
    """The yard's camera uploading into <tmp>/ftp/<day>/: (Vigie, upload(name, s ago), look(move))."""
    v, *_ = house
    object.__setattr__(v.cfg.storage, "root", str(tmp_path / "vigie"))
    ftp = tmp_path / "ftp"

    async def nothing(*_a):
        return 1, ""

    monkeypatch.setattr(v, "_ffmpeg", nothing)
    day = lambda t: dt_util.as_local(dt_util.utc_from_timestamp(t))  # noqa: E731

    def upload(kind, ago, content=b"x"):
        t = time.time() - ago
        f = ftp / f"{day(t):%Y/%m/%d}" / f"door_{day(t):%Y%m%d%H%M%S}.{kind}"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(content)
        os.utime(f, (t + 5,) * 2)
        return f

    async def look(move):
        subs = sorted({f"{day(time.time() - a):%Y/%m/%d}" for a in (86400, 0)})
        await v._scan_room("yard", str(ftp), subs, "%Y%m%d%H%M%S", move=move)
        return [e for e in v.history["yard"] if e.get("why") == "recording"]

    return v, upload, look


@pytest.mark.parametrize("move", [False, True])
async def test_the_camera_s_files_stay_or_are_taken_away(uploads, tmp_path, move):
    v, upload, look = uploads
    clip, other = upload("mp4", 300, b"clip"), upload("txt", 300)
    old = upload("mp4", 90000)  # from before: yesterday's folder, more than a day ago
    for _ in range(3):
        (ev,) = await look(move)
    assert clip.exists() is not move and other.exists() and old.exists()
    assert ev["video"].startswith(str(tmp_path / "vigie" / "clips" / "yard")) and Path(ev["video"]).read_bytes() == b"clip"
    # its picture comes after the clip was taken: the same event
    late = upload("jpg", 295, b"picture")
    for _ in range(2):
        (ev,) = await look(move)
    assert late.exists() is not move and [Path(p).read_bytes() for p in (*ev["frames"], ev["video"])] == [b"picture", b"clip"]
    assert set(ev["sources"]) == {str(clip), str(late)} and sorted(ev["sources"].values()) == sorted(ev["files"])
    # after a restart, nothing is taken twice
    v.history["yard"] = type(v.history["yard"])(json.loads(json.dumps(list(v.history["yard"]))), v.history["yard"].maxlen)
    v._rec_seen = {"yard": set(ev["sources"])}
    assert len(await look(move)) == 1 and len(list((tmp_path / "vigie").rglob("*.*"))) == 2


async def test_a_clip_that_cannot_be_taken_is_still_an_event(uploads, monkeypatch, caplog):
    def full(*_a):
        raise OSError("No space left on device")

    v, upload, look = uploads
    monkeypatch.setattr(recordings, "take_clip", full)
    clip = upload("mp4", 300)
    for _ in range(2):
        (ev,) = await look(True)
    assert ev["video"] == str(clip) and clip.exists() and caplog.text.count("left where it is") == 1


async def test_move_chosen_later_leaves_what_was_there(uploads):
    """The camera's files that Vigie already has a copy of, or knew before it made copies, are their owner's to clean up."""
    v, upload, look = uploads
    before, copied = upload("mp4", 900, b"before"), upload("mp4", 600, b"copied")
    v._history_add("yard", {"t": time.time() - 900, "why": "recording", "mode": "recording", "status": "trace", "video": str(before), "files": [str(before)]})
    v._rec_seen["yard"] = {str(before)}
    assert len(await look(False)) == 2
    new = upload("mp4", 300, b"new")
    evs = await look(True)
    assert before.exists() and copied.exists() and not new.exists()
    assert [Path(e["video"]).read_bytes() for e in evs] == [b"before", b"copied", b"new"] and evs[0]["video"] == str(before)


async def test_the_first_look_copies_what_is_there(uploads, tmp_path, monkeypatch):
    """An update, or a camera's folder just set: every clip of retention.recordings, and an older one that an incident points to."""
    day = 86400
    v, upload, look = uploads
    ftp = tmp_path / "ftp"
    cam = SimpleNamespace(recordings=str(ftp), recordings_folders="%Y/%m/%d", recordings_time="%Y%m%d%H%M%S", recordings_reindex=False,
                          recordings_events="recording", recordings_move=True)
    clip, pic = upload("mp4", 3 * day, b"clip"), upload("jpg", 3 * day - 5, b"picture")
    lone = upload("mp4", 2 * day, b"lone")
    frame = lone.parent / "frames" / f"{lone.stem}.jpg"  # an older Vigie took it from the clip
    frame.parent.mkdir()
    frame.write_bytes(b"frame")
    incident, unknown, old = upload("mp4", 20 * day, b"incident"), upload("mp4", 5 * day, b"unknown"), upload("mp4", 9 * day, b"old")
    gone = str(ftp / "2026" / "01" / "01" / "door_20260101000000.mp4")
    for ago, files, frames in ((3, [pic, clip], [pic]), (2, [lone], [frame]), (1, [gone], [])):
        v._history_add("yard", {"t": time.time() - ago * day, "why": "recording", "mode": "recording", "status": "trace",
                                "frames": [str(p) for p in frames], "video": str(files[-1]), "files": [str(p) for p in files]})
    v._rec_seen["yard"] = {str(clip), str(pic), str(lone), gone}  # _start_recordings
    told = {"kind": "camera", "t": time.time() - 20 * day, "video": str(incident)}
    v.sessions.system_events.append(told)
    originals = sorted(p for p in ftp.rglob("*") if p.is_file())
    await v._discover("yard", cam)

    def read(ev):
        return [Path(p).read_bytes() for p in (*ev["files"], *ev["frames"])]

    evs = [e for e in v.history["yard"] if e.get("why") == "recording"]
    assert [read(e) for e in evs[:-1]] == [[b"unknown"], [b"picture", b"clip", b"picture"], [b"lone", b"frame"]] and evs[-1]["video"] == gone
    vigie = str(tmp_path / "vigie" / "clips")
    kept = [e["video"] for e in evs[:-1]] + [told["video"]]
    assert all(p.startswith(vigie) for p in kept) and Path(kept[-1]).read_bytes() == b"incident"
    assert sorted(p for p in ftp.rglob("*") if p.is_file()) == originals and old in originals  # with `move` too: never taken away
    assert not any(b"old" == p.read_bytes() for p in Path(vigie).rglob("*.mp4"))
    # every original can go, and nothing is taken twice
    count = len(list(Path(vigie).rglob("*.*")))
    await v._discover("yard", cam)
    assert len(await look(True)) == len(evs) and len(list(Path(vigie).rglob("*.*"))) == count and clip.exists()
    shutil.rmtree(ftp)
    assert [read(e) for e in evs[:-1]][0] == [b"unknown"] and Path(kept[-1]).exists()


async def test_the_first_look_is_once_per_folder(hass, uploads, monkeypatch, tmp_path):
    v, *_ = uploads
    cam, asked = v.cfg.cameras["yard"], []
    object.__setattr__(cam, "recordings", str(tmp_path / "ftp"))

    async def discover(room, _cam):
        asked.append(room)
        v.clips_known[room] = _cam.recordings

    monkeypatch.setattr(v, "_discover", discover)
    for _ in range(2):
        await v._scan_recordings()
    assert asked == ["yard"] and v._data_to_save()["clips_known"] == {"yard": str(tmp_path / "ftp")}
    v._discovered.clear()  # after a restart: known
    await v._scan_recordings()
    object.__setattr__(cam, "recordings", str(tmp_path / "other"))  # another folder
    await v._scan_recordings()
    assert asked == ["yard", "yard"]
