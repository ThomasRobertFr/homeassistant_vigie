"""More HD images: the capture's timing, decimal settings, the prompts saying each image's resolution."""


import copy

import pytest
from test_engine import RAW, RAWE

import vigie_core as E  # noqa: F401  (conftest loads custom_components/vigie_alarm/core as this package)


def test_hd_slot_every():
    assert E.hd_slot_every(3.3, 10) == 3  # every third image an HD frame
    assert E.hd_slot_every(5, 30) == 6
    assert E.hd_slot_every(5, 5) == 1 and E.hd_slot_every(5, 3) == 1  # every image HD
    with pytest.raises(ValueError):
        E.hd_slot_every(0, 10)


def test_capture_config_decimals_and_checks():
    raw = copy.deepcopy(RAW)
    raw["capture"] = {"every": 2.5, "hd_every": 10}
    cfg = E.parse_config(raw)
    assert cfg.capture.every == 2.5 and cfg.capture.hd_every == 10 and isinstance(cfg.capture.hd_every, int)
    raw["capture"] = {"every": 5, "hd_every": 3}
    with pytest.raises(E.ConfigError, match="capture.hd_every"):
        E.parse_config(raw)
    raw["capture"] = {"every": "fast"}
    with pytest.raises(E.ConfigError, match="capture.every"):
        E.parse_config(raw)


def test_the_capture_rates_take_decimals_in_the_editor():
    from vigie_core.schema import node_at
    assert node_at("capture.every").kind == node_at("capture.hd_every").kind == "duration"
    assert E.parse_config({**copy.deepcopy(RAWE), "capture": {"every": 0.5}}).capture.every == 0.5


def test_is_hd():
    assert E.is_hd("/media/cameras/x_hd.jpg") and E.is_hd("/media/cameras/living_20261202_101010_trace_hd.jpg")
    assert not E.is_hd("/media/cameras/x_3.jpg")


def test_sequence_phrase():
    p = E.sequence_phrase([False, False, True, False], 3.3)
    assert p.startswith("4 frame(s) from the same camera, captured about 3.3 seconds apart")
    assert "frame 3 is high-resolution, the others low-resolution" in p
    assert "frames 1 and 3 are high-resolution" in E.sequence_phrase([True, False, True], 3.3)
    assert E.sequence_phrase([True, True], 3).endswith("all high-resolution")
    assert E.sequence_phrase([False], 3.3) == "one low-resolution frame from the camera"


def test_room_check_prompt_resolutions():
    mixed = E.room_check_prompt("living", 30, hd=(False, True))
    assert "image 1 (low resolution) was taken about 30 seconds earlier, image 2 (high resolution) is the latest" in mixed
    assert "not a change" in mixed
    same = E.room_check_prompt("living", 30, hd=(True, True))
    assert "image 2 (high resolution)" in same and "not a change" not in same
    one = E.room_check_prompt("living", None, hd=(True,))
    assert "one image, the latest (high resolution)" in one
    assert "resolution" not in E.room_check_prompt("living", 30)  # unknown: nothing said


def test_retime_puts_an_hd_frame_at_the_target():
    # every 3.3 s, HD every 3rd slot; the next check needs an HD frame starting at t=100
    slot, count = E.retime(now=90, target=100, every=3.3, k=3)
    assert 90 <= slot < 90 + 3.3
    n = round((100 - slot) / 3.3)  # the slots up to the target
    assert abs(slot + n * 3.3 - 100) < 1e-9 and (count + n) % 3 == 2  # that slot is an HD one
    # a target far away: the grid still lands on it, the next slot within `every`
    slot, count = E.retime(now=0, target=1000, every=5, k=6)
    assert 0 <= slot < 5 and (count + round((1000 - slot) / 5)) % 6 == 5
    # a target already passed: the next slot is now, an HD frame
    assert E.retime(now=10, target=9, every=3, k=3) == (9, 2)


def test_person_check_borrows_the_capture_only_when_dense_enough():
    window = 7 + 3.5  # const.PERSON_CAPTURE_BEFORE + PERSON_CAPTURE_WAIT
    assert E.capture_feeds_person_check(3.3, 4, window)  # a typical capture: 4 images ~3.3 s apart
    assert not E.capture_feeds_person_check(10, 4, window)  # the default rate: its own direct images
    assert E.capture_feeds_person_check(10, 1, window)  # one image is always there
    assert E.capture_feeds_person_check(5, 3, window) and not E.capture_feeds_person_check(6, 3, window)



def test_slot_action():
    assert E.slot_action("direct", True, True) == "take"  # a still never waits for HD
    assert E.slot_action("hd", False, False) == "take"  # one queue: the loop waits, as before
    assert E.slot_action("hd", True, False) == "background"  # separate: the next stills stay on time
    assert E.slot_action("hd", True, True) == "skip"  # one HD frame at a time


def _cfg_with_camera_pace(pace: dict) -> dict:
    raw = copy.deepcopy(RAWE)  # living has a camera (capture on); others may
    raw["zones"]["living"]["camera"].update(pace)
    return raw


def test_camera_own_capture_pace():
    raw = _cfg_with_camera_pace({"every": 30, "hd_every": 60})
    zone = "living"
    cfg = E.parse_config(raw)
    assert cfg.capture_pace(zone) == (30, 60)
    others = [r for r in cfg.cameras if r != zone]
    for r in others:
        assert cfg.capture_pace(r) == (cfg.capture.every, cfg.capture.hd_every)
    with pytest.raises(E.ConfigError, match=f"zones.{zone}.camera.hd_every"):
        E.parse_config(_cfg_with_camera_pace({"every": 30}))  # the global hd_every (20) is below it
    with pytest.raises(E.ConfigError, match="every"):
        E.parse_config(_cfg_with_camera_pace({"every": 45, "hd_every": 60}))  # above 30 s


def test_alarm_images_are_described_in_order():
    p = E.alarm_images(95, True, True, 4, 10.2, True)
    assert "Image 1 (high resolution)" in p and "95 seconds earlier, before the alarm" in p
    assert "Image 2 is a grid of 4" in p and "last 10 seconds" in p and "Image 3 (high resolution) is the latest" in p
    assert "images 2 and 3 together" in p and "Compare them with image 1" in p
    alone = E.alarm_images(None, False, False, 0, 0, False)
    assert alone.startswith("Image 1 (low resolution) is the latest") and "no earlier image" in alone and "grid" not in alone


def test_the_household_note_reaches_the_camera_check():
    assert "Two cats live here." in E.room_check_prompt("living", 30, household="Two cats live here.")
