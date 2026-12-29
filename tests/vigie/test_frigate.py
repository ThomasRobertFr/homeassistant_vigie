"""Frigate's continuous footage: the setting, which Frigate camera a zone is, the copy of an incident's footage."""

import os
from datetime import datetime, timezone

import pytest
import yaml

import vigie_core as E  # noqa: E402 - loaded by conftest.py
from vigie_core import frigate as F
from vigie_core.config import ConfigError

RAW = yaml.safe_load("""
access: [{name: Alice, type: resident, code: "1234"}]
language: en
notify: {targets: [notify.mobile_app_phone]}
tts: {entity: tts.test}
entry: {zone: living}
zones:
  living: {contacts: [{entity: binary_sensor.door, name: Door, main: true}], sirens: [switch.siren_1_alarm], speakers: [{entity: media_player.living, volume: 0.5}],
           camera: {image: camera.living}}
gemini: {api_key: KEY, strong: [gemini-4-carbon]}
""")


def cam_with(frigate):
    raw = yaml.safe_load(yaml.safe_dump(RAW))
    if frigate != "absent":
        raw["zones"]["living"]["camera"]["frigate"] = frigate
    return E.parse_config(raw).cameras["living"]


def test_frigate_is_off_unless_set():
    for value in ("absent", None, False):
        assert cam_with(value).frigate is None


def test_frigate_on():
    for value in (True, {}):
        fr = cam_with(value).frigate
        assert fr is not None and fr.camera is None and fr.copy and (fr.before, fr.max) == (60, 1800)
    fr = cam_with({"camera": "salon", "copy": False, "before": 120, "max": 600}).frigate
    assert (fr.key, fr.camera, fr.copy, fr.before, fr.max) == ("living", "salon", False, 120, 600)


def test_frigate_refused():
    for value in ("salon", 3, {"cam": "salon"}, {"before": -1}, {"max": 10}):
        with pytest.raises(ConfigError):
            cam_with(value)


def test_resolve_from_the_image_entity():
    attrs = {"camera_name": "salon", "client_id": "frigate1"}
    assert F.resolve(None, attrs, ["frigate1"]) == (F.FrigateRef("frigate1", "salon"), "")
    assert F.resolve("other", attrs, ["frigate1", "frigate2"]) == (F.FrigateRef("frigate1", "other"), "")
    assert F.resolve(None, attrs, ["frigate2"]) == (None, "no_frigate")


def test_resolve_a_named_camera():
    assert F.resolve("salon", {}, ["frigate1"]) == (F.FrigateRef("frigate1", "salon"), "")
    assert F.resolve("salon", None, ["a", "b"]) == (None, "which_frigate")


def test_resolve_without_frigate():
    assert F.resolve(None, {"friendly_name": "Living"}, ["frigate1"]) == (None, "not_frigate")
    assert F.resolve("salon", {}, []) == (None, "no_frigate")


@pytest.mark.parametrize("instance, ref, instances, asked", [
    (None, "frigate", ["frigate"], True), (None, "frigate", [], True), (None, "frigate", ["frigate", "barn"], False),
    ("barn", "barn", ["frigate", "barn"], True), ("barn", "frigate", ["frigate", "barn"], False)])
def test_whose_address_frigate_url_is(instance, ref, instances, asked):
    assert F.asked_at(instance, F.FrigateRef(ref, "salon"), instances) is asked


def test_the_server():
    assert E.parse_config(RAW).frigate.url == ""  # none: nothing is asked
    f = E.parse_config({**RAW, "frigate": {"url": "http://nvr:5000/"}}).frigate
    assert (f.url, f.username, f.password, f.verify_ssl, f.instance) == ("http://nvr:5000", None, None, True, None)
    f = E.parse_config({**RAW, "frigate": {"url": "https://nvr:8971", "username": "vigie", "password": "pw", "verify_ssl": False}}).frigate
    assert (f.username, f.password, f.verify_ssl) == ("vigie", "pw", False)
    for bad, where in (({}, "url"), ({"url": "nvr:5000"}, "url"), ({"url": "http://me:pw@nvr:5000"}, "url"),
                       ({"url": "http://nvr", "username": "vigie"}, "password"), ({"url": "http://nvr", "password": "pw"}, "username")):
        with pytest.raises(ConfigError, match=f"frigate.{where}") as err:
            E.parse_config({**RAW, "frigate": bad})
        assert "pw" not in str(err.value)


