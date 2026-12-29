"""A camera's own recordings -> events: file grouping, config, and the session cap."""

import errno
import os
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
import yaml

import vigie_core as E  # noqa: E402 - loaded by conftest.py
from vigie_core import recordings as R

NOW = 1_800_000_000.0


def f(name, age=120.0):
    return name, NOW - age


def test_parse_names():
    assert E.parse_recording_name("Front door_00_20261127162107.jpg") == (datetime(2026, 11, 27, 16, 21, 7), "jpg")
    assert E.parse_recording_name("Front door_00_20261127162102.MP4") == (datetime(2026, 11, 27, 16, 21, 2), "mp4")
    for bad in ("notes.txt", "Front door_00_20261327162107.jpg", "Front door_00_2026112716.jpg"):
        assert E.parse_recording_name(bad) is None


def test_clip_and_picture_are_one_event():
    recs = E.group_recordings([f("Front door_00_20261127162107.jpg"), f("Front door_00_20261127162102.mp4")])
    assert len(recs) == 1
    assert (recs[0].mp4, recs[0].jpg) == ("Front door_00_20261127162102.mp4", "Front door_00_20261127162107.jpg")
    assert recs[0].start == datetime(2026, 11, 27, 16, 21, 2)  # the clip's start


def test_two_clips_in_a_row_are_two_events():
    recs = E.group_recordings([f("Front door_00_20261127005536.mp4"), f("Front door_00_20261127005546.mp4"),
                               f("Front door_00_20261127005550.jpg")])
    assert [(r.mp4, r.jpg) for r in recs] == [("Front door_00_20261127005536.mp4", None),
                                             ("Front door_00_20261127005546.mp4", "Front door_00_20261127005550.jpg")]


def test_far_apart_files_are_separate_events_and_other_files_ignored():
    recs = E.group_recordings([f("Front door_00_20261127001748.mp4"), f("Front door_00_20261127001753.jpg"),
                               f("Front door_00_20261127002455.mp4"), f("README.txt")])
    assert len(recs) == 2 and recs[1].jpg is None


def test_orphan_picture_and_input_order():
    recs = E.group_recordings([f("Front door_00_20261127100000.jpg"), f("Front door_00_20261127090000.jpg")])
    assert [r.start.hour for r in recs] == [9, 10] and all(r.mp4 is None for r in recs)


def test_second_picture_during_a_clip_joins_it():
    # 11:50:26 clip, its picture 4 s later, a second detection's picture a minute later
    recs = E.group_recordings([f("Front door_00_20261128115026.mp4"), f("Front door_00_20261128115030.jpg"),
                               f("Front door_00_20261128115131.jpg"), f("Front door_00_20261128120258.mp4")])
    assert len(recs) == 2
    assert (recs[0].jpg, recs[0].extra) == ("Front door_00_20261128115030.jpg", ["Front door_00_20261128115131.jpg"])
    assert recs[0].names == ["Front door_00_20261128115030.jpg", "Front door_00_20261128115131.jpg",
                             "Front door_00_20261128115026.mp4"]


def test_picture_just_before_a_clip_without_one_is_its_picture():
    recs = E.group_recordings([f("Front door_00_20261128100000.jpg"), f("Front door_00_20261128100045.mp4")])
    assert len(recs) == 1
    assert (recs[0].jpg, recs[0].mp4, recs[0].start) == ("Front door_00_20261128100000.jpg",
                                                         "Front door_00_20261128100045.mp4", datetime(2026, 11, 28, 10))


def test_a_follow_on_clip_has_no_picture_and_a_late_lone_picture_stays_alone():
    recs = E.group_recordings([f("Front door_00_20261128082546.mp4"), f("Front door_00_20261128082552.jpg"),
                               f("Front door_00_20261128082632.mp4"), f("Front door_00_20261128083500.jpg")])
    assert [(r.jpg, r.mp4) for r in recs] == [("Front door_00_20261128082552.jpg", "Front door_00_20261128082546.mp4"),
                                             (None, "Front door_00_20261128082632.mp4"),
                                             ("Front door_00_20261128083500.jpg", None)]


