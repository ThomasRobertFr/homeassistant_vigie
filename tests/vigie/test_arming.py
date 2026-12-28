"""Vigie as the alarm panel: arming, delays, sensors, trigger time, restore, codes.

Run from the repo root:
    uv run --no-project --with pytest --with pyyaml pytest -p no:cacheprovider tests/vigie -q
"""

import copy

import pytest

import vigie_core as E  # noqa: E402 - loaded by conftest.py

from test_drill import drill

from test_engine import MAIN, RAW, GLASS, WINDOW, Clock

PRESENCE_SALON = E.PRESENCE_PREFIX + "living"
REQUESTS = (E.TriggerAlarm, E.Disarm, E.ArmAway, E.ArmNight)


def raw_vigie(access=None, **alarm):
    raw = copy.deepcopy(RAW)
    raw["access"] = access or [{"name": "Alice", "type": "resident", "code": "1234"}, {"name": "Guest", "type": "resident", "code": "5678"}, {"name": "Google", "type": "google", "code": "4321"}]
    raw["alarm"] = alarm
    return raw


@pytest.fixture
def clk():
    return Clock()


@pytest.fixture
def eng(clk):
    e = E.Engine(E.parse_config(raw_vigie()), clock=clk)
    e.restore_alarm(None)
    return e


def run(eng, cmds):
    """The HA layer's part: the engine's own alarm requests go back to it (the alarm panel's own state machine)."""
    out = []
    for c in cmds:
        out.append(c)
        if isinstance(c, REQUESTS):
            out += run(eng, eng.request(c, by="Vigie"))
    return out


def timers(cmds):
    return {c.name: c.seconds for c in cmds if isinstance(c, E.StartTimer)}


def fire(eng, name):
    return run(eng, eng.timer_fired(name))


def armed_away(eng, clk):
    eng.arm(E.ARMED_AWAY, by="Alice")
    clk.t += 90
    return fire(eng, E.T_EXIT)


# ---- config

def test_a_code_is_required_and_the_alarm_section_is_not():
    raw = copy.deepcopy(RAW)
    assert "alarm" not in raw and E.parse_config(raw).alarm == E.config.AlarmCore()
    del raw["access"]
    with pytest.raises(E.ConfigError, match="^access: at least one resident with a code"):
        E.parse_config(raw)
    raw = copy.deepcopy(RAW)
    raw["alarm"] = "alarm_control_panel.alarm"  # a bare entity id is not accepted
    with pytest.raises(E.ConfigError, match="a mapping"):
        E.parse_config(raw)


def test_mapping_form():
    cfg = E.parse_config(raw_vigie(exit={"away": 60}, entry=90, trigger_time=600))
    core = cfg.alarm
    assert core.exit == {E.ARMED_AWAY: 60, E.ARMED_HOME: 0, E.ARMED_NIGHT: 0, E.ARMED_VACATION: 90}
    assert (core.entry, core.trigger_time) == (90, 600)
    assert [c.name for c in cfg.access] == ["Alice", "Guest", "Google"]
    assert cfg.google.name == "Google"


R = {"name": "T", "type": "resident", "code": "1234"}


