"""Test alarm (drill): the engine fed disarmed → arming → armed away → triggered, and the allow-list."""

import vigie_core as E  # noqa: E402 - loaded by conftest.py

from test_engine import WINDOW, Clock, RAW2
from test_whatsapp import WA, cfg_with


def drill(eng):
    eng.id_prefix = "drill_"
    cmds = []
    eng.arm_mode = E.ARMED_AWAY
    for state in (E.ARMING, E.ARMED_AWAY, E.TRIGGERED):
        cmds += eng.enter(state)
    return cmds


def drill_end(eng):
    return eng.enter(E.DISARMED)


def test_split_drill_is_an_allow_list():
    cmds = [E.SirensOn(E.FULL_AWAY), E.Say("living", "x"), E.CloseBlinds(), E.AllLightsOff(), E.TriggerAlarm("x"),
            E.Disarm(), E.ArmAway(), E.ArmNight(), E.Presence("living"), E.CameraLeds(True), E.LightOn("light.x"),
            E.Chime("living"), E.GardenSiren(120), E.ClearNotification("t"),
            E.StartCapture("drill_x"), E.CheckCameras(("living",), "drill_x"), E.Summarize("drill_x"),
            E.StartTimer("t", 1), E.CancelTimer("t"), E.Notify("a", "b"), E.Privacy("away"),
            E.GroupPost("start", kind="start")]
    run, posts, held = E.split_drill(cmds)
    # what sounds: up to test mode's noise (split_muted)
    assert [type(c).__name__ for c in run] == ["SirensOn", "Say", "Chime", "GardenSiren", "StartCapture", "CheckCameras", "Summarize", "StartTimer",
                                              "CancelTimer", "Notify", "Privacy"]
    assert posts == [E.GroupPost("start", kind="start")]
    assert {type(c).__name__ for c in held} == {"CloseBlinds", "AllLightsOff", "TriggerAlarm",
                                                "Disarm", "ArmAway", "ArmNight", "Presence", "CameraLeds", "LightOn",
                                                "ClearNotification"}


def test_drill_runs_a_real_away_incident_with_its_own_id():
    clk = Clock()
    eng = E.Engine(cfg_with(WA, RAW2), clock=clk)
    cmds = drill(eng)
    assert eng.state == E.TRIGGERED and eng.incident.startswith("drill_") and not eng.incident_home
    run, posts, held = E.split_drill(cmds)
    kinds = {type(c).__name__ for c in run}
    assert "CheckCameras" in kinds  # the camera checks run (this config has no capture or privacy camera)
    assert any(isinstance(c, E.CloseBlinds) for c in held) and any(isinstance(c, E.SirensOn) for c in run)
    assert E.StartTimer(E.T_GROUP_START, 30) in run  # the alert groups' start message, 30 s in
    clk.t += 30
    run, posts, _ = E.split_drill(eng.timer_fired(E.T_GROUP_START))
    assert posts and posts[0].kind == "start" and posts[0].incident.startswith("drill_")
    # the end: disarmed as after a real alarm, the shutters close again
    run, posts, held = E.split_drill(drill_end(eng))
    assert eng.state == E.DISARMED and eng.incident is None
    assert posts[0].kind == "disarmed" and E.SirensOff() in run
    eng.id_prefix = "incident_"
    assert eng._new_id(clk.t).startswith("incident_")


def test_drill_runs_no_delay_and_leaves_the_real_alarm_alone():
    """After a night armed for real, a window open: the test alarm is an away alarm with nothing bypassed, announces no
    state of the real alarm and starts none of its delays (the end of one would end it)."""
    clk = Clock()
    eng = E.Engine(cfg_with(WA, RAW2), clock=clk)
    eng.arm(E.ARMED_NIGHT, "Alice")
    eng.disarm("Bob")
    eng.contact_changed(WINDOW, "off", "on")
    eng.drain_events()
    cmds = drill(eng)
    delays = {E.T_EXIT, E.T_ENTRY, E.T_TRIGGER_END}
    assert not any(isinstance(c, E.AlarmChanged) or getattr(c, "name", None) in delays for c in cmds)
    assert eng.arm_mode == E.ARMED_AWAY and eng.bypassed == [] and eng.deadline is None
    assert eng.drain_events() == [
        ("arming", {"mode": E.ARMED_AWAY, "by": "Bob", "delay": None, "open": ["Kitchen window"]}),
        ("armed", {"mode": E.ARMED_AWAY, "by": "Bob", "bypassed": []}),
        ("triggered", {"reason": None, "zone": None})]
    cmds = drill_end(eng)
    assert E.SirensOff() in cmds and not any(isinstance(c, E.AlarmChanged) for c in cmds)
    assert eng.drain_events() == [("disarmed", {"by": "Bob", "from": E.TRIGGERED})]
    assert eng.alarm_state()["state"] == E.DISARMED and eng.changed_by == "Bob"


def test_drill_notifications_are_marked_when_filtered():
    real = E.Notify("Alarm", "Alarm disarmed.", {"tag": E.COUNTDOWN_TAG, "actions": [{"action": E.ACTION_DISARM}]})
    run, _, _ = E.split_drill([real])
    n = run[0]
    assert n.title == "🧪 Alarm" and n.data["tag"] == f"vigie_drill_{E.COUNTDOWN_TAG}" and "actions" not in n.data
    assert E.drill_notify(n) == n  # once
    assert real.data["tag"] == E.COUNTDOWN_TAG  # the command itself is untouched
