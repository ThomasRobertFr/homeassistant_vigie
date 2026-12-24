"""The public events (core/events.py) and the engine's part of them (Engine.events).

Run from the repo root:
    uv run --no-project --with pytest --with pyyaml pytest -p no:cacheprovider tests/vigie -q
"""

import pytest

import vigie_core as E  # noqa: E402 - loaded by conftest.py

from test_arming import armed_away, eng, fire, run  # noqa: F401 - fixtures
from test_drill import drill
from test_engine import MAIN, V_HUMAN, V_NOBODY, WINDOW, Clock, arm, eng2, eng3, engA, tick, trigger  # noqa: F401


@pytest.fixture
def clk():
    return Clock()


def types(events):
    return [t for t, _ in events]


# ---- pure helpers

@pytest.mark.parametrize("state,mode,silent,expected", [
    (E.TRIGGERED, E.ARMED_AWAY, False, True),
    (E.TRIGGERED, E.ARMED_VACATION, False, True),
    (E.TRIGGERED, E.ARMED_NIGHT, False, False),  # someone is home
    (E.TRIGGERED, E.ARMED_AWAY, True, False),  # the silent alarm
    (E.PENDING, E.ARMED_AWAY, False, False),
    (E.ARMED_AWAY, E.ARMED_AWAY, False, False),
    (E.DISARMED, None, False, False),
])
def test_lockdown(state, mode, silent, expected):
    assert E.is_lockdown(state, mode, silent) is expected


def ctx(**kw):
    base = dict(state=E.ARMED_AWAY, arm_mode=E.ARMED_AWAY, visit=False, visit_source="", silent=False,
                sounds_on=True, rehearsal=False, session_id="s1", incident=None)
    return E.event_context(**{**base, **kw})


def test_context_keys_are_the_documented_ones():
    assert tuple(ctx()) == E.CONTEXT_KEYS


def test_context_visit_is_not_silent():
    c = ctx(visit=True, visit_source="Cleaner code", silent=True, state=E.ARMED_AWAY)
    assert c["visit"] is True and c["silent"] is False and c["visit_source"] == "Cleaner code"
    assert ctx(silent=True)["silent"] is True and ctx(silent=True)["visit_source"] is None


def test_context_lockdown_and_disarmed_mode():
    assert ctx(state=E.TRIGGERED)["lockdown"] is True
    assert ctx(state=E.TRIGGERED, silent=True)["lockdown"] is False
    assert ctx(state=E.DISARMED)["arm_mode"] is None


def test_payload_type_fields_then_context():
    p = E.event_payload("countdown", {"zone": "living", "state": "x", "type": "y"}, ctx())
    assert p["type"] == "countdown" and p["zone"] == "living" and p["state"] == E.ARMED_AWAY
    with pytest.raises(ValueError):
        E.event_payload("nope", {}, ctx())


def test_state_events_edges_only():
    a = {"lockdown": False, "sirens": False, "garden": 0}
    assert E.state_events(None, a) == []  # the first look: nothing replayed
    assert E.state_events(a, a) == []
    b = {"lockdown": True, "sirens": True, "sirens_reason": "triggered", "garden": 2}
    assert E.state_events(a, b) == [("lockdown", {"on": True}), ("sirens", {"on": True, "reason": "triggered"}),
                                    ("garden_level", {"level": 2})]
    assert E.state_events(b, {**b, "sirens_reason": "sign"}) == []  # the reason alone is no edge


# ---- the engine's events

def test_arming_armed_disarmed(eng, clk):
    eng.drain_events()
    eng.arm(E.ARMED_AWAY, by="Alice")
    ev = eng.drain_events()
    assert types(ev) == ["arming"] and ev[0][1]["mode"] == E.ARMED_AWAY and ev[0][1]["by"] == "Alice"
    assert ev[0][1]["delay"] == 90
    clk.t += 90
    fire(eng, E.T_EXIT)
    ev = eng.drain_events()
    assert ev == [("armed", {"mode": E.ARMED_AWAY, "by": "Alice", "bypassed": []})]
    eng.disarm(by="Bob")
    assert eng.drain_events() == [("disarmed", {"by": "Bob", "from": E.ARMED_AWAY})]


def test_armed_lists_bypassed(eng, clk):
    eng.contact_changed(WINDOW, "off", "on")
    eng.arm(E.ARMED_NIGHT, by="Alice")  # no exit delay at night
    ev = dict(eng.drain_events())
    assert ev["armed"]["bypassed"] == ["Kitchen window"]