@pytest.mark.parametrize("change, match", [
    ({"access": [R, {"name": "G", "type": "google", "code": "1111"}, {"name": "H", "type": "google", "code": "2222"}]}, "at most one"),
    ({"access": [{**R, "code": "12"}]}, "4 to 8 digits"),
    ({"access": [R, {**R, "code": "5678"}]}, "same name"),
    ({"access": [R, {**R, "name": "U"}]}, "same code"),
    ({"access": [{"name": "G", "type": "google", "code": "1111"}]}, "at least one resident with a code"),
    ({"access": [{**R, "type": "visitor"}]}, "at least one resident with a code"),
    ({"access": [{"name": "T", "type": "resident", "presence": "person.t"}]}, "at least one resident with a code"),
    ({"access": [{**R, "pin": 1}]}, "unknown key"),
    ({"access": [{"name": "T", "code": "1234"}]}, r"access\[0\].type: resident, visitor or google"),
    ({"access": [{**R, "type": "guest"}]}, r"access\[0\].type: one of"),
    ({"access": [{"type": "resident", "code": "1234"}]}, r"access\[0\].name: a name"),
    ({"access": [R, {"name": "V", "type": "visitor"}]}, r"access\[1\]: a code or a presence"),
    ({"access": [{**R, "stay": 600}]}, r"access\[0\].stay: not for a resident"),
    ({"access": [R, {"name": "V", "type": "visitor", "code": "5678", "notify": "notify.v"}]}, r"access\[1\].notify: not for a visitor"),
    ({"access": [R, {"name": "V", "type": "visitor", "code": "5678", "stay": 30}]}, "at least 60"),
    ({"access": [R, {"name": "G", "type": "google", "code": "1111", "presence": "person.g"}]}, r"access\[1\].presence: not for a google"),
    ({"access": [{**R, "presence": ["person.t", "person.u"]}]}, "one entity for a resident"),
    ({"access": [{**R, "presence": "person.t"}, {"name": "U", "type": "resident", "presence": "person.t"}]}, "the same presence"),
    ({"exit": {"elsewhere": 0}}, "unknown key"),  # not a key of the exit section
    ({"exit": {"away": 900}}, "between 0 and 600"),
    ({"trigger_time": 0}, "between 60 and 3600"),
    ({"mode": "vigie"}, "unknown key"),
    ({"bogus": 1}, "unknown key"),
])
def test_bad_alarm_mappings(change, match):
    with pytest.raises(E.ConfigError, match=match):
        E.parse_config(raw_vigie(**change))


# ---- arming

def test_arm_away_runs_the_exit_delay(eng, clk):
    out = eng.arm(E.ARMED_AWAY, by="Alice")
    assert eng.state == E.ARMING and eng.arm_mode == E.ARMED_AWAY
    assert timers(out) == {E.T_EXIT: 90}
    attrs = eng.alarm_attributes()
    assert attrs["arm_mode"] == E.ARMED_AWAY and attrs["delay"] == 90 and attrs["changed_by"] == "Alice"
    assert attrs["expires_at"] == clk.t + 90
    clk.t += 90
    fire(eng, E.T_EXIT)
    assert eng.state == E.ARMED_AWAY and eng.deadline is None


def test_arm_night_has_no_exit_delay(eng):
    out = eng.arm(E.ARMED_NIGHT, by="Alice")
    assert eng.state == E.ARMED_NIGHT and E.T_EXIT not in timers(out)


def test_home_mode_the_nights_rules_for_people_awake(eng, clk):
    """armed_home: every contact counts down, nobody indoors does, every siren rings, no schedule."""
    eng.person_changed("home")
    out = eng.arm(E.ARMED_HOME, by="Alice")
    assert eng.state == E.ARMED_HOME and E.T_EXIT not in timers(out)
    assert eng.night_time() == [] and eng.wake_time() == []
    run(eng, eng._presence("living", "test"))  # someone indoors: a resident
    assert eng.state == E.ARMED_HOME
    out = run(eng, eng.contact_changed(WINDOW, "off", "on"))  # a window: the countdown, not the alarm at once
    assert eng.state == E.PENDING
    note = next(c for c in out if isinstance(c, E.Notify) and c.kind == "countdown")
    assert "ALARM_ARM_AWAY" in [a["action"] for a in note.data["actions"]]  # "I'm leaving"
    out = fire(eng, E.T_ENTRY)
    assert eng.state == E.TRIGGERED and eng.incident_home
    assert E.SirensOn(E.FULL_AWAY) in out and not any(isinstance(c, E.AllLightsOff) for c in out)
    assert E.StartTimer(E.T_NIGHT_STOP, eng.cfg.home_and_night.sirens_for) in out and not any(isinstance(c, E.CloseBlinds) for c in out)
    clk.t += 1800
    fire(eng, E.T_TRIGGER_END)
    assert eng.state == E.ARMED_HOME


def test_wake_time_disarms_the_night_mode(eng):
    eng.arm(E.ARMED_NIGHT)
    assert eng.wake_time() == [E.Disarm()]