def test_paths():
    assert F.clip_path("salon", 100.4, 400.6) == "api/salon/start/100/end/401/clip.mp4"
    assert F.still_path("salon", 1234.2) == "api/salon/recordings/1234/snapshot.jpg"
    assert F.still_path("salon", 1234, height=360) == "api/salon/recordings/1234/snapshot.jpg?height=360"
    assert F.vod_path("salon", 100.4, 400.6) == "vod/salon/start/100/end/401/master.m3u8"


def test_copy_windows():
    # 10 min 30 s incident, 60 s before: 11.5 min in clips of 5 min
    assert F.copy_windows(1000, 1630, before=60, most=1800) == [(940, 1240), (1240, 1540), (1540, 1630)]
    # capped: only the first `most` seconds
    assert F.copy_windows(1000, 99999, before=0, most=600) == [(1000, 1300), (1300, 1600)]
    assert F.copy_windows(1000, 1000.2, before=0, most=600) == [(1000, 1001)]


def test_footage_files():
    assert F.footage_dir("/media/cameras/", "incident_20261221_1430") == "/media/cameras/footage/incident_20261221_1430"
    t = datetime(2026, 12, 21, 14, 30, 5, tzinfo=timezone.utc).timestamp()
    assert F.clip_name("living", t, timezone.utc) == "living_20261221_143005.mp4"
    # the file's time stays inside the incident, so the purge keeps it with the incident
    assert F.file_time(940, 1240, 1000, 1630) == 1090
    assert F.file_time(900, 940, 1000, 1630) == 1000
    assert F.file_time(1600, 1900, 1000, 1630) == 1630


def test_copy_rooms():
    copying = ["living", "garden", "street"]
    # a real incident: every camera with frigate.copy, captured or not
    assert F.copy_rooms(copying, {"living"}, test=False) == copying
    # a test capture: only those it captured
    assert F.copy_rooms(copying, {"living", "bedroom"}, test=True) == ["living"]


def test_copy_starts_at_the_incident_start():
    assert F.copy_start(1000.0, 1000.4) == 1000.0
    assert F.copy_start(1000.0, 5000.0) == 1000.0  # the capture restarted with Home Assistant during the alarm
    assert F.copy_start(None, 5000.0) == 5000.0


def test_frigate_events_off_by_default():
    assert cam_with(True).frigate.events is False
    assert cam_with({"events": True}).frigate.events is True


ITEM = {"id": "1797845413.0-abc", "camera": "salon", "start_time": 1000.0, "end_time": 1030.0, "severity": "alert",
        "thumb_path": "/media/frigate/clips/review/thumb-salon-1797845413.0-abc.webp",
        "data": {"objects": ["person", "person"], "sub_labels": [], "zones": ["door"], "audio": []}}


def test_new_reviews():
    ongoing = {**ITEM, "id": "b", "end_time": None}
    old = {**ITEM, "id": "c", "start_time": 10.0}
    later = {**ITEM, "id": "d", "start_time": 1500.0}
    assert [i["id"] for i in F.new_reviews([later, ITEM, ongoing, old], set(), now=2000, since=500)] == [ITEM["id"], "d"]
    assert F.new_reviews([ITEM], {ITEM["id"]}, now=2000, since=500) == []
    assert F.new_reviews("not a list", set(), now=2000, since=500) == []


