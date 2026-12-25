"""Unit tests for Vigie session logging and generic camera event classification."""

import vigie_core as E


class Clock:
    def __init__(self, t=1_700_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def test_classify_camera_event_all_statuses():
    # Trusted context (pending / triggered)
    assert E.classify_camera_event("trusted", None, 0.5, has_images=False) == E.STATUS_LIKELY_HUMAN
    # Evidence only (camera detected, LLM skipped)
    assert E.classify_camera_event("evidence", None, 0.5) == E.STATUS_TRACE
    # Person check failed (no image or LLM down) -> possible human
    assert E.classify_camera_event("llm", None, 0.5, has_images=False) == E.STATUS_POSSIBLE_HUMAN
    assert E.classify_camera_event("llm", None, 0.5, has_images=True) == E.STATUS_POSSIBLE_HUMAN
    assert E.classify_camera_event("llm", E.Verdict(True, 0.9), 0.5, error="boom") == E.STATUS_POSSIBLE_HUMAN
    # Alarm/garden check failed -> trace
    assert E.classify_camera_event("check", None, 0.5, has_images=False) == E.STATUS_TRACE
    assert E.classify_camera_event("garden", None, 0.5, has_images=True) == E.STATUS_TRACE
    assert E.classify_camera_event("check", E.RoomCheck(True, 0.9), 0.5, error="timeout") == E.STATUS_TRACE
    # Checked outcomes
    assert E.classify_camera_event("llm", E.Verdict(True, 0.8, False), 0.5) == E.STATUS_HUMAN
    assert E.classify_camera_event("llm", E.Verdict(False, 0.1, True), 0.5) == E.STATUS_PET
    assert E.classify_camera_event("llm", E.Verdict(False, 0.1, False), 0.5) == E.STATUS_FALSE_POSITIVE
    # Below confirm_threshold: unconfirmed human -> possible human (or pet if pet_detected)
    assert E.classify_camera_event("llm", E.Verdict(True, 0.4, False), 0.5) == E.STATUS_POSSIBLE_HUMAN
    assert E.classify_camera_event("llm", E.Verdict(True, 0.4, True), 0.5) == E.STATUS_PET
    # RoomCheck (alarm / garden) with pet_detected
    assert E.classify_camera_event("check", E.RoomCheck(False, 0.0, False, "", "chat", "g4", pet=True), 0.5) == E.STATUS_PET
    assert E.classify_camera_event("garden", E.RoomCheck(True, 0.7, False, "", "intruder", "g4"), 0.5) == E.STATUS_HUMAN
    assert E.classify_camera_event("check", E.RoomCheck(False, 0.0, False, "", "empty", "g4"), 0.5) == E.STATUS_FALSE_POSITIVE


def test_session_lifecycle_and_counts():
    clk = Clock()
    sm = E.SessionManager(clock=clk)
    assert sm.active is None

    # Disarmed actions go to system_events
    sm.record_event({"kind": "action", "msg": "drive test", "detail": True})
    assert len(sm.system_events) == 1 and len(sm.sessions) == 0

    # Arming -> armed_away
    sm.on_alarm_state(E.DISARMED, E.ARMING, {"arm_mode": E.ARMED_AWAY, "changed_by": "alice"})
    assert sm.active is not None
    sid = sm.active["id"]
    clk.t += 90
    sm.on_alarm_state(E.ARMING, E.ARMED_AWAY, {"arm_mode": E.ARMED_AWAY}, bypass_labels=["Kitchen window"])
    assert sm.active["mode"] == E.ARMED_AWAY
    assert sm.active["bypassed"] == ["Kitchen window"]

    # In-flight camera event -> finalized as pet -> counts updated
    cam_ev = sm.record_event({"kind": "camera", "room": "living", "mode": "llm", "pending": True,
                              "status": E.STATUS_POSSIBLE_HUMAN, "frames": ["1.jpg"]})
    assert sm.active["counts"]["possible_human"] == 0  # pending events aren't counted yet
    cam_ev["pending"] = False
    cam_ev["status"] = E.STATUS_PET
    sm.recompute(sid)
    assert sm.active["counts"]["pet"] == 1

    # Contact + pending + triggered + disarmed
    sm.record_event({"kind": "contact", "label": "Front door", "bypassed": False})
    clk.t += 1
    sm.on_alarm_state(E.ARMED_AWAY, E.PENDING, {"arm_mode": E.ARMED_AWAY, "delay": 120},
                      open_labels=["Front door"])
    clk.t += 10
    sm.on_alarm_state(E.PENDING, E.TRIGGERED, {"arm_mode": E.ARMED_AWAY}, trigger_reason="window")
    assert sm.active["triggered"] is True and sm.active["peak_level"] == 3
    assert sm.active["counts"]["alarm"] == 2  # pending + triggered
    assert sm.active["counts"]["contact"] == 1

    clk.t += 20
    sm.on_alarm_state(E.TRIGGERED, E.DISARMED, {"changed_by": "phone"})
    assert sm.active is None
    summary = sm.summaries()[0]
    assert summary["id"] == sid and summary["ended"] == clk.t and summary["end_reason"] == "disarmed"
    assert summary["disarmed_by"] == "phone" and summary["triggered"] is True


def test_recordings_in_session_but_not_counted():
    """A camera's own recordings are session events (incident report) but stay out of the counts."""
    sm = E.SessionManager(clock=Clock())
    sm.on_alarm_state(E.DISARMED, E.ARMING, {"arm_mode": E.ARMED_AWAY})
    rec = {"kind": "camera", "room": "doorbell", "mode": "recording", "why": "recording", "status": E.STATUS_TRACE}
    sm.record_event(dict(rec))
    assert E.is_recording(rec) and any(E.is_recording(e) for e in sm.active["events"])
    assert sm.active["counts"]["trace"] == 0
    s = sm.summaries()[-1]
    assert s["event_count"] == len(sm.active["events"]) - 1
    assert s["primary_count"] == sum(1 for e in sm.active["events"] if not E.is_recording(e))


def test_late_camera_event_stays_attached_to_closed_session():
    clk = Clock()
    sm = E.SessionManager(clock=clk)
    sm.on_alarm_state(E.DISARMED, E.ARMED_AWAY, {"arm_mode": E.ARMED_AWAY})
    sid = sm.active["id"]
    cam_ev = sm.record_event({"kind": "camera", "room": "office", "mode": "llm", "pending": True,
                              "status": E.STATUS_POSSIBLE_HUMAN})
    clk.t += 5
    sm.on_alarm_state(E.ARMED_AWAY, E.DISARMED, {})
    assert sm.active is None
    cam_ev["pending"] = False
    cam_ev["status"] = E.STATUS_FALSE_POSITIVE
    sm.recompute(cam_ev["session_id"])
    assert sm.get_session(sid)["counts"]["false_positive"] == 1
    assert len(sm.system_events) == 0


def test_cancelled_arming_and_startup_resume_and_stale_close():
    clk = Clock()
    sm = E.SessionManager(clock=clk)
    sm.on_alarm_state(E.DISARMED, E.ARMING, {"arm_mode": E.ARMED_AWAY})
    clk.t += 10
    sm.on_alarm_state(E.ARMING, E.DISARMED, {})
    assert sm.summaries()[-1]["end_reason"] == "cancelled"

    # Restart while armed: active session preserved across dump/load and backend unavailable roundtrip
    clk.t += 100
    sm.on_alarm_state(E.DISARMED, E.ARMED_NIGHT, {"arm_mode": E.ARMED_NIGHT})
    dumped = sm.dump()
    sm2 = E.SessionManager(clock=clk)
    sm2.load(dumped)
    assert sm2.active is not None
    n_before = len(sm2.active["events"])
    sm2.on_alarm_state(None, E.ARMED_NIGHT, {"arm_mode": E.ARMED_NIGHT})
    assert len(sm2.active["events"]) == n_before  # no duplicate milestone on same-state resume

    # Startup when already disarmed closes stale session
    sm3 = E.SessionManager(clock=clk)
    sm3.load(dumped)
    sm3.close_stale()
    assert sm3.active is None
    assert sm3.summaries()[-1]["end_reason"] == "closed_on_startup"


def test_event_cap_drops_detail_actions_first():
    clk = Clock()
    sm = E.SessionManager(clock=clk, max_events_per_session=4)
    sm.on_alarm_state(E.DISARMED, E.ARMED_AWAY, {"arm_mode": E.ARMED_AWAY})
    sm.record_event({"kind": "action", "msg": "noise", "detail": True})
    sm.record_event({"kind": "camera", "room": "living", "mode": "llm", "status": E.STATUS_HUMAN})
    sm.record_event({"kind": "contact", "label": "Porte"})
    # 5th event pushes count past 4 -> drops the detail action, keeps alarm + camera + contact
    sm.record_event({"kind": "tamper", "event": "camera_lost", "room": "living"})
    evs = sm.active["events"]
    assert len(evs) == 4
    assert not any(e.get("kind") == "action" for e in evs)
    assert any(e.get("kind") == "camera" for e in evs)


def test_tamper_count_ignores_reconnections():
    evs = [{"kind": "tamper", "event": "camera_lost", "room": "living"},
           {"kind": "tamper", "event": "camera_back", "room": "living"},
           {"kind": "tamper", "event": "internet_lost"}, {"kind": "tamper", "event": "internet_back"},
           {"kind": "tamper", "event": "light_on"}]
    assert E.count_events(evs)["tamper"] == 3


def test_low_confidence_human_is_possible_human():
    assert E.classify_camera_event("llm", E.Verdict(True, 0.3, False), 0.5) == E.STATUS_POSSIBLE_HUMAN
    assert E.classify_camera_event("llm", E.Verdict(True, 0.3, True), 0.5) == E.STATUS_PET


def test_pending_camera_event_is_closed_on_load():
    m = E.SessionManager(clock=Clock(100))
    ev = {"id": "e1", "t": 1.0, "kind": "camera", "mode": "llm", "pending": True,
          "status": E.STATUS_POSSIBLE_HUMAN, "frames": ["a.jpg"], "verdict": None}
    m.load({"sessions": [{"id": "s1", "started": 0, "ended": 5, "events": [ev]}], "system_events": [dict(ev)]})
    got = m.sessions[0]["events"][0]
    assert got["pending"] is False and got["error"] == "interrupted"
    assert m.sessions[0]["counts"]["possible_human"] == 1
    assert m.system_events[0]["pending"] is False


def test_cleanup_logs_after_disarm_join_closed_session():
    clock = Clock(100)
    m = E.SessionManager(clock=clock)
    m.on_alarm_state(None, "armed_away", {}, now=100)
    m.on_alarm_state("armed_away", "disarmed", {}, now=200)
    m.record_event({"kind": "action", "msg": "sirens off"}, now=205)
    m.record_event({"kind": "action", "msg": "much later"}, now=400)
    assert any(e.get("msg") == "sirens off" for e in m.sessions[0]["events"])
    assert [e["msg"] for e in m.system_events] == ["much later"]


def spans(sm):
    """The last session's incident spans, without their counts (test_span_counts)."""
    return [{k: v for k, v in sp.items() if k not in ("counts", "event_count")} for sp in sm.summaries()[-1]["incidents"]]


def test_span_counts():
    """Each span carries the counts of the events from its start to its end (the journal's span cards)."""
    clk = Clock(1000.0)
    sm = E.SessionManager(clock=clk)
    sm.on_alarm_state(E.DISARMED, E.ARMED_AWAY, {"arm_mode": E.ARMED_AWAY})
    sm.record_event({"kind": "contact", "label": "Front door"}, now=1500)  # before the visit
    clk.t = 2000
    sm.set_visit(True)
    sm.record_event({"kind": "contact", "label": "Front door"}, now=2100)
    sm.record_event({"kind": "camera", "room": "living", "status": "likely_human"}, now=2200)
    sm.record_event({"kind": "action", "msg": "low level", "detail": True}, now=2300)
    clk.t = 3000
    sm.set_visit(False)
    sm.record_event({"kind": "camera", "room": "living", "status": "pet"}, now=3500)  # after it
    (visit,) = sm.summaries()[-1]["incidents"]
    assert visit["counts"]["contact"] == 1 and visit["counts"]["likely_human"] == 1 and visit["counts"]["pet"] == 0
    assert visit["event_count"] == 4  # its start and end, the door, the person (not the low-level action)


def test_incident_spans():
    clk = Clock(1000.0)
    sm = E.SessionManager(clock=clk)
    sm.on_alarm_state(E.DISARMED, E.ARMED_AWAY, {"arm_mode": E.ARMED_AWAY})
    # a countdown that goes off, then back to armed
    clk.t = 2000
    sm.on_alarm_state(E.ARMED_AWAY, E.PENDING, {"arm_mode": E.ARMED_AWAY, "delay": 30})
    clk.t = 2030
    sm.on_alarm_state(E.PENDING, E.TRIGGERED, {"arm_mode": E.ARMED_AWAY})
    clk.t = 2500
    sm.on_alarm_state(E.TRIGGERED, E.ARMED_AWAY, {"arm_mode": E.ARMED_AWAY})
    # the garden watch, still running
    clk.t = 3000
    sm.record_event({"kind": "garden", "milestone": "started", "level": 1})
    assert spans(sm) == [
        {"t0": 2000, "t1": 2500, "kind": "alarm", "level": 3}, {"t0": 3000, "t1": None, "kind": "garden", "level": 1}]
    clk.t = 3100
    sm.record_event({"kind": "garden", "milestone": "ended", "level": 0})
    # coming home: a countdown, then the disarm (the session's normal end) is not an incident
    clk.t = 4000
    sm.on_alarm_state(E.ARMED_AWAY, E.PENDING, {"arm_mode": E.ARMED_AWAY, "delay": 30})
    clk.t = 4010
    sm.on_alarm_state(E.PENDING, E.DISARMED, {"changed_by": "phone"})
    assert spans(sm) == [
        {"t0": 2000, "t1": 2500, "kind": "alarm", "level": 3}, {"t0": 3000, "t1": 3100, "kind": "garden", "level": 1}]


def test_incident_span_running_and_disarmed_after_trigger():
    clk = Clock(1000.0)
    sm = E.SessionManager(clock=clk)
    sm.on_alarm_state(E.DISARMED, E.ARMED_AWAY, {"arm_mode": E.ARMED_AWAY})
    clk.t = 1500
    sm.record_event({"kind": "alarm", "milestone": "pending", "state": E.PENDING, "delay": 30})
    assert spans(sm) == [{"t0": 1500, "t1": None, "kind": "alarm", "level": 1}]
    clk.t = 1530
    sm.on_alarm_state(E.ARMED_AWAY, E.TRIGGERED, {"arm_mode": E.ARMED_AWAY})
    clk.t = 1600
    sm.on_alarm_state(E.TRIGGERED, E.DISARMED, {})
    assert spans(sm) == [{"t0": 1500, "t1": 1600, "kind": "alarm", "level": 3}]


def test_visit_spans_in_the_arm_session():
    """A visit is a span of the arm session going on, from its visit_started event to its visit_ended one."""
    clk = Clock(1000.0)
    sm = E.SessionManager(clock=clk)
    assert sm.set_visit(True) is False  # disarmed: no session, no visit
    sm.on_alarm_state(E.DISARMED, E.ARMED_AWAY, {"arm_mode": E.ARMED_AWAY})
    clk.t = 2000
    assert sm.set_visit(True, by="NFC card", record="visit_x") is True
    assert sm.set_visit(True) is False  # already on
    assert E.open_visit(sm.active)["t0"] == 2000
    sm.record_event({"kind": "contact", "label": "Front door"})  # the visit's doors: the same session
    clk.t = 3000
    assert sm.set_visit(False, by="nobody for 20 min") is True and sm.set_visit(False) is False
    assert E.open_visit(sm.active) is None
    clk.t = 4000
    sm.set_visit(True)
    assert len(sm.sessions) == 1
    assert spans(sm) == [
        {"t0": 2000, "t1": 3000, "kind": "visit", "by": "NFC card", "record": "visit_x"},
        {"t0": 4000, "t1": None, "kind": "visit", "by": None, "record": None}]
    sm2 = E.SessionManager(clock=clk)
    sm2.load(sm.dump())  # kept on disk: the events carry it
    assert sm2.summaries() == sm.summaries()
    # a disarm during a visit closes its span with the session; ending the mode after records nothing
    clk.t = 4500
    sm.on_alarm_state(E.ARMED_AWAY, E.DISARMED, {"changed_by": "Alice"})
    assert spans(sm)[-1]["t1"] == 4500
    assert sm.set_visit(False) is False and not sm.system_events
    # a session that ended as a visit started: no visit in it
    sm.on_alarm_state(E.DISARMED, E.ARMED_AWAY, {"arm_mode": E.ARMED_AWAY})
    clk.t = 5000
    sm.set_visit(True)
    sm.on_alarm_state(E.ARMED_AWAY, E.DISARMED, {})
    assert spans(sm) == []


def test_a_visit_started_during_the_countdown_ends_it():
    clk = Clock(1000.0)
    sm = E.SessionManager(clock=clk)
    sm.on_alarm_state(E.DISARMED, E.ARMED_AWAY, {"arm_mode": E.ARMED_AWAY})
    clk.t = 2000
    sm.on_alarm_state(E.ARMED_AWAY, E.PENDING, {"arm_mode": E.ARMED_AWAY, "delay": 30})
    clk.t = 2010
    sm.set_visit(True)  # the visitor typed their code: the engine goes back to armed
    sm.on_alarm_state(E.PENDING, E.ARMED_AWAY, {"arm_mode": E.ARMED_AWAY})
    assert spans(sm) == [
        {"t0": 2000, "t1": 2010, "kind": "alarm", "level": 1},
        {"t0": 2010, "t1": None, "kind": "visit", "by": None, "record": None}]


def test_garden_spans_by_level_end_at_the_alarm():
    clk = Clock(1000.0)
    sm = E.SessionManager(clock=clk)
    sm.on_alarm_state(E.DISARMED, E.ARMED_AWAY, {"arm_mode": E.ARMED_AWAY})
    clk.t = 2000
    sm.record_event({"kind": "garden", "milestone": "started", "level": 1})
    clk.t = 2120
    sm.record_event({"kind": "garden", "milestone": "level2", "level": 2})
    assert spans(sm) == [
        {"t0": 2000, "t1": 2120, "kind": "garden", "level": 1}, {"t0": 2120, "t1": None, "kind": "garden", "level": 2}]
    # level 3 is the alarm: Vigie triggers backend, no "ended" is recorded
    clk.t = 2240
    sm.on_alarm_state(E.ARMED_AWAY, E.TRIGGERED, {"arm_mode": E.ARMED_AWAY})
    clk.t = 2600
    sm.on_alarm_state(E.TRIGGERED, E.DISARMED, {})
    assert spans(sm) == [
        {"t0": 2000, "t1": 2120, "kind": "garden", "level": 1}, {"t0": 2120, "t1": 2240, "kind": "garden", "level": 2},
        {"t0": 2240, "t1": 2600, "kind": "alarm", "level": 3}]


def test_prune_by_age():
    m = E.SessionManager(clock=lambda: 1000.0)
    m.sessions.extend([{"id": "a", "started": 10, "ended": 20, "events": []},
                       {"id": "b", "started": 30, "ended": 600, "events": []},
                       {"id": "c", "started": 40, "ended": None, "events": []}])  # still open: kept
    m.system_events.extend([{"t": 50}, {"t": 700}])
    assert m.prune(500) == 2
    assert [s["id"] for s in m.sessions] == ["b", "c"] and list(m.system_events) == [{"t": 700}]
    assert m.prune(500) == 0


def test_the_event_a_late_check_completes():
    a = {"t": 100.0, "mode": "evidence", "sensor": "s1"}
    b, other = {"t": 103.0, "mode": "evidence", "sensor": "s1"}, {"t": 103.0, "mode": "evidence", "sensor": "s2"}
    checked = {"t": 103.0, "mode": "llm", "sensor": "s1"}
    assert E.detection_event([a, other, checked, b], "s1", 102.9) is b
    assert E.detection_event([a, other, checked], "s1", 110.0) is None