def test_leaving_from_home_mode_arms_away(eng):
    eng.person_changed("home")
    eng.arm(E.ARMED_HOME)
    eng.person_changed("not_home")
    run(eng, eng.timer_fired(E.T_LEAVE))
    assert eng.state == E.ARMING and eng.arm_mode == E.ARMED_AWAY


def test_home_mode_survives_a_restart(clk):
    e = E.Engine(E.parse_config(raw_vigie()), clock=clk)
    e.restore_alarm({"state": "armed_home", "arm_mode": "armed_home"})
    assert e.state == e.arm_mode == E.ARMED_HOME


def test_the_exit_delay_of_home_mode():
    assert E.parse_config(raw_vigie(exit={"home": 30})).alarm.exit[E.ARMED_HOME] == 30


def test_same_mode_again_does_nothing(eng):
    eng.arm(E.ARMED_NIGHT)
    assert eng.arm(E.ARMED_NIGHT) == []


def test_same_mode_during_the_exit_delay_skips_it(eng, clk):
    eng.contact_changed(WINDOW, "off", "on")  # still open: bypassed as at the end of the delay
    eng.arm(E.ARMED_AWAY, by="Alice")
    clk.t += 10
    out = eng.arm(E.ARMED_AWAY, by="Hall")
    assert eng.state == E.ARMED_AWAY and eng.deadline is None and eng.changed_by == "Hall"
    assert E.CancelTimer(E.T_EXIT) in out and eng.bypassed == [WINDOW]
    assert fire(eng, E.T_EXIT) == []  # a late timer changes nothing


def test_another_mode_during_the_exit_delay_restarts_it(eng):
    eng.arm(E.ARMED_AWAY)
    out = eng.arm(E.ARMED_VACATION)
    assert eng.state == E.ARMING and eng.arm_mode == E.ARMED_VACATION and E.T_EXIT in timers(out)


def test_contacts_open_at_the_end_of_the_exit_delay_are_bypassed(eng, clk):
    eng.contact_changed(WINDOW, "off", "on")  # open before arming
    eng.arm(E.ARMED_AWAY)
    assert eng.contact_changed(MAIN, "off", "on") == []  # during the exit delay: ignored (leaving)
    clk.t += 90
    out = fire(eng, E.T_EXIT)
    assert eng.state == E.ARMED_AWAY
    assert eng.bypassed == sorted([MAIN, WINDOW])
    assert any(isinstance(c, E.Notify) and c.kind == "armed_problems" and "Open, ignored until disarmed" in c.message for c in out)


def test_a_bypassed_contact_closed_is_watched_again(eng, clk):
    eng.contact_changed(WINDOW, "off", "on")
    eng.contact_changed(MAIN, "off", "on")
    eng.arm(E.ARMED_AWAY)
    clk.t += 90
    fire(eng, E.T_EXIT)
    assert eng.bypassed == sorted([MAIN, WINDOW])
    eng.contact_changed(MAIN, "on", "off")
    assert eng.bypassed == [WINDOW] and eng.alarm_attributes()["bypassed_sensors"] == [WINDOW]
    out = eng.contact_changed(MAIN, "off", "on")  # closed, then opened: an opening like any other
    assert eng.state == E.PENDING and timers(out)[E.T_ENTRY] == eng.cfg.alarm.entry
    assert eng.snapshot()["opened"] == [eng.cfg.label(MAIN)]  # what the panel's band says started it
    eng.disarm()
    eng.contact_changed(MAIN, "on", "off")
    eng.arm(E.ARMED_AWAY)
    clk.t += 90
    fire(eng, E.T_EXIT)
    assert eng.bypassed == [WINDOW]
    eng.contact_changed(WINDOW, "on", "off")
    assert eng.bypassed == []
    eng.contact_changed(WINDOW, "off", "on")  # a window away: the alarm at once, as any other
    assert eng.state == E.TRIGGERED


def test_a_contact_closed_before_the_end_is_not_bypassed(eng, clk):
    eng.arm(E.ARMED_AWAY)
    eng.contact_changed(MAIN, "off", "on")
    eng.contact_changed(MAIN, "on", "off")
    clk.t += 90
    fire(eng, E.T_EXIT)
    assert eng.bypassed == []


