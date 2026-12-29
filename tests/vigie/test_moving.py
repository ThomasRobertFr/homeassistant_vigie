"""core/moving.py: Vigie's files and its journal's paths follow its folder."""

import copy
import os
from collections import deque

import pytest
from test_retention import OWN

from vigie_core import moving

FILES = [*OWN, "capture/2026-12-01/living/living_20261201_101010_000.jpg", "capture/2026-12-02/living/living_20261202_101010_000.jpg",
         "metrics/2026-12-01.jsonl"]
CLIP = "clips/door/2026-12-01/door_20261201_101010_clip_2.mp4"
OTHERS = ["frontdoor/2026/12/01/a.mp4", "holiday.jpg", "clips/mine.mp4", "metrics/notes.txt"]


@pytest.fixture
def roots(tmp_path):
    old, new = tmp_path / "cameras", tmp_path / "vigie_alarm"
    for f in [*FILES, *OTHERS]:
        (old / f).parent.mkdir(parents=True, exist_ok=True)
        (old / f).write_text(f)
    return old, new


PLACED = [f"events/2026-12-10/{f}" if "/" not in f else f for f in FILES]  # the loose ones, in their day's folder


def files(root):
    return {os.path.relpath(p, root) for p in root.rglob("*") if p.is_file()}


def journal(root):
    return {"history": {"living": deque([{"frames": [f"{root}/{OWN[0]}", f"{root}/{FILES[-3]}"], "video": f"{root}/frontdoor/2026/12/01/a.mp4",
                                         "sources": {f"{root}/frontdoor/2026/12/01/b.mp4": f"{root}/{CLIP}"}}])},
            "events": [{"image": f"/media{root}/{OWN[0]}"}], "gone": f"{root}/living_20200101_101010_1.jpg", "n": 3, "none": None, "text": "cameras"}


def test_vigie_s_files_and_paths_go_the_others_stay(roots):
    old, new = roots
    data = journal(old)
    n, left = moving.follow_root(data, str(old), str(new))
    assert not left and n == len(FILES) and files(new) == set(PLACED) and files(old) == set(OTHERS)
    assert all((new / p).read_text() == f for f, p in zip(FILES, PLACED))
    ev = data["history"]["living"][0]
    assert ev["frames"] == [f"{new}/{PLACED[0]}", f"{new}/{FILES[-3]}"] and ev["video"] == f"{old}/frontdoor/2026/12/01/a.mp4"
    assert ev["sources"] == {f"{old}/frontdoor/2026/12/01/b.mp4": f"{new}/{CLIP}"}  # the camera's file, where it was
    assert data["events"][0]["image"] == f"/media{new}/{PLACED[0]}" and data["gone"] == f"{old}/living_20200101_101010_1.jpg"
    assert not (old / "footage").exists() and (old / "clips").exists()  # emptied folders go
    # and back: the days begun in both are joined
    (old / "capture/2026-12-01/living").mkdir(parents=True)
    (old / "capture/2026-12-01/living/living_20261201_111111_000.jpg").write_text("b")
    moving.follow_root(data, str(new), str(old))
    assert files(new) == set() and files(old) == {*PLACED, *OTHERS, "capture/2026-12-01/living/living_20261201_111111_000.jpg"}
    want = journal(old)
    want["history"]["living"][0]["frames"][0] = f"{old}/{PLACED[0]}"
    want["events"][0]["image"] = f"/media{old}/{PLACED[0]}"
    want["history"]["living"][0]["sources"] = {f"{old}/frontdoor/2026/12/01/b.mp4": f"{old}/{CLIP}"}
    assert data == want


def test_a_stop_half_way_or_an_error_goes_on_at_the_next_start(roots, monkeypatch):
    old, new = roots
    data, real, done = journal(old), os.rename, []

    def full(src, dst):
        if len(done) >= 5:
            raise OSError(28, "No space left on device")
        done.append(src)
        real(src, dst)

    monkeypatch.setattr(moving.os, "rename", full)
    n, left = moving.follow_root(data, str(old), str(new))
    assert n == 5 and "No space left" in left and len(files(new)) + len(files(old)) >= len(FILES)
    monkeypatch.setattr(moving.os, "rename", real)
    assert moving.follow_root(data, str(old), str(new)) == (n_left(FILES, 5), "") and files(new) == set(PLACED)
    assert data["history"]["living"][0]["frames"][0].startswith(str(new))


def n_left(names, done):
    return len(names) - done


def test_the_loose_pictures_go_to_their_day_in_the_same_folder(roots):
    old, _ = roots
    data = journal(old)
    assert moving.follow_root(data, str(old), str(old)) == (2, "") and files(old) == {*PLACED, *OTHERS}
    assert data["history"]["living"][0]["frames"] == [f"{old}/{PLACED[0]}", f"{old}/{FILES[-3]}"]
    again = copy.deepcopy(data)
    assert moving.follow_root(data, str(old), str(old)) == (0, "") and data == again


def test_another_disk_is_left_alone(roots, monkeypatch):
    old, new = roots
    data = journal(old)
    monkeypatch.setattr(moving, "same_disk", lambda *_a: False)
    assert moving.follow_root(data, str(old), str(new)) == (0, "disk") and data == journal(old) and files(old) == {*FILES, *OTHERS}


def test_the_same_disk_mounted_twice(roots, monkeypatch):
    def refused(*_a):
        raise OSError(18, "Invalid cross-device link")

    old, new = roots
    monkeypatch.setattr(moving.os, "rename", refused)
    assert moving.follow_root(journal(old), str(old), str(new)) == (0, "disk") and files(old) == {*FILES, *OTHERS}


def test_no_old_folder(tmp_path):
    assert moving.follow_root({}, str(tmp_path / "a"), str(tmp_path / "b")) == (0, "") and not (tmp_path / "b").exists()
