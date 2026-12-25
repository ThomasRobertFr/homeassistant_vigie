"""vigie_alarm.trigger in the engine: the alarm set off for a reason of its own, in any state, disarmed included.
In a real Home Assistant: test_ha_drill.py (the end of the file)."""

import copy

import pytest

import vigie_core as E
from vigie_core import whatsapp as W
from vigie_core.const import ACTION_FALSE_ALARM
from vigie_core.sessions import SessionManager
from vigie_core.summary import alarm_for
from vigie_core.visit import visit_can_start

from test_arming import REQUESTS, run
from test_engine import MAIN, RAWS, WINDOW, Clock, own, pending

RAW = copy.deepcopy(RAWS)
RAW["whatsapp"] = {"url": "http://waha:3000/", "api_key": "K", "webhook_id": "hook", "hmac_key": "secret",
                   "home": "Home", "alert_chats": ["1@g.us"]}
WHY = "Panic button, bedroom"
QUIET = (E.Say, E.CloseBlinds, E.AllLightsOff, E.LightOff, E.LightOn, E.Chime)  # what a house with people keeps


@pytest.fixture
def clk():
    return Clock()


@pytest.fixture
def eng(clk):
    e = E.Engine(E.parse_config(RAW), clock=clk)
    e.restore_alarm(None)
    e.person_changed("home")
    return e


def panic(eng):
    out = run(eng, eng.trigger(WHY, anytime=True))
    assert eng.state == E.TRIGGERED
    return out


def has(cmds, *types):
    return [c for c in cmds if isinstance(c, types)]


def timer_names(cmds):
    return {c.name for c in has(cmds, E.StartTimer)}


def over(eng, clk):
    clk.t += eng.cfg.alarm.trigger_time
    return run(eng, eng.timer_fired(E.T_TRIGGER_END))


def test_disarmed_sirens_and_capture_only(eng):
    out = panic(eng)
    assert has(out, E.SirensOn) == [E.SirensOn("away")] and has(out, E.StartCapture) and has(out, E.CheckCameras)
    assert not has(out, *QUIET)
    told = [c for c in has(out, E.Notify) if c.kind == "triggered"]
    assert len(told) == 1 and told[0].message == WHY and told[0].data["actions"]
    assert {E.T_TRIGGER_END, E.T_GROUP_START, E.T_SUMMARY, E.T_TICK} <= timer_names(out)
    assert E.T_MESSAGE not in timer_names(out)
    assert E.Privacy("triggered") in out  # the cameras open
    attrs = eng.alarm_attributes()
    assert attrs["arm_mode"] is None and attrs["trigger_reason"] == WHY
    assert ("triggered", {"reason": WHY, "zone": None}) in eng.drain_events()


@pytest.mark.parametrize("last", [E.ARMED_AWAY, E.ARMED_HOME, E.ARMED_NIGHT, E.ARMED_VACATION])
def test_over_is_disarmed_again_whatever_the_last_mode(eng, clk, last):
    """The mode of the last arming must neither arm the house nor choose the reaction."""
    run(eng, eng.arm(last))
    run(eng, eng.disarm())
    out = panic(eng)
    assert has(out, E.SirensOn) == [E.SirensOn("away")] and not has(out, *QUIET)
    eng.drain_events()
    out = over(eng, clk)
    assert eng.state == E.DISARMED and eng.incident is None and not eng.home_alarm
    assert has(out, E.SirensOff) and has(out, E.StopCapture) and E.Privacy("disarmed") in out
    assert not has(out, E.GroupPost) and not [c for c in has(out, E.Notify) if c.kind == "disarmed"]  # nobody disarmed
    assert eng.last_incident["minutes"] == 30
    assert [t for t, _ in eng.drain_events()] == ["alarm_over"]
    assert eng.changed_by is None and [c.reason for c in has(out, E.AlarmChanged)] == ["over"]
    run(eng, eng.arm(E.ARMED_NIGHT))
    run(eng, eng.disarm(by="Alice"))  # a later disarm is a plain one
    assert [t for t, _ in eng.drain_events()][-1] == "disarmed"


def test_other_triggers_still_do_nothing_while_disarmed(eng):
    assert eng.trigger("x") == [] and eng.state == E.DISARMED
    assert eng.request(E.TriggerAlarm("x")) == [] and eng.state == E.DISARMED


def test_the_groups_hear_the_reason_and_the_end(eng):
    panic(eng)
    posts = has(eng.timer_fired(E.T_GROUP_START), E.GroupPost)
    assert len(posts) == 1 and WHY in posts[0].text and "nobody is supposed" not in posts[0].text
    out = run(eng, eng.disarm(by="Alice"))
    assert [p.kind for p in has(out, E.GroupPost)] == ["disarmed"]
    assert [c.kind for c in has(out, E.Notify)] == ["disarmed"]


def test_disarmed_in_time_the_groups_hear_nothing(eng):
    panic(eng)
    out = run(eng, eng.notification_action(ACTION_FALSE_ALARM))
    assert eng.state == E.DISARMED and not has(out, E.GroupPost)
    assert eng.timer_fired(E.T_GROUP_START) == []