def test_leaving_from_night_disarms_then_arms_away(eng):
    eng.arm(E.ARMED_NIGHT)
    out = run(eng, eng.arm(E.ARMED_AWAY, by="Alice"))
    assert eng.state == E.ARMING and eng.arm_mode == E.ARMED_AWAY
    assert any(isinstance(c, E.SirensOff) for c in out)  # the disarm's reactions


# ---- countdown and alarm

def test_main_door_away_countdown_then_alarm_then_back_to_armed(eng, clk):
    armed_away(eng, clk)
    out = run(eng, eng.contact_changed(MAIN, "off", "on"))
    assert eng.state == E.PENDING and timers(out)[E.T_ENTRY] == 120
    assert any(isinstance(c, E.Say) for c in out)  # the welcome message
    assert eng.alarm_attributes()["open_sensors"] == {MAIN: "on"}
    clk.t += 120
    out = fire(eng, E.T_ENTRY)
    assert eng.state == E.TRIGGERED and eng.incident is not None
    assert timers(out)[E.T_TRIGGER_END] == 1800
    note = [c for c in out if isinstance(c, E.Notify) and c.data.get("tag") == "vigie_triggered"]
    assert note and "Front door" in note[0].message
    clk.t += 1800
    out = fire(eng, E.T_TRIGGER_END)
    assert eng.state == E.ARMED_AWAY and eng.incident is None
    assert any(isinstance(c, E.SirensOff) for c in out)


def test_window_away_goes_off_at_once(eng, clk):
    armed_away(eng, clk)
    out = run(eng, eng.contact_changed(WINDOW, "off", "on"))
    assert eng.state == E.TRIGGERED
    assert E.CancelTimer(E.T_ENTRY) in out


def test_window_at_night_counts_down(eng):
    eng.arm(E.ARMED_NIGHT)
    run(eng, eng.contact_changed(WINDOW, "off", "on"))
    assert eng.state == E.PENDING


def test_presence_counts_away_only(eng, clk):
    eng.arm(E.ARMED_NIGHT)
    assert run(eng, eng._presence("living", "test"))[1:] == []
    assert eng.state == E.ARMED_NIGHT
    eng.disarm()
    armed_away(eng, clk)
    out = run(eng, eng._presence("living", "test"))
    assert isinstance(out[0], E.Presence) and eng.state == E.PENDING
    assert eng.open_sensors == {PRESENCE_SALON: "on"}


def test_nothing_new_during_countdown_or_alarm(eng, clk):
    armed_away(eng, clk)
    run(eng, eng.contact_changed(MAIN, "off", "on"))
    deadline = eng.deadline
    run(eng, eng.contact_changed(GLASS, "off", "on"))
    assert eng.state == E.PENDING and eng.deadline == deadline


def test_disarm_during_countdown(eng, clk):
    armed_away(eng, clk)
    run(eng, eng.contact_changed(MAIN, "off", "on"))
    out = eng.disarm(by="Guest")
    assert eng.state == E.DISARMED and eng.deadline is None
    assert E.CancelTimer(E.T_ENTRY) in out
    assert eng.alarm_attributes() == {"arm_mode": None, "delay": None, "expires_at": None, "open_sensors": None,
                                      "bypassed_sensors": None, "changed_by": "Guest",
                                      "trigger_reason": None, "trigger_zone": None}
    assert fire(eng, E.T_ENTRY) == []  # a late timer does nothing


def test_trigger_during_a_visit_is_refused(eng, clk):
    """Nothing sets the alarm off during a visit; whoever asks for it ends the visit first (HA layer)."""
    armed_away(eng, clk)
    eng.set_visitor(True)
    assert eng.trigger("test") == [] and eng.state == E.ARMED_AWAY
    eng.set_visitor(False)
    out = eng.trigger("test")
    assert eng.state == E.TRIGGERED
    assert any(isinstance(c, E.Notify) and c.data.get("tag") == "vigie_triggered" for c in out)