def test_review_event():
    assert F.thumb_path(ITEM) == "clips/review/thumb-salon-1797845413.0-abc.webp"
    assert F.thumb_path({"thumb_path": "/media/frigate/clips/../secrets"}) is None
    path = F.thumb_file("/media/cameras", "living", ITEM, timezone.utc)
    assert path == "/media/cameras/frigate/1970-01-01/living_001640_1797845413.0-abc.webp"
    ev = F.review_event(ITEM, path, "trace")
    assert (ev["t"], ev["end"], ev["mode"], ev["why"], ev["source"], ev["label"]) == (1000.0, 1030.0, "recording", "recording", "frigate", "person")
    assert ev["frames"] == [path] and ev["video"] is None



def test_recording_follows_the_shutter():
    assert F.recording_action("on", "on") == "turn_off"      # shutter closed, still recording: stop
    assert F.recording_action("on", "off") is None           # already stopped
    assert F.recording_action("off", "off") == "turn_on"     # shutter open, not recording: record
    assert F.recording_action("off", "on") is None


def test_recording_untouched_on_a_doubt():
    for priv in ("unavailable", "unknown", None, ""):
        assert F.recording_action(priv, "on") is None and F.recording_action(priv, "off") is None
    for rec in ("unavailable", "unknown", None):
        assert F.recording_action("on", rec) is None and F.recording_action("off", rec) is None


def test_recordings_switch_suffix():
    assert F.recordings_suffix("salon") == ":switch:salon_recordings"


# ---------------------------------------------------------------------------- missing footage (the cameras' health)
T0 = 1_800_000_000 // 60 * 60


def segs_of(a, b, skip=()):
    """10-s segments of [a, b), but those starting in one of the `skip` spans."""
    return [(t, t + 10) for t in range(a, b, 10) if not any(x <= t < y for x, y in skip)]


def test_footage_minutes():
    whole = segs_of(T0 - 60, T0 + 240)
    assert F.footage_minutes(whole, T0, T0 + 180) == {T0: [60, 0], T0 + 60: [60, 0], T0 + 120: [60, 0]}
    # a gap across two minutes: each its part
    holed = segs_of(T0 - 60, T0 + 240, [(T0 + 40, T0 + 90)])
    assert F.footage_minutes(holed, T0, T0 + 180) == {T0: [40, 20], T0 + 60: [30, 30], T0 + 120: [60, 0]}
    # nothing at all: all missing
    assert F.footage_minutes([], T0, T0 + 120) == {T0: [0, 60], T0 + 60: [0, 60]}


def test_footage_small_gaps_are_normal():
    assert F.footage_minutes([(T0 - 60, T0 + 30), (T0 + 33, T0 + 120)], T0, T0 + 60) == {T0: [60, 0]}
    # judged whole, not by its part in each minute: 2 s + 3 s is a gap of 5 s
    got = F.footage_minutes([(T0 - 60, T0 + 58), (T0 + 63, T0 + 180)], T0, T0 + 120)
    assert got == {T0: [58, 2], T0 + 60: [57, 3]}
    # a segment across the edge that Frigate didn't list: the margin takes it, not the first minute
    assert F.footage_minutes([(T0 - 52, T0 + 120)], T0, T0 + 60) == {T0: [60, 0]}


def test_footage_pauses_are_not_missing():
    holed = segs_of(T0 - 60, T0 + 660, [(T0 + 110, T0 + 300)])  # its recording off from T0 + 120 to T0 + 295
    got = F.footage_minutes(holed, T0, T0 + 600, [(T0 + 120, T0 + 295)])
    assert sorted(got) == [T0, *range(T0 + 360, T0 + 600, 60)]  # the minutes around it left out too
    assert all(v == [60, 0] for v in got.values())


def test_pause_log():
    log = F.PauseLog()
    log.state("unavailable", 0)
    log.state("on", 10)
    assert log.spans(20) == []
    log.state("off", 100)
    log.state("off", 100)  # looked at again
    log.state("unavailable", 150)  # Frigate restarts: still paused
    assert log.spans(200) == [(100, 200)]
    log.state("on", 300)
    assert log.spans(400) == [(100, 300)]
    log.state("off", 500)
    log.state("on", 500.8)  # Home Assistant restarting: no pause
    assert log.spans(600) == [(100, 300)]
    log.forget(301)
    assert log.spans(600) == []