def test_exit_delay_given_up(eng, clk):
    run(eng, eng.arm(E.ARMED_AWAY))
    assert eng.state == E.ARMING
    out = panic(eng)
    assert E.CancelTimer(E.T_EXIT) in out and not has(out, *QUIET)
    assert eng.timer_fired(E.T_EXIT) == [] and eng.state == E.TRIGGERED
    over(eng, clk)
    assert eng.state == E.DISARMED


@pytest.mark.parametrize("mode", [E.ARMED_NIGHT, E.ARMED_HOME])
def test_night_and_home_react_as_disarmed_then_armed_again(eng, clk, mode):
    run(eng, eng.arm(mode))
    out = panic(eng)
    assert has(out, E.SirensOn) == [E.SirensOn("away")] and not has(out, *QUIET)
    assert E.T_GROUP_START in timer_names(out) and E.T_NIGHT_STOP not in timer_names(out)
    over(eng, clk)
    assert eng.state == mode and not eng.home_alarm


def test_away_is_an_alarm_like_any_other(eng, clk):
    run(eng, eng.arm(E.ARMED_AWAY))
    run(eng, eng.timer_fired(E.T_EXIT))
    out = panic(eng)
    assert has(out, E.CloseBlinds) and has(out, E.AllLightsOff) and has(out, E.Say) and not eng.home_alarm
    over(eng, clk)
    assert eng.state == E.ARMED_AWAY


def test_during_a_countdown_and_already_going_off(eng):
    run(eng, eng.arm(E.ARMED_AWAY))
    run(eng, eng.timer_fired(E.T_EXIT))
    pending(eng, MAIN)
    folder = eng.capture
    panic(eng)
    assert eng.incident == folder
    assert eng.trigger("again", anytime=True) == [] and eng.trigger_reason == WHY


def test_people_home_may_move_and_use_the_lights(eng):
    panic(eng)
    assert eng.light_switched_on("light.living") == []
    assert not has(own(eng.contact_changed(WINDOW, "off", "on")), *QUIET)
    assert not has(eng.human_seen(["living"], "someone"), *QUIET)
    assert eng.state == E.TRIGGERED


def test_a_camera_cut_is_tampering(eng):
    raw = copy.deepcopy(RAW)
    raw["zones"]["living"]["camera"]["ping"] = "binary_sensor.ping_living"
    e = E.Engine(E.parse_config(raw), clock=eng.clock)
    e.restore_alarm(None)
    panic(e)
    assert has(e.camera_ping("living", False), E.StartTimer)
    out = e.timer_fired(E.LOST_PREFIX + "living")
    assert [c.kind for c in has(out, E.Notify)] == ["camera_lost"] and not has(out, *QUIET)


@pytest.mark.parametrize("mode", [None, E.ARMED_NIGHT, E.ARMED_HOME])
def test_everyone_fleeing_does_not_stop_it(eng, clk, mode):
    if mode:
        run(eng, eng.arm(mode))
    panic(eng)
    run(eng, eng.person_changed("not_home"))
    clk.t += 60
    out = run(eng, eng.timer_fired(E.T_LEAVE))
    assert eng.state == E.TRIGGERED and timer_names(out) == {E.T_LEAVE} and not has(out, *REQUESTS)
    over(eng, clk)
    run(eng, eng.timer_fired(E.T_LEAVE))  # over: the empty house is armed
    assert eng.arm_mode == E.ARMED_AWAY and eng.state in (E.ARMING, E.ARMED_AWAY)


def test_no_visit_stops_it():
    assert visit_can_start(E.TRIGGERED) and not visit_can_start(E.TRIGGERED, home_alarm=True)


def test_restart_in_home_mode(eng, clk):
    run(eng, eng.arm(E.ARMED_HOME))
    panic(eng)
    e = E.Engine(E.parse_config(RAW), clock=clk)
    e.saved_incident = eng.incident_state()
    run(e, e.restore_alarm(eng.alarm_state()))
    assert e.state == E.TRIGGERED and e.home_alarm
    over(e, clk)
    assert e.state == E.ARMED_HOME


@pytest.mark.parametrize("left, state", [(600, E.TRIGGERED), (0, E.DISARMED)])
def test_restart(eng, clk, left, state):
    panic(eng)
    saved, incident = eng.alarm_state(), eng.incident_state()
    clk.t += eng.cfg.alarm.trigger_time - left
    e = E.Engine(E.parse_config(RAW), clock=clk)
    e.saved_incident = incident
    out = run(e, e.restore_alarm(saved))
    assert e.state == state and e.home_alarm is (state == E.TRIGGERED) and not has(out, *QUIET)
    if state == E.TRIGGERED:
        assert e.incident == incident["id"]
        run(e, e.timer_fired(E.T_TRIGGER_END))
        assert e.state == E.DISARMED


