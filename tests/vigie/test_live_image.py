"""A still image is a picture and a live one; what is said when a camera's images stop (core/live_image.py)."""

from vigie_core import live_image as L

A, B, C = b"\xff\xd8\xffa", b"\xff\xd8\xffb", b"\xff\xd8\xffc"


def test_a_picture_or_not():
    for ok in (A, b"\x89PNG\r\n", b"GIF89a", b"RIFF\0\0\0\0WEBPVP8 "):
        assert L.is_picture(ok)
    for no in (b"", None, b'{"success":false}', b"<html>", b"RIFF\0\0\0\0WAVE"):
        assert not L.is_picture(no)


def known(t=0.0):
    live = L.LiveCheck()
    assert live.look(A, t) == "doubt"  # the first one may be an old one
    live.proved(B, t)
    return live


def test_a_live_camera():
    live = known()
    assert live.look(B, 0.5) == "ok"  # twice within a second: normal
    assert [live.look(x, t) for x, t in ((A, 3), (B, 6), (C, 9))] == ["ok"] * 3


def test_what_proves_an_image():
    live = known()
    live.look(C, 3)
    assert live.changed  # another one 3 s before
    live.look(C, 3.5)
    assert not live.changed
    live.look(A, 60)
    assert not live.changed  # the one before is too old: this one may have been there for long


def test_a_frozen_one_and_its_copies():
    live = known()
    live.look(C, 10)
    assert live.look(C, 13) == "ok" and live.look(C, 16) == "frozen" and live.frozen
    assert live.stale_span() == (11, 13.5)  # the one saved at 10 was live; after 13, none was taken for live
    # the recorder goes from its last frame to a preview: one change, not live
    assert live.look(A, 20) == "doubt" and live.look(A, 21) == "frozen"
    assert live.look(B, 30) == "doubt" and live.differs(C)
    live.proved(C, 31)
    assert not live.frozen and live.look(A, 34) == "ok"


def test_after_privacy_the_next_one_is_doubted():
    live = known()
    live.reset()
    assert live.look(B, 5) == "doubt"


I, K, X = L.SOURCE_IMAGE, L.SOURCE_BACKUP, L.SOURCE_BLIND
CAMS = ["a", "b", "c"]


def run(w, sources, t, armed=True):
    return w.update(sources, CAMS, armed, t)


def test_frigate_down_is_told_once():
    w = L.SourceWatch()
    bad = {"a": K, "b": K, "c": K, "d": I}
    assert run(w, bad, 0) == [] and run(w, bad, 60) == [] and not w.recorder  # a restart takes less than that
    assert run(w, bad, 90) == [("frigate_down", CAMS)] and w.backup == set(CAMS)
    assert run(w, bad, 200) == [] and run(w, {**bad, "a": I, "b": I}, 210) == []  # not all of them back
    assert run(w, dict.fromkeys(CAMS, I), 220) == [("frigate_back", CAMS)] and not w.recorder


def test_frigate_is_not_back_because_its_cameras_went_private_or_offline():
    w = L.SourceWatch()
    bad = {"a": K, "b": K, "c": I}
    run(w, bad, 0)
    assert run(w, bad, 90) == [("frigate_down", ["a", "b"])]
    assert run(w, {}, 95) == [] and run(w, {"c": I}, 100) == []  # nothing is known of a and b
    assert run(w, bad, 110) == [] and run(w, bad, 210) == [] and w.recorder  # still down: told once
    assert run(w, {"a": I, "c": I}, 220) == [("frigate_back", ["a"])] and run(w, {"a": I, "b": I}, 225) == []


def test_a_slow_capture_is_not_blind():
    assert L.blind_after(10) == 60 and L.blind_after(120) == 300


def test_one_camera_on_its_backup_is_not_frigate():
    w = L.SourceWatch()
    run(w, {"a": K, "b": I}, 0)
    assert run(w, {"a": K, "b": I}, 500) == [] and w.backup == {"a"} and not w.recorder
    w = L.SourceWatch()  # nor two that aren't Frigate's
    run(w, {"x": K, "y": K}, 0)
    assert run(w, {"x": K, "y": K}, 500) == [] and w.backup == {"x", "y"}


def test_a_blind_camera():
    w = L.SourceWatch()
    assert run(w, {"a": X, "b": I}, 0) == [("camera_blind", ["a"])]
    assert run(w, {"a": X, "b": X}, 5) == [("camera_blind", ["a", "b"])] and run(w, {"a": I, "b": X}, 9) == []
    assert run(w, {"a": I, "b": I}, 20) == [("camera_sees", ["a", "b"])] and run(w, {"a": I, "b": I}, 25) == []


def test_nothing_is_told_disarmed_and_all_at_arming():
    w = L.SourceWatch()
    bad = {"a": X, "b": K, "c": K}
    assert run(w, bad, 0, armed=False) == [] and run(w, bad, 100, armed=False) == []
    assert w.recorder and w.blind == {"a"}  # the problem sensor says so
    assert [k for k, _ in run(w, bad, 105)] == ["frigate_down", "camera_blind"]
    assert run(w, bad, 110, armed=False) == [] and run(w, dict.fromkeys(CAMS, I), 115) == []


def test_a_camera_going_private_is_no_news():
    w = L.SourceWatch()
    run(w, {"a": X}, 0)
    assert run(w, {}, 5) == [] and not w.blind