def test_countdown_then_triggered(eng, clk):
    armed_away(eng, clk)
    eng.drain_events()
    run(eng, eng.contact_changed(MAIN, "off", "on"))
    (t, d), = eng.drain_events()
    assert t == "countdown" and d["opened"] == "Front door" and d["entity"] == MAIN and d["zone"] == "living"
    assert d["reason"] == "contact" and d["deadline"] == clk.t + 120
    clk.t += 120
    fire(eng, E.T_ENTRY)
    ev = eng.drain_events()
    assert types(ev) == ["triggered"] and ev[0][1]["zone"] == "living" and "Front door" in ev[0][1]["reason"]
    assert eng.alarm_attributes()["trigger_zone"] == "living"
    run(eng, eng.disarm(by="Alice"))
    assert eng.drain_events() == [("disarmed", {"by": "Alice", "from": E.TRIGGERED})]
    assert eng.alarm_attributes()["trigger_reason"] is None


def test_window_during_countdown_triggers_from_its_zone(eng, clk):
    armed_away(eng, clk)
    run(eng, eng.contact_changed(MAIN, "off", "on"))
    eng.drain_events()
    run(eng, eng.contact_changed(WINDOW, "off", "on"))
    ev = dict(eng.drain_events())
    assert ev["triggered"]["zone"] == "kitchen"


def test_trigger_reason_survives_a_restart(eng, clk):
    armed_away(eng, clk)
    run(eng, eng.contact_changed(WINDOW, "off", "on"))
    saved = eng.alarm_state()
    e2 = E.Engine(eng.cfg, clock=clk)
    e2.restore_alarm(saved)
    assert e2.alarm_attributes()["trigger_zone"] == "kitchen"
    assert types(e2.drain_events()) == ["resumed"]  # a restart replays nothing, but says it resumed the alarm


def test_person_confirmed_by_the_check(engA):
    arm(engA)
    engA.drain_events()
    engA.person_result("living", "llm", V_HUMAN, 5, "/media/x.jpg", first=V_HUMAN)
    ev = engA.drain_events()
    assert types(ev) == ["check_result", "person_confirmed", "countdown"]
    assert ev[0][1] == {"zone": "living", "result": "person", "confidence": 0.9, "description": V_HUMAN.description,
                        "models": "lite → lite", "escalated": True, "image": "/media/x.jpg", "outcome": "countdown"}
    assert ev[1][1] == {"zone": "living", "confidence": 0.9, "source": "check", "image": "/media/x.jpg",
                        "description": V_HUMAN.description}
    assert ev[2][1]["reason"] == "presence" and ev[2][1]["zone"] == "living" and ev[2][1]["opened"] is None


def test_llm_unavailable(engA):
    arm(engA)
    engA.drain_events()
    engA.person_result("living", "llm", None, 5)
    (t1, d1), (t2, d2) = engA.drain_events()
    assert (t1, d1["result"], d1["outcome"]) == ("check_result", "unavailable", "none")
    assert (t2, d2) == ("llm_unavailable", {"zone": "living", "why": "no_answer"})
    engA.person_result("living", "llm", None, 0)
    (t1, d1), (t2, d2) = engA.drain_events()
    assert d1["result"] == "no_image" and (t2, d2) == ("llm_unavailable", {"zone": "living", "why": "no_image"})


def test_check_result_nobody(engA):
    arm(engA)
    engA.drain_events()
    engA.person_result("living", "llm", V_NOBODY, 5, "/media/x.jpg")
    assert engA.drain_events() == [("check_result", {
        "zone": "living", "result": "nobody", "confidence": 0.0, "description": "un chat", "models": "lite",
        "escalated": False, "image": "/media/x.jpg", "outcome": "none"})]


def test_detection_then_check_then_locked(engA, clk):
    engA.person_detected("living", "person", "llm", "binary_sensor.living_person")
    assert engA.drain_events() == []  # disarmed: Vigie does nothing with it
    arm(engA)
    engA.drain_events()
    engA.person_detected("living", "motion", "llm", "binary_sensor.living_person")
    assert engA.drain_events() == [("detection", {"zone": "living", "sensor": "binary_sensor.living_person",
                                                  "kind": "motion", "then": "check", "locked": False})]
    clk.t += 10
    engA.person_detected("living", "motion", "llm", "binary_sensor.living_person")
    (t, d), = engA.drain_events()
    assert d["then"] == "pictures" and d["locked"] is True
    engA.person_detected("bedroom", "person", "record", "binary_sensor.bedroom_person")
    assert engA.drain_events()[0][1]["then"] == "record"