def test_settled_waits_for_the_upload():
    rec = E.group_recordings([("Front door_00_20261127162102.mp4", NOW - 10)])[0]
    assert not E.settled(rec, NOW)
    assert E.settled(rec, NOW + 25)


RAW = yaml.safe_load("""
access: [{name: Alice, type: resident, code: "1234"}]
language: en
notify:
  targets: [notify.mobile_app_phone]
tts: {entity: tts.test}
entry: {zone: living}
zones:
  living: {contacts: [{entity: binary_sensor.porte, name: Porte, main: true}], sirens: [switch.siren_1_alarm],
          speakers: [{entity: media_player.living, volume: 0.5}]}
  bedroom: {sirens: [switch.siren_2_alarm], speakers: [{entity: media_player.bedroom, volume: 0.5}]}
  street: {camera: {alarm: false, image: camera.doorbell, recordings: /media/cameras/frontdoor/}}
gemini: {api_key: KEY, strong: [gemini-4-carbon]}
night: {zone: bedroom}
""")


def test_config_recordings_folder():
    assert E.parse_config(RAW).cameras["street"].recordings == "/media/cameras/frontdoor"


def test_config_recordings_layout():
    cam = E.parse_config(RAW).cameras["street"]
    assert (cam.recordings_folders, cam.recordings_time) == ("%Y/%m/%d", "%Y%m%d%H%M%S")  # a typical camera's layout
    raw = yaml.safe_load(yaml.safe_dump(RAW))
    raw["zones"]["street"]["camera"]["recordings"] = {"path": "/media/ftp/cam1/", "folders": "",
                                                       "time": "%Y-%m-%d_%H-%M-%S"}
    cam = E.parse_config(raw).cameras["street"]
    assert (cam.recordings, cam.recordings_folders, cam.recordings_time) == ("/media/ftp/cam1", "", "%Y-%m-%d_%H-%M-%S")


@pytest.mark.parametrize("value,match", [
    ({"folders": "%Y%m%d"}, "recordings.path: missing"),
    ({"path": "/media/x", "folders": "%Y/%H"}, "folders: %H is not supported"),
    ({"path": "/media/x", "folders": "../%Y"}, "folders: no '..'"),
    ({"path": "/media/x", "time": "%Y%m%d%H%M"}, "time: needs"),
    ({"path": "/media/x", "folders": "", "time": "%H%M%S"}, "time: needs"),
    ({"path": "/media/x", "folders": "%Y/%m", "time": "%H%M%S"}, "time: needs"),
    ({"path": "/media/x", "files": "link"}, "recordings.files: copy .* or move"),
    ({"path": "/media/x", "time": "%s"}, "time: %s is not supported"),
    ({"path": "/media/x", "pattern": "x"}, "unknown key"),
    ({"path": "/config/x"}, "expected a folder under /media"),
    ({"path": "/media/x", "reindex": "often"}, "recordings.reindex"),
    ({"path": "/media/x", "events": "cat"}, "recordings.events: expected true, false, person or motion"),
    ({"path": "/media/x", "events": None}, "recordings.events"),
])
def test_config_recordings_layout_errors(value, match):
    raw = yaml.safe_load(yaml.safe_dump(RAW))
    raw["zones"]["street"]["camera"]["recordings"] = value
    with pytest.raises(E.ConfigError, match=match):
        E.parse_config(raw)


def test_the_camera_s_files_are_only_taken_away_when_asked():
    raw = yaml.safe_load(yaml.safe_dump(RAW))
    for value, move in (("/media/x", False), ({"path": "/media/x"}, False), ({"path": "/media/x", "files": "copy"}, False),
                        ({"path": "/media/x", "files": "move"}, True)):
        raw["zones"]["street"]["camera"]["recordings"] = value
        cam = E.parse_config(raw).cameras["street"]
        assert cam.recordings_move is move and cam.recordings_chosen is ("files" in value)