def test_trigger_while_disarmed_does_nothing(eng):
    assert eng.trigger("test") == [] and eng.state == E.DISARMED


def test_departure_and_return_arm_and_disarm(eng, clk):
    eng.person_changed("home")
    eng.person_changed("not_home")
    run(eng, eng.timer_fired(E.T_LEAVE))
    assert eng.state == E.ARMING
    run(eng, eng.person_changed("home"))
    assert eng.state == E.DISARMED


def test_rehearsal_transitions_start_no_alarm_delay(eng):
    out = drill(eng)
    assert eng.state == E.TRIGGERED
    assert not {E.T_EXIT, E.T_ENTRY, E.T_TRIGGER_END} & set(timers(out))


# ---- restore

def saved_state(eng, clk, after):
    s = eng.alarm_state()
    e2 = E.Engine(eng.cfg, clock=clk)
    clk.t += after
    return e2, s


def test_restore_nothing_is_disarmed(clk):
    e = E.Engine(E.parse_config(raw_vigie()), clock=clk)
    for state, mode in (("armed_custom_bypass", "x"), ("armed_elsewhere", "armed_elsewhere"), (["armed_away"], {})):
        e.restore_alarm({"state": state, "arm_mode": mode})
        assert e.state == E.DISARMED


def test_restore_arming_keeps_what_is_left(eng, clk):
    eng.arm(E.ARMED_AWAY)
    e2, s = saved_state(eng, clk, 30)
    out = e2.restore_alarm(s)
    assert e2.state == E.ARMING and timers(out) == {E.T_EXIT: 60}


def test_restore_arming_over_is_armed_with_bypass(eng, clk):
    eng.arm(E.ARMED_AWAY)
    e2, s = saved_state(eng, clk, 300)
    e2.contact_changed(WINDOW, None, "on")  # the HA layer gives the contacts' states first
    e2.restore_alarm(s)
    assert e2.state == E.ARMED_AWAY and e2.bypassed == [WINDOW]


def test_restore_armed_keeps_bypass(eng, clk):
    eng.contact_changed(WINDOW, "off", "on")
    armed_away(eng, clk)
    e2, s = saved_state(eng, clk, 3600)
    e2.contact_changed(WINDOW, None, "on")  # still open
    e2.restore_alarm(s)
    assert e2.state == E.ARMED_AWAY and e2.bypassed == [WINDOW] and e2.changed_by == "Alice"


def test_restore_drops_a_bypass_closed_during_the_stop(eng, clk):
    eng.contact_changed(MAIN, "off", "on")
    armed_away(eng, clk)
    assert eng.bypassed == [MAIN]
    e2, s = saved_state(eng, clk, 3600)
    e2.contact_changed(MAIN, None, "off")  # closed while Vigie was stopped
    e2.restore_alarm(s)
    assert e2.state == E.ARMED_AWAY and e2.bypassed == []
    out = run(e2, e2.contact_changed(MAIN, "off", "on"))  # watched again: the plain entry countdown
    assert e2.state == E.PENDING and timers(out)[E.T_ENTRY] == e2.cfg.alarm.entry


def test_restore_countdown_gets_at_least_30_s(eng, clk):
    armed_away(eng, clk)
    run(eng, eng.contact_changed(MAIN, "off", "on"))
    e2, s = saved_state(eng, clk, 600)
    out = e2.restore_alarm(s)
    assert e2.state == E.PENDING and timers(out) == {E.T_ENTRY: 30.0}


def test_restore_alarm_going_off(eng, clk):
    armed_away(eng, clk)
    run(eng, eng.contact_changed(WINDOW, "off", "on"))
    e2, s = saved_state(eng, clk, 100)
    e2.saved_incident = eng.incident_state()
    out = e2.restore_alarm(s)
    assert e2.state == E.TRIGGERED and e2.incident == eng.incident
    assert timers(out)[E.T_TRIGGER_END] == 1700


@pytest.mark.parametrize("state, left, open_sensors", [
    (E.ARMING, 40, {}), (E.ARMED_AWAY, None, {}), (E.PENDING, 90, {MAIN: "on"}), (E.TRIGGERED, 500, {MAIN: "on"})])
