"""Contacts that become unavailable, and what a restart must not lose: the leave delay, the daily times."""

import copy
from datetime import datetime, timedelta, timezone

import pytest
import vigie_core as E
from test_engine import MAIN, RAW, WINDOW, Clock, arm, kinds


@pytest.fixture
def clk():
    return Clock()


@pytest.fixture
def eng(clk):
    raw = copy.deepcopy(RAW)
    raw["access"][0]["presence"] = "person.a"
    e = E.Engine(E.parse_config(raw), clock=clk)
    for c in (MAIN, WINDOW):
        e.contact_changed(c, None, "off")
    return e


def test_opened_while_unavailable_is_an_opening(eng):
    arm(eng)
    eng.contact_changed(MAIN, "off", "unavailable")
    eng.contact_changed(MAIN, "unavailable", "unknown")
    eng.contact_changed(MAIN, "unknown", "on")
    assert eng.state == E.PENDING


def test_a_zigbee_restart_is_no_opening(eng):
    eng.contact_changed(WINDOW, "off", "on")
    arm(eng, bypassed=[WINDOW])
    for old, new in (("on", "unavailable"), ("unavailable", "on")):
        eng.contact_changed(WINDOW, old, new)
    eng.contact_changed(MAIN, "off", "unavailable")
    eng.contact_changed(MAIN, "unavailable", "off")
    assert eng.state == E.ARMED_AWAY


def test_lost_contacts_are_told_together(eng, clk):
    arm(eng)
    assert eng.contact_changed(MAIN, "off", "unavailable") == [E.StartTimer(E.T_CONTACTS_LOST, 60)]
    clk.t += 10
    assert eng.contact_changed(WINDOW, "off", "unavailable") == []  # the timer runs
    clk.t += 50
    out = eng.timer_fired(E.T_CONTACTS_LOST)
    assert kinds(out) == ["RecordEvent", "Notify", "StartTimer"] and eng.contacts_lost == {MAIN}
    assert out[2].seconds == 10
    clk.t += 10
    out = eng.timer_fired(E.T_CONTACTS_LOST)
    assert out[1].fields["labels"] == "Front door, Kitchen window" and eng.state == E.ARMED_AWAY
    assert kinds(eng.contact_changed(MAIN, "unavailable", "off")) == ["RecordEvent"]
    assert kinds(eng.contact_changed(WINDOW, "unavailable", "off")) == ["RecordEvent", "Notify"]
    assert eng.contacts_lost == set()


def test_a_short_gap_or_disarmed_says_nothing(eng, clk):
    assert eng.contact_changed(MAIN, "off", "unavailable") == []  # disarmed
    eng.contact_changed(MAIN, "unavailable", "off")
    arm(eng)
    eng.contact_changed(MAIN, "off", "unavailable")
    eng.contact_changed(MAIN, "unavailable", "off")
    clk.t += 60
    assert eng.timer_fired(E.T_CONTACTS_LOST) == []


def test_unavailable_at_arming_and_after_a_restart(eng, clk):
    eng.contact_changed(MAIN, "off", "unavailable")
    assert any(isinstance(c, E.Notify) and c.kind == "armed_problems" and "Front door" in c.message for c in arm(eng))
    again = E.Engine(eng.cfg, clock=clk)
    again.contact_changed(MAIN, None, None)  # its integration isn't loaded yet
    assert E.StartTimer(E.T_CONTACTS_LOST, 60) in again.restore_alarm(eng.alarm_state())


def restarted(eng, clk):
    out = E.Engine(eng.cfg, clock=clk)
    out.restore_alarm(eng.alarm_state())
    return out


def test_the_leave_delay_survives_a_restart(eng, clk):
    eng.restore_alarm(None)
    eng.person_changed("home")
    eng.person_changed("not_home")
    clk.t += 5
    e = restarted(eng, clk)
    assert e.resume_leave() == []  # the residents aren't known yet
    assert e.person_changed("not_home") == [E.StartTimer(E.T_LEAVE, 55)]
    assert e.timer_fired(E.T_LEAVE) == [E.ArmAway(notify=False)] and e.leave_at is None
    e = restarted(eng, clk)
    clk.t += 3600
    e.person_state = "not_home"
    assert e.resume_leave() == [E.StartTimer(E.T_LEAVE, 30)]  # over during the stop: a moment for the trackers
    e = restarted(eng, clk)
    e.person_state = "home"
    assert e.resume_leave() == [] and e.leave_at is None


def test_an_empty_disarmed_house_is_not_armed_by_a_restart(eng, clk):
    eng.restore_alarm(None)
    eng.person_changed("home")
    eng.person_changed("not_home")
    eng.timer_fired(E.T_LEAVE)
    e = restarted(eng, clk)  # disarmed on purpose since
    e.person_state = "not_home"
    assert e.resume_leave() == []


def test_missed_daily_times():
    now = datetime(2026, 12, 22, 22, 20, tzinfo=timezone(timedelta(hours=1)))
    before, after = (now - timedelta(minutes=25)).timestamp(), (now - timedelta(minutes=10)).timestamp()
    assert E.missed("22:00", before, now) and not E.missed("22:00", after, now)
    assert not E.missed("22:00", None, now) and not E.missed("", before, now)
    assert not E.missed("22:30", before, now) and not E.missed("07:00", before - 86400, now)  # later; too long ago
    assert E.missed("23:50", before, now.replace(hour=23) + timedelta(hours=1))  # across midnight


def test_the_contacts_watched_now(eng):
    assert eng.contacts_watched() == []  # disarmed
    arm(eng, bypassed=[WINDOW])
    assert WINDOW not in eng.contacts_watched() and MAIN in eng.contacts_watched()
    eng.contact_changed(MAIN, "off", "unavailable")
    assert MAIN not in eng.contacts_watched()
    eng.contact_changed(MAIN, "unavailable", "off")
    eng.set_visitor(True)
    assert eng.contacts_watched() == [] == eng.snapshot()["contacts_watched"]
