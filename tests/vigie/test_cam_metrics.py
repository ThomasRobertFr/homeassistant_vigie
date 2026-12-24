"""core/cam_metrics.py: camera health per minute, its day files and their bins."""

import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import vigie_core as E  # noqa: F401  (conftest loads custom_components/vigie_alarm/core as this package)

TZ = ZoneInfo("Europe/Paris")


def at(d, h=0, mi=0, s=0):
    return datetime(2026, 12, d, h, mi, s, tzinfo=TZ).timestamp()


def test_error_classes():
    assert E.error_class("timeout") == "timeout"
    assert E.error_class("ValueError: empty image") == "empty"
    assert E.error_class("RuntimeError: previous HD frame still running") == "hd_busy"
    assert E.error_class("HomeAssistantError: Unable to get image") == "HomeAssistantError"
    assert E.error_class("") == "other"


def test_one_minute():
    t0 = at(16, 10, 0, 5)
    m = E.CamMetrics(t0)
    m.request("living", "direct", 0.2, None, t0)
    m.request("living", "direct", 0.22, None, t0 + 10)
    m.request("living", "direct", 3.0, "timeout", t0 + 20)
    m.request("living", "hd", 2.4, None, t0 + 30)
    m.slot("living", "skipped", t0 + 40)
    m.slot("office", "private", t0 + 40)
    m.slot("office", "missed", t0 + 40, n=0)  # nothing
    assert m.take(t0 + 50) == []
    lines = m.take(t0 + 60)
    assert lines == [{"t": int(at(16, 10)), "v": 2, "c": {
        "living": {"d": [2, 1], "dt": [0, 0, 0, 1, 1], "e": {"timeout": 1}, "h": [1, 0],
                   "ht": [0] * E.DUR_EDGES.index(2.5) + [1], "s": 1},
        "office": {"p": 1}}}]
    assert m.take(t0 + 61) == []  # taken once


def test_quiet_minutes_and_pings():
    t0 = at(16, 10)
    m = E.CamMetrics(t0)
    m.ping("garden", False, t0 + 5)
    # HA busy: nothing for 3 minutes; each still gets its line, the garden down in each
    lines = m.take(t0 + 3 * 60 + 1)
    assert [ln["t"] for ln in lines] == [t0, t0 + 60, t0 + 120]
    assert all(ln["c"] == {"garden": {"x": 1}} for ln in lines)
    m.ping("garden", True, t0 + 200)
    lines = m.take(t0 + 300)
    assert lines == [{"t": t0 + 180, "v": 2, "c": {"garden": {"x": 1}}}, {"t": t0 + 240, "v": 2, "c": {}}]  # down at its start, then up
    assert m.current() == [{"t": t0 + 300, "v": 2, "c": {}}]


def test_files_and_bins(tmp_path):
    root = str(tmp_path / "metrics")
    m = E.CamMetrics(at(15, 23, 58))
    for k in range(4):  # 23:58 .. 00:01, across midnight: two day files
        now = at(15, 23, 58) + k * 60
        m.request("living", "direct", 0.2, None if k != 1 else "timeout", now)
    E.append_lines(root, m.take(at(16, 0, 2)), TZ)
    assert sorted(os.listdir(root)) == ["2026-12-15.jsonl", "2026-12-16.jsonl"]
    with open(os.path.join(root, "2026-12-16.jsonl"), "a") as f:
        f.write('{"t": 12, "c"')  # a write cut short: skipped
    res = E.read_health(root, TZ, at(15, 23, 58), at(16, 0, 4), 120, at(16, 0, 2, 30), m.current())
    assert res["run"] == [2, 2, 1]  # the minute in progress (00:02) counts
    living = res["rooms"]["living"]
    assert living[0] == {"d": [1, 1], "dt": [0, 0, 0, 1], "e": {"timeout": 1}, "n": 2}
    assert living[1] == {"d": [2, 0], "dt": [0, 0, 0, 2], "n": 2}
    assert living[2] is None  # Vigie ran, the camera had nothing
    assert res["total"]["living"]["d"] == [3, 1]
    assert res["edges"] == list(E.DUR_EDGES)


def test_live_minutes_win_over_the_file(tmp_path):
    root = str(tmp_path)
    t = int(at(16, 9))
    E.append_lines(root, [{"t": t, "c": {"living": {"d": [1, 0]}}}], TZ)
    res = E.read_health(root, TZ, t, t + 60, 60, t + 61, [{"t": t, "c": {"living": {"d": [5, 0]}}}])
    assert res["rooms"]["living"][0]["d"] == [5, 0]  # not counted twice


def test_hourly_cache(tmp_path):
    root = str(tmp_path)
    lines = [{"t": int(at(14, 10)) + 60 * k, "c": {"living": {"d": [1, 0]}}} for k in range(90)]  # 10:00 .. 11:29
    E.append_lines(root, lines, TZ)
    cache = E.HealthCache()
    res = E.read_health(root, TZ, at(14), at(15), 3 * 3600, at(16, 12), [], cache)
    assert res["run"][3] == 90 and res["rooms"]["living"][3] == {"d": [90, 0], "n": 90}  # 09:00-12:00
    path = os.path.join(root, "2026-12-14.jsonl")
    assert path in cache.days
    with open(path, "a") as f:
        f.write(json.dumps({"t": int(at(14, 20)), "c": {"living": {"d": [0, 1]}}}) + "\n")  # a change: read again
    res = E.read_health(root, TZ, at(14), at(15), 3 * 3600, at(16, 12), [], cache)
    assert res["rooms"]["living"][6] == {"d": [0, 1], "n": 1}
    os.remove(path)
    cache.forget_missing()
    assert cache.days == {}