def test_restore_from_the_store(clk, state, left, open_sensors):
    """The saved state as it is on disk (its keys are a format: an update of Vigie reads what the last one wrote)."""
    e = E.Engine(E.parse_config(raw_vigie()), clock=clk)
    e.contact_changed(WINDOW, None, "on")
    going_off = state == E.TRIGGERED
    saved = {"state": state, "arm_mode": E.ARMED_AWAY, "bypassed": [] if state == E.ARMING else [WINDOW],
             "changed_by": "Alice", "deadline": None if left is None else clk.t + left, "open_sensors": open_sensors,
             "trigger_reason": "Front door" if going_off else "", "trigger_zone": "living" if going_off else None,
             "leave_at": None}
    out = e.restore_alarm(saved)
    assert not any(isinstance(c, E.AlarmChanged) for c in out)
    assert e.alarm_state() == saved
    assert e.alarm_attributes() == {
        "arm_mode": E.ARMED_AWAY, "delay": left, "expires_at": saved["deadline"], "open_sensors": open_sensors or None,
        "bypassed_sensors": saved["bypassed"] or None, "changed_by": "Alice",
        "trigger_reason": "Front door" if going_off else None, "trigger_zone": "living" if going_off else None}


def test_restore_alarm_over_is_back_to_armed(eng, clk):
    armed_away(eng, clk)
    run(eng, eng.contact_changed(WINDOW, "off", "on"))
    e2, s = saved_state(eng, clk, 2000)
    e2.saved_incident = eng.incident_state()
    e2.restore_alarm(s)
    assert e2.state == E.ARMED_AWAY and e2.incident is None


# ---- codes

@pytest.fixture
def codes(clk):
    return E.CodeCheck(E.parse_config(raw_vigie()).access, clock=clk)


def test_codes_give_their_name(codes):
    assert codes.check("1234").name == "Alice"
    assert codes.check("5678").name == "Guest"
    assert codes.check(None).reason == "missing"


def test_google_code_only_through_google(codes):
    assert not codes.check("4321").ok  # at the keypad: refused
    assert codes.check("4321", via_google=True).name == "Google"
    assert not codes.check("1234", via_google=True).ok  # a keypad code via Google: refused
    assert not codes.check("", via_google=True).ok


def test_lockout_after_5_wrong_codes(codes, clk):
    for _ in range(4):
        assert codes.check("0000").reason == "wrong"
    r = codes.check("0000")
    assert r.reason == "wrong" and r.locked_until == clk.t + E.LOCKOUT
    assert codes.check("1234").reason == "locked"  # even the right one
    clk.t += E.LOCKOUT
    assert codes.check("1234").name == "Alice"


def test_a_right_code_resets_the_count(codes):
    for _ in range(4):
        codes.check("0000")
    codes.check("1234")
    for _ in range(4):
        assert codes.check("0000").locked_until is None


@pytest.mark.parametrize("code, why", [("5678", "keypad code"), ("8765", "keypad code"), ("123", "4 to 8 digits"), ("12a4", "4 to 8 digits"), ("", "missing"), (None, "missing")])
def test_a_wrong_google_pin_never_stops_the_alarm(code, why):
    """Refused in a save; at a start the alarm runs, Google's code taken for none."""
    access = [{**R, "duress_code": "8765"}, {"name": "V", "type": "visitor", "code": "5678"}, {"name": "G", "type": "google", "code": code}]
    raw = {**raw_vigie(access), "duress": {"to": ["notify.friend"]}}
    with pytest.raises(E.ConfigError, match=r"access\[2\].code: .*" + why):
        E.parse_config(raw)
    cfg = E.parse_config(raw, warnings := [])
    assert len(warnings) == 1 and warnings[0].startswith("access[2].code") and (not code or code not in warnings[0])
    assert cfg.google is not None and cfg.google.code == ""
    c = E.CodeCheck(cfg.access)
    assert c.check("1234").name == "T" and not c.check(code, via_google=True).ok and not c.check("", via_google=True).ok