def test_the_date_from_the_folder():
    """A name with the time alone: its folder says the day."""
    assert R.folder_day("2026-12-29", "%Y-%m-%d") == {"Y": 2026, "m": 12, "d": 29} and R.folder_day("", "") == {}
    assert R.folder_day("26/02/29", "%y/%m/%d") == {"Y": 2026, "m": 2, "d": 29} and R.folder_day("other", "%Y") == {}
    day = R.folder_day("2026-12-29", "%Y-%m-%d")
    assert E.parse_recording_name("14-30-05.mp4", "%H-%M-%S", day) == (datetime(2026, 12, 29, 14, 30, 5), "mp4")
    assert E.parse_recording_name("14-30-05.mp4", "%H-%M-%S") is None
    assert E.parse_recording_name("14-30-05.mp4", "%H-%M-%S", R.folder_day("26/02/29", "%y/%m/%d")) is None  # no such day
    assert E.parse_recording_name("cam_12-28_23-59-59.jpg", "%m-%d_%H-%M-%S", day) == (datetime(2026, 12, 28, 23, 59, 59), "jpg")  # the name wins
    (rec,) = E.group_recordings([("14-30-05.mp4", NOW), ("14-30-09.jpg", NOW)], "%H-%M-%S", day)
    assert rec.start == datetime(2026, 12, 29, 14, 30, 5) and rec.mp4 and rec.jpg
    raw = yaml.safe_load(yaml.safe_dump(RAW))
    raw["zones"]["street"]["camera"]["recordings"] = {"path": "/media/x", "folders": "%Y-%m-%d", "time": "%H-%M-%S"}
    assert E.parse_config(raw).cameras["street"].recordings_time == "%H-%M-%S"


AT = datetime(2026, 12, 29, 14, 30, 5)
KEPT = "clips/street/2026-12-29/street_20261229_143005_clip"


@pytest.fixture
def upload(tmp_path):
    src = tmp_path / "ftp" / "a.mp4"
    src.parent.mkdir()
    src.write_bytes(b"clip")
    os.utime(src, (1000, 1000))
    return src


@pytest.mark.parametrize("other_disk", [False, True])
@pytest.mark.parametrize("move", [False, True])
def test_a_clip_is_taken(tmp_path, upload, monkeypatch, move, other_disk):
    def refused(*_a):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    if other_disk:
        monkeypatch.setattr(R.os, "link", refused)
        monkeypatch.setattr(R.os, "rename", refused)
    dst = R.take_clip(str(upload), str(tmp_path), "street", AT, "mp4", move)
    assert dst == str(tmp_path / f"{KEPT}.mp4") and open(dst, "rb").read() == b"clip" and os.stat(dst).st_mtime == 1000
    assert upload.exists() is not move and not list(tmp_path.rglob("*.part"))
    if not move:
        assert os.path.samefile(upload, dst) is not other_disk
        assert R.take_clip(str(upload), str(tmp_path), "street", AT, "mp4", move) == dst  # known: not twice
        upload.unlink()  # the camera's (or its owner's) to delete: Vigie's stays
        assert open(dst, "rb").read() == b"clip"


def test_two_clips_of_the_same_second(tmp_path, upload):
    R.take_clip(str(upload), str(tmp_path), "street", AT, "mp4", False)
    other = tmp_path / "ftp" / "b.mp4"
    other.write_bytes(b"other")
    assert R.take_clip(str(other), str(tmp_path), "street", AT, "mp4", True) == str(tmp_path / f"{KEPT}_2.mp4")


@pytest.mark.parametrize("move", [False, True])
def test_a_full_disk_leaves_the_camera_s_file(tmp_path, upload, monkeypatch, move):
    def refused(*_a):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    def full(_src, dst):
        open(dst, "wb").close()
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(R.os, "link", refused)
    monkeypatch.setattr(R.os, "rename", refused)
    monkeypatch.setattr(R.shutil, "copy2", full)
    with pytest.raises(OSError):
        R.take_clip(str(upload), str(tmp_path), "street", AT, "mp4", move)
    assert upload.read_bytes() == b"clip" and not list(tmp_path.rglob("*.part"))