def test_bad_requests(tmp_path):
    with pytest.raises(ValueError):
        E.read_health(str(tmp_path), TZ, 0, 3600, 90, 0, [])
    with pytest.raises(ValueError):
        E.read_health(str(tmp_path), TZ, 0, 60 * (E.MAX_BINS + 1), 60, 0, [])


def test_merge_bucket():
    a = {"d": [1, 0], "dt": [1], "e": {"timeout": 1}, "x": 1}
    E.merge_bucket(a, {"d": [0, 2], "dt": [0, 0, 3], "e": {"timeout": 1, "empty": 1}, "p": 2})
    assert a == {"d": [1, 2], "dt": [1, 0, 3], "e": {"timeout": 2, "empty": 1}, "x": 1, "p": 2}


def test_cache_from_threads(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    root = str(tmp_path)
    for d in range(1, 15):
        E.append_lines(root, [{"t": int(at(d, 12)), "c": {"living": {"d": [1, 0]}}}], TZ)
    cache = E.HealthCache()

    def read(_):
        return E.read_health(root, TZ, at(1), at(15), 3600, at(16, 12), [], cache)["total"]["living"]["d"]

    with ThreadPoolExecutor(8) as pool:
        assert set(map(tuple, pool.map(read, range(32)))) == {(14, 0)}


def test_late_lines(tmp_path):
    """Frigate's footage, known after the minute was written: added to its minute, not a minute more of Vigie."""
    root, t = str(tmp_path), int(at(14, 23, 58))
    E.append_lines(root, [{"t": t + 60 * k, "c": {"living": {"d": [6, 0]}}} for k in range(2)], TZ)
    cache = E.HealthCache()
    ask = (root, TZ, at(14), at(15), 3600, at(15, 0, 12), [])
    assert "f" not in E.read_health(*ask, cache)["total"]["living"]
    late = E.late_lines("f", {"living": {t: [60, 0], t + 60: [48, 12]}, "garden": {t: [0, 60]}})
    assert late == [{"t": t, "late": {"living": {"f": [60, 0]}, "garden": {"f": [0, 60]}}},
                    {"t": t + 60, "late": {"living": {"f": [48, 12]}}}]
    E.append_lines(root, late, TZ)  # after midnight, to the day before: its cached hours are read again
    for res in (E.read_health(*ask, cache), E.read_health(*ask)):
        assert res["run"][23] == 2
        assert res["rooms"]["living"][23] == {"d": [12, 0], "n": 2, "f": [108, 12]}
        assert res["total"]["garden"] == {"f": [0, 60]}  # not captured: footage only


def test_late_lines_of_a_live_minute(tmp_path):
    root, t = str(tmp_path), int(at(16, 9))
    E.append_lines(root, E.late_lines("f", {"living": {t: [50, 10]}}), TZ)
    res = E.read_health(root, TZ, t, t + 60, 60, t + 61, [{"t": t, "c": {"living": {"d": [5, 0]}}}])
    assert res["run"] == [1] and res["rooms"]["living"][0] == {"d": [5, 0], "n": 1, "f": [50, 10]}


def test_pings_and_signal():
    t0 = at(16, 10)
    m = E.CamMetrics(t0)
    for k, ms in enumerate((8.2, 9.9, None, 120.0)):
        m.ping_result("living", ms, t0 + 5 * k)
    m.signal("living", -61, t0 + 2)
    m.signal("living", -61, t0 + 3)
    [line] = m.take(t0 + 60)
    b = line["c"]["living"]
    assert b["g"] == [3, 1] and b["r"] == {"-61": 2}
    assert {E.PING_EDGES[i]: n for i, n in enumerate(b["gt"]) if n} == {10: 2, 125: 1}


def test_lines_of_the_first_edges(tmp_path):
    """Lines without `v`: each count keeps its upper bound; over 10 s, the last edge."""
    root, t = str(tmp_path), int(at(14, 9))
    E.append_lines(root, [{"t": t, "c": {"living": {"h": [6, 0], "ht": [0] * 9 + [1, 2, 0, 3]}}}], TZ)
    m = E.CamMetrics(t + 60)
    m.request("living", "hd", 4.7, None, t + 60)
    E.append_lines(root, m.take(t + 120), TZ)
    for cache, step in ((None, 3600), (E.HealthCache(), 3600)):
        res = E.read_health(root, TZ, at(14, 9), at(14, 10), step, at(16, 12), [], cache)
        hist = res["total"]["living"]["ht"]
        assert {res["edges"][i]: n for i, n in enumerate(hist) if n} == {4: 1, 5: 1, 6: 2, 30: 3}
        assert res["total"]["living"]["o"] == 1  # the first minute only: its durations have the first edges
        res = E.read_health(root, TZ, at(14, 9), at(14, 10), 60, at(16, 12), [])
        assert ["o" in b for b in res["rooms"]["living"] if b] == [True, False]
    assert set(E.DUR_EDGES_1) <= set(E.DUR_EDGES) and list(E.DUR_EDGES) == sorted(set(E.DUR_EDGES))


def test_late_lines_not_written_yet(tmp_path):
    """A late line in memory adds to its minute's, already in the file."""
    root, t = str(tmp_path), int(at(16, 9))
    E.append_lines(root, [{"t": t, "v": 2, "c": {"living": {"d": [5, 0]}}}], TZ)
    res = E.read_health(root, TZ, t, t + 60, 60, t + 90, E.late_lines("f", {"living": {t: [40, 0]}}))
    assert res["run"] == [1] and res["rooms"]["living"][0] == {"d": [5, 0], "n": 1, "f": [40, 0]}