def test_footage_window():
    now = T0 + 300
    assert F.footage_window(T0 + 0.4, now, [(T0, T0 + 280), (T0 + 280, T0 + 290.7)]) == (T0 + 1, T0 + 290)  # the newest filed
    assert F.footage_window(T0, now, [(T0, T0 + 200)]) == (T0, now - F.FOOTAGE_SETTLE)  # nothing since: missing
    assert F.footage_window(T0, now) == (T0, now - F.FOOTAGE_SETTLE)
    assert F.footage_window(T0 + 290, now, [(T0, T0 + 290.7)]) is None  # nothing new
    assert F.footage_window(T0, T0 + 10, [(T0, T0 + 99)]) == (T0, T0 + 10)  # never ahead of now
    late = T0 + 86400
    assert F.footage_window(T0, late, [(late - 9, late)]) == (late - F.FOOTAGE_CATCH_UP, late)  # Frigate away for a day


def test_footage_as_it_goes_adds_up():
    """Read every 20 s, segments filed 12 s late: the same minutes as measured at once, less than a minute behind."""
    segs = segs_of(T0 - 60, T0 + 600, [(T0 + 130, T0 + 250)])
    total, cursor = {}, float(T0)
    for now in range(T0 + 20, T0 + 540, 20):
        filed = [s for s in segs if s[1] + 12 <= now]
        window = F.footage_window(cursor, now, filed)
        if window is None:
            continue
        cursor = window[1]
        assert now - cursor <= F.FOOTAGE_SETTLE
        for m, (got, miss) in F.footage_minutes(filed, *window).items():
            t = total.setdefault(m, [0, 0])
            t[0] += got
            t[1] += miss
    whole = F.footage_minutes(segs, T0, T0 + 480)
    assert {m: total[m] for m in whole} == whole and whole[T0 + 180] == [0, 60]


def test_segments():
    assert F.segments([]) == []  # an answer: nothing recorded
    assert F.segments([{"start_time": 1, "end_time": 11.5}]) == [(1.0, 11.5)]
    assert F.segments({"message": "error"}) is None and F.segments([{"id": 1}]) is None
    assert F.recordings_path("living_room", 1.2, 9) == "api/living_room/recordings?after=1&before=9"


def test_camera_of_a_registry_entry():
    assert F.camera_of("01ABC:camera:living_room") == "living_room"
    assert F.camera_of("01ABC:switch:living_room_recordings") is None
    assert F.camera_of("living_room") is None and F.camera_of("01ABC:camera:") is None


# ----------------------------------------------------------------------- Frigate's own files, taken as they come

def _frigate_file(root, camera, t, age=60.0, data=b"x", now=1_800_000_000):
    d = datetime.fromtimestamp(t, timezone.utc)
    p = root / f"{d:%Y-%m-%d}" / f"{d:%H}" / camera / f"{d:%M.%S}.mp4"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    os.utime(p, (now - age, now - age))
    return p


def test_the_files_of_a_span_are_taken_once_across_the_hour(tmp_path):
    now = 1_800_000_000  # 2027-01-15 08:00:00 UTC
    files, out, done = tmp_path / "rec", tmp_path / "out", set()
    first = _frigate_file(files, "cam", now - 20)
    _frigate_file(files, "cam", now + 5)
    _frigate_file(files, "cam", now - 90)  # before the span
    _frigate_file(files, "other", now - 20)
    (first.parent / "notes.txt").write_text("x")

    def take(until=now + 60, **kw):
        return F.take_segments(str(files), "cam", "living", now - 30, until, str(out), timezone.utc, now, done, **kw)

    got = take()
    assert [(t - now, os.path.basename(p)) for t, p in got] == [
        (-20, "living_20270115_075940_seg.mp4"), (5, "living_20270115_080005_seg.mp4")]
    assert os.path.samefile(first, got[0][1])  # a link: no more room on the disk
    first.unlink()  # Frigate's retention
    assert os.path.getsize(got[0][1]) == 1
    assert take() == []


