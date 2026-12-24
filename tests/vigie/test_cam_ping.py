"""core/cam_ping.py: the cameras' addresses, up or down from their pings; and what uses them."""

import copy

import pytest
import vigie_core as E
from test_engine import RAW3


def test_down_after_three_lost_up_at_once():
    w = E.PingWatch(["living"])
    assert w.result("living", True, 1) is True  # known for the first time
    assert w.result("living", True, 2) is None
    assert [w.result("living", ok, t) for t, ok in enumerate((False, False, True, False, False), 3)] == [None] * 5
    assert w.result("living", False, 8) is False
    assert w.result("living", False, 9) is None
    assert (w.up["living"], w.since["living"]) == (False, 8)
    assert w.result("living", True, 10) is True


def test_down_from_the_start():
    w = E.PingWatch(["living"])
    assert [w.result("living", False, t) for t in range(4)] == [None, None, False, None]


def test_entry_host():
    assert E.entry_host({"ip_address": "192.168.1.4"}, {}) == "192.168.1.4"
    assert E.entry_host({"host": "cam.local"}, {}) == "cam.local"
    assert E.entry_host({"host": "http://10.0.0.2:81/x"}) == "10.0.0.2"
    assert E.entry_host({}, {"stream_source": "rtsp://user:pw@10.0.0.3:554/s1"}) == "10.0.0.3"
    assert E.entry_host({"url": "http://frigate:5000"}, {}) is None  # a recorder's
    assert E.entry_host({"host": ""}, {"host": 3}) is None
    assert E.entry_host({"host": "bad host"}, {}) is None


def test_signal_dbm():
    assert E.signal_dbm("-61.4") == -61
    for bad in (None, "", "unavailable", "72", "0", "nan", "inf", "-500"):
        assert E.signal_dbm(bad) is None


def _raw(**cam):
    raw = copy.deepcopy(RAW3)
    c = raw["zones"]["living"]["camera"]
    c.pop("ping", None)
    c.update(cam)
    return raw


def test_config():
    cam = E.parse_config(_raw(host="192.168.1.40", signal="sensor.living_rssi")).cameras["living"]
    assert (cam.host, cam.signal, cam.ping) == ("192.168.1.40", "sensor.living_rssi", None)
    with pytest.raises(E.ConfigError, match="host"):
        E.parse_config(_raw(host="http://192.168.1.40"))


def test_never_pinged():
    from vigie_core import document as D
    from vigie_core.schema import node_at

    cam = E.parse_config(_raw(host="192.168.1.40", ping=False)).cameras["living"]
    assert cam.ping is False and "living" not in E.Engine(E.parse_config(_raw(host="192.168.1.40", ping=False))).watched
    for bad in (True, "false", "sensor.x"):
        with pytest.raises(E.ConfigError, match="ping"):
            E.parse_config(_raw(ping=bad))
    node = node_at("zones.living.camera.ping")  # the form: a choice beside the entities
    assert D.form_value(node, False) == "false" and D.from_form(node, "false") is False
    assert D.from_form(node, "binary_sensor.x") == "binary_sensor.x" and D.from_form(node, "") is None
    doc = D.with_changes({"zones": {"living": {"camera": {"image": "camera.x"}}}}, {"zones.living.camera.ping": False})
    assert doc["zones"]["living"]["camera"]["ping"] is False and D.load(D.render(doc)) == doc


def test_watched_without_a_ping_entity():
    """The engine watches the cameras Vigie pings, as those with a `ping` entity."""
    assert "living" in E.Engine(E.parse_config(_raw(host="192.168.1.40"))).watched
    eng = E.Engine(E.parse_config(_raw()))
    assert "living" not in eng.watched
    eng.watched.add("living")  # ping.py: its integration's address
    eng._camera_baseline()
    assert "living" in eng.monitored