# ---- what the HA layer is told

def changes(cmds):
    return [(c.old, c.new) for c in cmds if isinstance(c, E.AlarmChanged)]


def test_own_changes_are_announced_first(eng, clk):
    out = eng.arm(E.ARMED_AWAY, by="Alice")
    assert changes(out) == [(E.DISARMED, E.ARMING)]
    first = next(c for c in out if isinstance(c, E.AlarmChanged))
    assert first.attrs["arm_mode"] == E.ARMED_AWAY and first.attrs["changed_by"] == "Alice"
    clk.t += 90
    assert changes(fire(eng, E.T_EXIT)) == [(E.ARMING, E.ARMED_AWAY)]
    out = run(eng, eng.contact_changed(WINDOW, "off", "on"))
    assert changes(out) == [(E.ARMED_AWAY, E.TRIGGERED)]  # a window away: no countdown
    trig = [c for c in out if isinstance(c, E.AlarmChanged) and c.new == E.TRIGGERED][0]
    assert "Kitchen window" in trig.reason


def test_night_to_away_announces_both_steps(eng):
    eng.arm(E.ARMED_NIGHT)
    assert changes(eng.arm(E.ARMED_AWAY)) == [(E.ARMED_NIGHT, E.DISARMED), (E.DISARMED, E.ARMING)]


def test_rehearsal_changes_are_not_announced(eng):
    assert changes(drill(eng)) == []


# --------------------------------------------------------------------------- someone inside, no door opened

V = E.Verdict(True, 0.9, False, "someone", "m")


@pytest.fixture
def away(clk):
    raw = raw_vigie()
    raw["zones"]["living"]["camera"] = {"image": "camera.living"}
    e = E.Engine(E.parse_config(raw), clock=clk)
    e.restore_alarm(None)
    return e


def arm_away(eng):
    run(eng, eng.arm(E.ARMED_AWAY))
    run(eng, eng.timer_fired(E.T_EXIT))
    assert eng.state == E.ARMED_AWAY


def said(cmds):
    return [c.text for c in cmds if isinstance(c, E.Say)]


def test_presence_without_a_door_gets_a_short_countdown(away):
    arm_away(away)
    out = run(away, away.person_result("living", "llm", V, 4))
    assert away.state == E.PENDING and away.delay == 20
    assert said(out) and all("about to go off" in t for t in said(out))
    n = next(c for c in out if isinstance(c, E.Notify) and c.kind == "countdown")
    assert n.message == "Someone indoors (Living), no door opened. Siren in 20 s unless disarmed."


def test_presence_with_a_door_left_open_gets_the_full_delay(away):
    away.contact_changed(MAIN, "off", "on")
    arm_away(away)
    out = run(away, away.person_result("living", "llm", V, 4))
    assert away.delay == 120 and any(t.startswith("Hello") for t in said(out))


def test_main_door_keeps_the_full_delay(away):
    arm_away(away)
    run(away, away.contact_changed(MAIN, "off", "on"))
    assert away.delay == 120


def test_alarm_now_button_only_during_the_countdown(away):
    arm_away(away)
    assert away.notification_action(E.ACTION_TRIGGER) == []
    run(away, away.contact_changed(MAIN, "off", "on"))
    run(away, away.notification_action(E.ACTION_TRIGGER))
    assert away.state == E.TRIGGERED
    assert away.notification_action(E.ACTION_TRIGGER) == []


@pytest.mark.parametrize("alarm, night", [({"entry": 50, "entry_home_and_night": 90}, 90), ({"entry": 50}, 50)])
def test_night_entry_delay(clk, alarm, night):
    e = E.Engine(E.parse_config(raw_vigie(**alarm)), clock=clk)
    e.restore_alarm(None)
    run(e, e.arm(E.ARMED_NIGHT))
    run(e, e.contact_changed(WINDOW, "off", "on"))
    assert e.state == E.PENDING and e.delay == night
    run(e, e.disarm())
    arm_away(e)
    run(e, e.contact_changed(MAIN, "off", "on"))
    assert e.delay == 50