def test_a_saved_alarm_without_a_mode_is_not_trusted_otherwise(clk):
    e = E.Engine(E.parse_config(RAW), clock=clk)
    e.restore_alarm({"state": E.TRIGGERED, "arm_mode": None, "deadline": clk.t + 600})
    assert e.state == E.DISARMED


@pytest.mark.parametrize("lang", ["fr", "en"])
def test_group_text(lang):
    raw = {**copy.deepcopy(RAW), "language": lang}
    for every in (0, 120):
        cfg = E.parse_config({**raw, "summary": {"every": every}})
        assert WHY in W.group_start_text(cfg, True, WHY) and WHY not in W.group_start_text(cfg)


def test_summary_is_told_someone_is_home():
    assert WHY in alarm_for(40, WHY) and "home" in alarm_for(40, WHY) and "home" not in alarm_for(40)


def test_session_and_replay(clk):
    sm = SessionManager(clock=clk)
    sm.on_alarm_state(E.DISARMED, E.TRIGGERED, {"arm_mode": None, "home": True}, trigger_reason=WHY)
    s = sm.active
    assert s["triggered"] and s["mode"] is None and s["events"][0]["reason"] == WHY and s["events"][0]["home"]
    clk.t += 1800
    sm.on_alarm_state(E.TRIGGERED, E.DISARMED, {"over": True})
    assert s["end_reason"] == "over" and s["ended"]
    posts, why = W.replay_session(s, E.parse_config(RAW))
    assert why == "" and len(posts) == 1 and WHY in posts[0].text  # nobody disarmed: no end message


@pytest.mark.parametrize("mode", [E.ARMED_NIGHT, E.ARMED_HOME])
def test_a_night_or_home_alarm_going_off_becomes_one(eng, clk, mode):
    """A window opened with people home, its sirens over: the button must still bring every siren and the groups."""
    run(eng, eng.arm(mode))
    run(eng, eng.trigger("window"))
    assert eng.incident_night and eng.group_incident is None
    clk.t += 240
    eng.timer_fired(E.T_NIGHT_STOP)
    assert not eng.sirens_on
    folder = eng.incident
    eng.drain_events()
    out = panic(eng)
    assert eng.incident == folder and eng.home_alarm and has(out, E.SirensOn) == [E.SirensOn("away")]
    timers = {c.name: c.seconds for c in has(out, E.StartTimer)}
    assert timers == {E.T_TRIGGER_END: 1800, E.T_GROUP_START: eng.cfg.whatsapp.start_after}  # from now: time to cancel
    assert [c.message for c in has(out, E.Notify)] == [WHY] and not has(out, *QUIET)
    assert eng.drain_events() == [("triggered", {"reason": WHY, "zone": None})]
    assert WHY in has(eng.timer_fired(E.T_GROUP_START), E.GroupPost)[0].text
    assert eng.timer_fired(E.T_NIGHT_STOP) == [] and eng.sirens_on
    assert eng.trigger("again", anytime=True) == []
    over(eng, clk)
    assert eng.state == mode


def test_night_then_trigger_in_the_session(clk):
    sm = SessionManager(clock=clk)
    night = {"arm_mode": E.ARMED_NIGHT}
    sm.on_alarm_state(E.DISARMED, E.ARMED_NIGHT, night)
    sm.on_alarm_state(E.ARMED_NIGHT, E.TRIGGERED, night, trigger_reason="window")
    s = sm.active
    assert W.replay_session(s, E.parse_config(RAW))[0] == []
    clk.t += 240
    sm.on_alarm_state(E.TRIGGERED, E.TRIGGERED, {**night, "home": True}, trigger_reason=WHY)
    assert [e["reason"] for e in s["events"] if e["milestone"] == "triggered"] == ["window", WHY]
    posts, _ = W.replay_session(s, E.parse_config(RAW))
    assert posts[0].t == clk.t + 30 and WHY in posts[0].text


def test_after_a_visit_people_are_home(eng, clk):
    run(eng, eng.arm(E.ARMED_AWAY))
    run(eng, eng.timer_fired(E.T_EXIT))
    out = run(eng, eng.trigger(WHY, anytime=True, visited=True))
    assert eng.home_alarm and has(out, E.SirensOn) and not has(out, *QUIET)
    assert not E.is_lockdown(eng.state, eng.arm_mode, False, eng.home_alarm) and E.is_lockdown(eng.state, eng.arm_mode, False)
    over(eng, clk)
    assert eng.state == E.ARMED_AWAY


def test_exit_delay_of_an_empty_house_is_armed_after(eng, clk):
    run(eng, eng.person_changed("not_home"))
    clk.t += 60
    run(eng, eng.timer_fired(E.T_LEAVE))
    assert eng.state == E.ARMING
    assert E.T_LEAVE in timer_names(panic(eng))
    over(eng, clk)
    run(eng, eng.timer_fired(E.T_LEAVE))
    assert eng.arm_mode == E.ARMED_AWAY and eng.state in (E.ARMING, E.ARMED_AWAY)