def test_a_real_copy_leaves_room_on_the_disk(tmp_path, upload, monkeypatch):
    def refused(*_a):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(R.os, "link", refused)
    monkeypatch.setattr(R.shutil, "disk_usage", lambda _p: SimpleNamespace(free=R.KEEP_FREE))
    with pytest.raises(OSError, match="free space"):
        R.take_clip(str(upload), str(tmp_path), "street", AT, "mp4", False)
    assert upload.exists() and not list(tmp_path.rglob("*clip*.mp4*"))


def test_other_name_layouts():
    t = "%Y-%m-%d_%H-%M-%S"
    assert E.parse_recording_name("cam1_2026-11-27_16-21-07.jpg", t) == (datetime(2026, 11, 27, 16, 21, 7), "jpg")
    assert E.parse_recording_name("cam1_20261127162107.jpg", t) is None
    # Another vendor's format: milliseconds and a suffix after the time; the IP's digits before it don't match
    assert E.parse_recording_name("192.0.2.64_01_20261127162107123_MOTION.jpeg") == \
        (datetime(2026, 11, 27, 16, 21, 7), "jpg")
    recs = E.group_recordings([("a_2026-11-27_16-21-02.mp4", NOW), ("a_2026-11-27_16-21-07.jpg", NOW)], t)
    assert len(recs) == 1 and recs[0].mp4 and recs[0].jpg


def test_sub_folders_and_paths():
    days = [datetime(2026, 11, 30), datetime(2026, 12, 1)]
    assert E.recording_subs(days) == ["2026/11/30", "2026/12/01"]
    assert E.recording_subs(days, "%Y-%m") == ["2026-11", "2026-12"]
    assert E.recording_subs([datetime(2026, 12, 1), datetime(2026, 12, 2)], "%Y%m") == ["202612"]  # no repeat
    assert E.recording_subs(days, "") == [""]
    assert E.recording_path("/media/x", "", "a.jpg") == "/media/x/a.jpg"
    assert E.recording_path("/media/x", "2026/12/01", "a.jpg") == "/media/x/2026/12/01/a.jpg"


def test_a_camera_out_of_the_alarm():
    assert E.parse_config(RAW).cameras["street"].alarm is False
    raw = yaml.safe_load(yaml.safe_dump(RAW))
    del raw["zones"]["street"]["camera"]["alarm"]
    assert E.parse_config(raw).cameras["street"].alarm is True  # default


@pytest.mark.parametrize("value", ["/config/x", "media/x", "/media/../etc"])
def test_config_recordings_must_be_under_media(value):
    raw = yaml.safe_load(yaml.safe_dump(RAW))
    raw["zones"]["street"]["camera"]["recordings"] = value
    with pytest.raises(E.ConfigError, match="recordings"):
        E.parse_config(raw)


def test_session_cap_drops_pictures_with_nothing_in_them_first():
    sm = E.SessionManager(max_events_per_session=5)
    sm.on_alarm_state(None, "armed_away", {"arm_mode": "armed_away"}, now=NOW)
    sess = sm.active
    sm.record_event({"kind": "camera", "status": "human", "room": "living"}, now=NOW + 1)
    for i in range(10):
        sm.record_event({"kind": "camera", "status": "trace", "room": "doorbell"}, now=NOW + 2 + i)
    events = sess["events"]
    assert len(events) == 5
    assert sum(e.get("status") == "human" for e in events) == 1  # the real event stayed
    assert not any(e.get("room") == "doorbell" and e is events[0] for e in events)  # the oldest picture went first