def test_signs_and_the_sirens_reason(eng2, clk):
    trigger(eng2)
    assert eng2.sirens_reason == "triggered"
    eng2.drain_events()
    eng2.contact_changed(WINDOW, "off", "on")
    assert eng2.drain_events() == [("sign", {"what": "contact", "zone": "kitchen", "entity": WINDOW, "strong": False})]
    eng2.light_switched_on("light.x")
    assert ("sign", {"what": "light", "zone": None, "entity": "light.x", "strong": False}) in eng2.drain_events()
    for _ in range(10):
        tick(eng2, clk, 30)
    assert not eng2.sirens_on and eng2.sirens_reason == "sustain_over"
    eng2.contact_changed(WINDOW, "on", "off")
    eng2.contact_changed(WINDOW, "off", "on")
    assert eng2.sirens_on and eng2.sirens_reason == "sign"


def test_alarm_over(eng2, clk):
    trigger(eng2)
    clk.t += 1800
    eng2.drain_events()
    eng2.alarm_changed(E.TRIGGERED, E.ARMED_AWAY, {"arm_mode": E.ARMED_AWAY})
    (t, d), = eng2.drain_events()
    assert t == "alarm_over" and d["minutes"] == 30 and d["zones"] == [] and d["ended"].startswith("incident_")
    assert eng2.sirens_reason == "alarm_over"


def test_house_empty(eng):
    eng.alarm_changed(None, E.DISARMED, {})
    eng.contact_changed(WINDOW, "off", "on")
    eng.person_changed("home")
    eng.drain_events()
    eng.person_changed("not_home")
    assert eng.drain_events() == [("house_empty", {"arms_in": eng.cfg.arming.leave_after, "open": ["Kitchen window"]})]
    eng.person_changed("home")
    arm(eng)
    eng.drain_events()
    eng.person_changed("not_home")
    assert eng.drain_events() == [("house_empty", {"arms_in": None, "open": ["Kitchen window"]})]  # already on


def test_tamper_lost_and_back(eng3, clk):
    arm(eng3)
    eng3.drain_events()
    eng3.camera_ping("living", False)
    clk.t += 60
    eng3.timer_fired(E.LOST_PREFIX + "living")
    assert eng3.drain_events() == [("tamper", {"what": "camera", "key": "living", "lost": True})]
    eng3.camera_ping("living", True)
    assert eng3.drain_events() == [("tamper", {"what": "camera", "key": "living", "lost": False})]


def test_internet_lost_and_back(eng3, clk):
    arm(eng3)
    eng3.drain_events()
    eng3.internet(False)
    clk.t += 60
    eng3.timer_fired(E.T_INTERNET)
    eng3.internet(True)
    assert eng3.drain_events() == [("tamper", {"what": "internet", "key": None, "lost": True}),
                                   ("tamper", {"what": "internet", "key": None, "lost": False})]


def test_drill_emits_the_rehearsed_states(engA):
    engA.drain_events()
    drill(engA)
    assert types(engA.drain_events()) == ["arming", "armed", "triggered"]


def test_feed_keeps_recent_and_fires_edges():
    sent, now = [], [100.0]
    feed = E.EventFeed(lambda: ctx(state=E.TRIGGERED), sent.append, lambda: now[0])
    feed.look({"lockdown": True, "sirens": False, "garden": 0})  # the first look: nothing
    feed.fire("triggered", {"reason": "x", "zone": "living"})
    now[0] = 105.0
    feed.look({"lockdown": False, "sirens": False, "garden": 0})
    assert [p["type"] for p in sent] == ["triggered", "lockdown"]
    assert [e["t"] for e in feed.recent] == [100.0, 105.0] and "t" not in sent[0]
    other = E.EventFeed(lambda: {}, lambda p: None, lambda: 0)
    other.load([*feed.recent, {"type": "nope"}, "junk"])
    assert len(other.recent) == 2


def test_the_panel_says_every_event():
    """www/js/activity.js words each event type (Vigie tools › Monitoring)."""
    import re
    from pathlib import Path

    js = (Path(__file__).resolve().parents[2] / "custom_components/vigie_alarm/www/js/activity.js").read_text("utf-8")
    table = js[js.index("const ACT = {"):js.index("\n};", js.index("const ACT = {"))]
    assert set(re.findall(r"^  (\w+): \[", table, re.M)) == set(E.EVENT_TYPES)


def test_the_panel_explains_every_event():
    """activity.js's "Event types" (ACT_ABOUT) lists each type once."""
    import re
    from pathlib import Path

    js = (Path(__file__).resolve().parents[2] / "custom_components/vigie_alarm/www/js/activity.js").read_text("utf-8")
    start = js.index("const ACT_ABOUT = [")
    found = re.findall(r"(\w+): \"", js[start:js.index("\n];", start)])
    assert sorted(found) == sorted(E.EVENT_TYPES)
