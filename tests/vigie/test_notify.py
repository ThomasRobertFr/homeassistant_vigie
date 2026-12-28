"""Phone notifications: levels -> the Companion app's fields for Android and iOS, and the `notify:` targets."""

import copy

import pytest
import vigie_core as E
from test_engine import RAW


def test_alarm_level_android_and_ios():
    d = E.platform_data({"level": "alarm", "tag": "t", "image": "/media/x.jpg", "url": "/vigie_alarm"})
    assert {k: d[k] for k in ("priority", "ttl", "channel")} == {"priority": "high", "ttl": 0, "channel": "alarm_stream"}
    assert d["push"] == {"interruption-level": "time-sensitive"} and "level" not in d
    assert d["tag"] == "t" and d["image"] == "/media/x.jpg" and d["url"] == d["clickAction"] == "/vigie_alarm"
    crit = E.platform_data({"level": "alarm"}, critical=True)["push"]
    assert crit["interruption-level"] == "critical" and crit["sound"]["critical"] == 1


def test_other_levels():
    assert E.platform_data({"level": "important"}) == {"priority": "high", "ttl": 0,
                                                      "push": {"interruption-level": "time-sensitive"}}
    assert E.platform_data({"level": "important"}, critical=True)["push"] == {"interruption-level": "time-sensitive"}
    assert E.platform_data({"level": "low", "tag": "m"}) == {"tag": "m", "priority": "low",
                                                            "push": {"interruption-level": "passive"}}
    assert E.platform_data({"tag": "x"}) == {"tag": "x"}  # info: nothing added
    with pytest.raises(ValueError):
        E.platform_data({"level": "loud"})


def test_every_engine_notification_has_a_known_level():
    """No Android-only field left in what the engine sends: a level, or nothing (info)."""
    import inspect
    from vigie_core import engine, samples
    for mod in (engine, samples):
        src = inspect.getsource(mod)
        for field in ('"channel"', '"priority"', '"ttl"', '"clickAction"'):
            assert field not in src, (mod.__name__, field)


def test_notify_targets_config():
    cfg = E.parse_config(RAW)
    assert cfg.notify.targets == ("notify.mobile_app_phone",) and not cfg.notify.critical
    raw = copy.deepcopy(RAW)
    raw["notify"] = ["notify.mobile_app_a", "script.my_notifier"]  # a bare list: the targets
    assert E.parse_config(raw).notify.targets == ("notify.mobile_app_a", "script.my_notifier")
    raw["notify"] = {"targets": "notify.mobile_app_a", "critical": True}
    n = E.parse_config(raw).notify
    assert n.targets == ("notify.mobile_app_a",) and n.critical
    for bad, match in (({}, "at least one"), (None, "at least one"), ({"targets": ["light.x"]}, "not a notify"),
                       ({"targets": ["notify.a", "notify.a"]}, "twice"), ({"targets": ["notify.a"], "loud": 1}, "unknown key")):
        raw["notify"] = bad
        with pytest.raises(E.ConfigError, match=match):
            E.parse_config(raw)
    raw.pop("notify")
    raw["notify_script"] = "script.notify_owner"
    with pytest.raises(E.ConfigError):
        E.parse_config(raw)


def test_notify_url_opens_an_app():
    out = E.platform_data({"url": "app://com.whatsapp.w4b", "tag": "t"})
    assert out["clickAction"] == "app://com.whatsapp.w4b"


def test_a_tap_opens_the_panel_on_what_it_is_about():
    link = E.panel_link
    assert link("triggered", 100.7, "session_1", "hazard_1") == "/vigie_alarm?session=session_1&t=100"
    assert link("hazard_over", 100, "session_1", "hazard_1") == "/vigie_alarm?session=hazard_1&t=100"
    assert link("camera_lost", 100, "session_1", name="living room") == "/vigie_alarm?camera=living+room&t=100"
    assert link("contacts_lost", 100, "session_1") == "/vigie-tools?tab=overview"
    assert link("frigate_down", 100, "session_1") == "/vigie-tools?tab=monitor"
    for nothing in (("triggered", 100), ("hazard", 100, "session_1"), ("armed", 100, "session_1"), ("", 100, "session_1")):
        assert link(*nothing) == ""


def test_every_linked_kind_exists():
    from vigie_core import notify
    from vigie_core.convert import RETURNS
    from vigie_core.messages import NOTIFY
    assert {*notify._SESSION_KINDS, *notify._HAZARD_KINDS, *notify._CAMERA_KINDS, *notify._TAB_KINDS} <= {*NOTIFY, *RETURNS}


def test_the_drive_folder_becomes_a_button_and_a_non_admin_never_opens_the_panel():
    link, folder = "/vigie_alarm?session=s&t=1", "https://drive/x"
    act = [{"action": "A", "title": "a"}]
    data = {"tag": "x", "url": folder, "actions": act}
    out = E.open_panel(data, link, True, "Drive")
    assert out["url"] == link and out["actions"] == [*act, {"action": "URI", "title": "Drive", "uri": folder}]
    assert data["actions"] == act  # the other targets' is untouched
    assert E.open_panel(data, link, False, "Drive") == data  # Drive, as before
    assert E.open_panel({"url": "/vigie_alarm"}, link, True, "Drive") == {"url": link}
    assert E.open_panel({"url": "/vigie_alarm"}, link, False, "Drive") == {}
    assert E.open_panel({"url": "app://x"}, "", True, "Drive") == {"url": "app://x"}  # not about the panel


def test_the_targets_without_the_panel():
    raw = copy.deepcopy(RAW)
    assert E.parse_config(raw).notify.without_panel == ()
    raw["notify"] = {"targets": ["notify.a", "notify.b"], "without_panel": ["notify.b"]}
    assert E.parse_config(raw).notify.without_panel == ("notify.b",)
    raw["notify"]["without_panel"] = []
    assert E.parse_config(raw).notify.without_panel == ()
    raw["notify"]["without_panel"] = ["light.x"]
    with pytest.raises(E.ConfigError, match="without_panel"):
        E.parse_config(raw)