def test_a_clips_span_is_its_own():
    """From the clip's name, not its event's time (a picture may come first), and the length ffmpeg reads."""
    said = "Input #0, mov,mp4, from 'x.mp4':\n  Duration: 00:01:41.98, start: 0.000000, bitrate: 4229 kb/s"
    assert E.clip_length(said) == pytest.approx(101.98)
    assert E.clip_length("Duration: N/A, bitrate: N/A") == 0 == E.clip_length("x.mp4: No such file or directory")
    tz = timezone.utc
    start = datetime(2026, 11, 27, 16, 21, 2, tzinfo=tz).timestamp()
    assert E.clip_span("Front door_00_20261127162102.mp4", E.DEFAULT_TIME, tz, 42.5) == [start, start + 42.5]
    assert E.clip_span("Front door_00_20261127162102.mp4", E.DEFAULT_TIME, tz, 0) is None
    assert E.clip_span("clip.mp4", E.DEFAULT_TIME, tz, 42) is None


def test_a_clip_running_as_the_window_starts_is_in_it():
    from vigie_core.panel_state import history_window
    evs = [{"t": 10.0, "clip": [5.0, 50.0]}, {"t": 20.0}, {"t": 60.0}, {"t": 200.0, "clip": [195.0, 240.0]}]
    assert [e["t"] for e in history_window(evs, (), (), 0, 40.0, 100.0)] == [10.0, 60.0]


def test_config_recordings_reindex():
    raw = yaml.safe_load(yaml.safe_dump(RAW))
    for value, on in (("/media/x", False), ({"path": "/media/x"}, False), ({"path": "/media/x", "reindex": True}, True)):
        raw["zones"]["street"]["camera"]["recordings"] = value
        assert E.parse_config(raw).cameras["street"].recordings_reindex is on


def test_config_recordings_events():
    raw = yaml.safe_load(yaml.safe_dump(RAW))
    for value, kind in (("/media/x", "recording"), ({"path": "/media/x"}, "recording"), ({"path": "/media/x", "events": True}, "recording"),
                        ({"path": "/media/x", "events": False}, ""), ({"path": "/media/x", "events": "person"}, "person")):
        raw["zones"]["street"]["camera"]["recordings"] = value
        assert E.parse_config(raw).cameras["street"].recordings_events == kind


def test_footage_only_clips_are_no_events():
    from vigie_core.panel_state import footage_clips
    from vigie_core.report import extra_camera_events
    foot = lambda a, b, **k: {"t": a, "room": "street", "mode": "footage", "why": "footage", "clip": [a, b], "video": f"/media/{a}.mp4", **k}  # noqa: E731
    evs = [foot(5.0, 50.0), foot(60.0, 70.0), foot(80.0, 90.0, clip=None), foot(200.0, 240.0),
           {"t": 65.0, "mode": "recording", "why": "recording", "clip": [65.0, 75.0], "video": "/media/e.mp4"}]
    assert footage_clips(evs, 40.0, 100.0) == [{"clip": [5.0, 50.0], "video": "/media/5.0.mp4"}, {"clip": [60.0, 70.0], "video": "/media/60.0.mp4"}]
    assert E.is_recording(evs[0]) and E.is_footage(evs[0]) and not E.is_footage(evs[-1])  # kept as long as a recording
    assert [e["t"] for e in extra_camera_events([], {"street": evs}, {}, 0.0, 300.0)] == [65.0]


def test_the_same_media():
    a = "#tb 0: 1/90000\n#codec_id 0: h264\n0, 0, 0, 1, 10, aa\n1, 0, 0, 1, 5, bb\n0, 1, 1, 1, 10, cc\n"
    other_order = "#tb 0: 1/90000\n#codec_id 0: h264\n0, 0, 0, 1, 10, aa\n0, 1, 1, 1, 10, cc\n1, 0, 0, 1, 5, bb\n"
    assert E.same_media(a, a) and E.same_media(a, other_order) and E.same_media(a, a.replace("cc", "cc, S=1, 10, dd"))
    assert not E.same_media(a, a.replace("cc", "cd")) and not E.same_media(a, a.rsplit("0, 1", 1)[0])  # a packet altered, lost
    assert not E.same_media(a, a.replace("0, 1, 1", "0, 2, 2")) and not E.same_media("", "")  # moved in time; nothing read