def test_a_file_still_being_written_waits(tmp_path):
    now, done = 1_800_000_000, set()
    p = _frigate_file(tmp_path / "rec", "cam", now - 20, age=1)
    _frigate_file(tmp_path / "rec", "cam", now - 10, data=b"")

    def take():
        return F.take_segments(str(tmp_path / "rec"), "cam", "r", now - 30, now, str(tmp_path / "o"), timezone.utc, now, done)

    assert take() == []
    os.utime(p, (now - 10, now - 10))
    assert len(take()) == 1


def test_files_on_another_disk_are_copied_and_no_folder_is_nothing(tmp_path, monkeypatch):
    now = 1_800_000_000
    p = _frigate_file(tmp_path / "rec", "cam", now - 20, data=b"abc")

    def link(*_):
        raise OSError(18, "cross-device link")

    monkeypatch.setattr(F.os, "link", link)
    args = "cam", "r", now - 30, now, str(tmp_path / "o"), timezone.utc, now
    (_, got), = F.take_segments(str(tmp_path / "rec"), *args, set())
    assert open(got, "rb").read() == b"abc" and not os.path.samefile(p, got)
    assert os.path.getmtime(got) == now - 60 and os.listdir(tmp_path / "o") == [os.path.basename(got)]
    assert F.take_segments("/nowhere", *args, set()) == []


def test_frigate_files_are_archived_with_the_pictures_clips_are_not():
    items = [(10, "/a.jpg"), (11, "/r_seg.mp4"), (12, "/clip.mp4")]
    assert [p for _, ps in E.late_chunks(items, timezone.utc) for p in ps] == ["/a.jpg", "/r_seg.mp4"]
    assert E.backfill_chunks(items[1:2], timezone.utc, prefix="backfill_footage")[0][0] == "backfill_footage_19700101_0000.tar.gz"


# ---------------------------------------------------------------------------- a review item and its sensor's event
OCC = "binary_sensor.living_person_occupancy"


def test_a_review_joins_the_event_its_sensor_made():
    own = {"t": 996.0, "sensor": "binary_sensor.living_person", "mode": "llm"}  # the camera's own detection
    first, second = {"t": 1000.3, "sensor": OCC, "mode": "evidence"}, {"t": 1020.0, "sensor": OCC, "mode": "llm"}
    before, after = {"t": 990.0, "sensor": OCC}, {"t": 1040.0, "sensor": OCC}
    events = [before, own, first, second, after]
    assert F.sensor_event(ITEM, events, {OCC}) is first
    assert F.sensor_event(ITEM, [before, own, after], {OCC}) is None  # another moment, another sensor
    assert F.sensor_event(ITEM, events, set()) is None  # Frigate's sensor isn't the zone's
    assert F.sensor_event(ITEM, [{**first, "frigate_id": "x"}], {OCC}) is None  # already another item's


def test_what_a_review_adds_to_an_event():
    ev = {"t": 1000.3, "sensor": OCC, "mode": "llm", "status": "pet", "frames": ["a.jpg"]}
    frames = ev["frames"]
    F.join_review(ev, ITEM, "/t.webp")
    assert ev["frames"] == ["a.jpg", "/t.webp"] and ev["frigate_thumb"] == "/t.webp" and frames == ["a.jpg"]
    assert (ev["frigate_id"], ev["frigate_label"], ev["status"], ev["t"]) == (ITEM["id"], "person", "pet", 1000.3)
    bare = {"t": 1000.3, "frames": []}
    F.join_review(bare, ITEM, None)
    assert bare["frames"] == [] and "frigate_thumb" not in bare
