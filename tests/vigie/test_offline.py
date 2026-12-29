"""Without internet (core/offline.py and the engine): which person detections, that the vision model can't check, start
the countdown while away, and which count as a sign once the alarm goes off."""

import copy

import pytest
import yaml

import vigie_core as E  # noqa: E402 - loaded by conftest.py
from vigie_core import document as D
from vigie_core.panel_state import panel_state
from vigie_core.sessions import SessionManager

RAW = yaml.safe_load("""
access: [{name: Alex, type: resident, code: "1234"}]
language: en
notify: {targets: [notify.mobile_app_phone]}
tts: {entity: tts.test}
entry: {zone: living}
garden: {zone: garden, light: light.floodlight}
internet: {ping: binary_sensor.internet, lost_after: 30}
gemini: {api_key: k, fast: [f], strong: [s]}
zones:
  living:
    camera: {image: camera.living}
    sensors:
      - {entity: binary_sensor.living, kind: person, check: ai}
      - {entity: binary_sensor.living_nvr, kind: person, check: ai}
      - {entity: binary_sensor.living_pir, kind: motion, check: ai}
    contacts:
      - {entity: binary_sensor.front_door, name: Front door, main: true}
      - {entity: binary_sensor.window, name: Window}
    sirens: [switch.siren_1_alarm]
    speakers: [media_player.living]
  kitchen:
    camera: {image: camera.kitchen}
    sensors: [{entity: binary_sensor.kitchen, kind: person, check: ai}]
  bowls:
    camera: {image: camera.bowls}
    sensors: [{entity: binary_sensor.bowls, kind: person, check: ai, offline: record}]
  garden:
    camera: {image: camera.garden}
    sensors: [{entity: binary_sensor.garden, kind: person, check: ai}]
    sirens: [media_player.garden]
""")
ZONE = {"living_nvr": "living", "living_pir": "living"}


class Clock:
    t = 1_000_000.0

    def __call__(self):
        return self.t


class House:
    """An engine armed away, the internet down for a minute (unless `online`)."""

    def __init__(self, patch=None, *, online=False, mode=E.ARMED_AWAY, sensors=None):
        raw = copy.deepcopy(RAW)
        raw.update(patch or {})
        for name, own in (sensors or {}).items():
            for z in raw["zones"].values():
                for s in z.get("sensors", ()):
                    if s["entity"] == f"binary_sensor.{name}":
                        s["offline"] = own
        self.clock = Clock()
        self.e = E.Engine(E.parse_config(raw), clock=self.clock)
        self.e.arm(mode)
        self.e.timer_fired(E.T_EXIT)
        assert self.e.state == mode
        if not online:
            self.cut()

    def cut(self):
        self.e.internet(False)
        self.clock.t += 60
        return self.e.timer_fired(E.T_INTERNET)

    def see(self, name, after=0.0, kind=None):
        """`name`'s sensor turns on, `after` s later."""
        self.clock.t += after
        kind = kind or ("motion" if name.endswith("pir") else "person")
        return self.e.person_detected(ZONE.get(name, name), kind, "ai", f"binary_sensor.{name}")

    def modes(self, out):
        return [c.mode for c in out if isinstance(c, E.PersonCheck)]


# ----------------------------------------------------------------------- armed away: the rules

def test_one_detection_is_only_recorded():
    h = House()
    out = h.see("living")
    assert h.modes(out) == ["evidence"] and h.e.state == E.ARMED_AWAY
    assert [t for t, _ in h.e.drain_events() if t == "detection"] == ["detection"]


def test_three_detections_of_a_sensor_start_the_short_countdown():
    h = House()
    h.see("living")
    h.see("living", 20)
    out = h.see("living", 20)
    assert h.e.state == E.PENDING and h.e.delay == 20  # nobody came in by a door: alarm.entry_no_door
    note = next(c for c in out if isinstance(c, E.Notify) and c.kind == "person_detected")
    assert "3 detections in 40 s" in note.message and note.data["level"] == "alarm"
    sent = dict(h.e.drain_events())
    assert sent["person_confirmed"] == {"zone": "living", "confidence": None, "source": "offline", "image": None}
    assert sent["countdown"]["reason"] == "presence" and sent["countdown"]["zone"] == "living"


def test_too_slow_is_nobody():
    h = House()
    for _ in range(12):
        h.see("living", 30)  # never three in 45 s
    assert h.e.state == E.ARMED_AWAY


def test_the_joint_rule_counts_across_the_zones():
    h = House()
    h.see("living")
    h.see("kitchen", 15)
    h.see("living", 15)
    assert h.e.state == E.PENDING


def test_without_the_joint_rule_each_sensor_is_alone():
    h = House({"offline": {"joint": {"enabled": False}}})
    for name in ("living", "kitchen", "living", "kitchen"):
        h.see(name, 10)
    assert h.e.state == E.ARMED_AWAY
    h.see("living", 10)
    assert h.e.state == E.PENDING


def test_the_joint_rule_may_want_several_zones():
    h = House({"offline": {"rule": {"detections": 9, "within": 60}, "joint": {"detections": 3, "within": 60, "zones": 2}}})
    for _ in range(4):
        h.see("living", 5)
    assert h.e.state == E.ARMED_AWAY
    h.see("kitchen", 5)
    assert h.e.state == E.PENDING


def test_two_sensors_of_a_zone_seeing_the_same_thing_count_once():
    h = House({"offline": {"joint": {"detections": 3, "within": 90}}})
    for _ in range(2):  # a cat, twice: the camera and the video recorder both saw it
        h.see("living", 40)
        h.see("living_nvr", 5)
    assert h.e.state == E.ARMED_AWAY
    h.see("living_nvr", 30)
    assert h.e.state == E.PENDING


def test_a_sensor_that_only_records_never_counts():
    h = House()
    for _ in range(10):
        assert h.modes(h.see("bowls", 2)) == ["evidence"]
    h.see("living", 2)
    h.see("living", 2)
    assert h.e.state == E.ARMED_AWAY


def test_a_sensor_s_own_rule_and_trust():
    h = House(sensors={"living": {"detections": 2, "within": 30}, "kitchen": "trust"})
    h.see("living")
    h.see("living", 31)
    assert h.e.state == E.ARMED_AWAY
    h.see("living", 29)
    assert h.e.state == E.PENDING
    h = House(sensors={"kitchen": "trust"})
    h.see("kitchen")
    assert h.e.state == E.PENDING


def test_a_sensor_out_of_the_joint_rule_keeps_its_own():
    h = House(sensors={"kitchen": {"joint": False}})
    for name in ("kitchen", "living", "kitchen", "living"):
        h.see(name, 5)
    assert h.e.state == E.ARMED_AWAY
    h.see("kitchen", 5)
    assert h.e.state == E.PENDING


def test_a_motion_sensor_counts_only_with_its_own_rule():
    h = House()
    for _ in range(5):
        h.see("living_pir", 5)
    assert h.e.state == E.ARMED_AWAY
    h = House(sensors={"living_pir": {"detections": 4}})
    for _ in range(4):
        h.see("living_pir", 5)
    assert h.e.state == E.PENDING


def test_detections_too_close_count_once():
    h = House(sensors={"living": {"apart": 5, "joint": False}})
    for _ in range(4):
        h.see("living", 2)  # 0, 2, 4, 6 s: two of them count
    assert h.e.state == E.ARMED_AWAY
    h.see("living", 6)
    assert h.e.state == E.PENDING


def test_a_detection_that_must_last():
    own = {"living_nvr": {"detections": 1, "on_for": 10}}
    h = House(sensors=own)
    timer = E.T_HELD_PREFIX + "binary_sensor.living_nvr"
    assert E.StartTimer(timer, 10) in h.see("living_nvr")
    h.clock.t += 3
    assert h.e.sensor_cleared("binary_sensor.living_nvr") == [E.CancelTimer(timer)]
    assert h.e.timer_fired(timer) == [] and h.e.state == E.ARMED_AWAY  # a stale timer does nothing
    h.see("living_nvr", 5)
    h.clock.t += 10
    h.e.timer_fired(timer)
    assert h.e.state == E.PENDING
    assert h.e.sensor_cleared("binary_sensor.living_nvr") == []


def test_one_countdown_per_outage_or_until_the_disarm():
    h = House()
    burst = lambda: [h.see("living", 5) for _ in range(3)]  # noqa: E731
    burst()
    h.e.timer_fired(E.T_ENTRY)
    assert h.e.state == E.TRIGGERED
    h.e.timer_fired(E.T_TRIGGER_END)
    assert h.e.state == E.ARMED_AWAY
    burst()
    assert h.e.state == E.ARMED_AWAY  # once is enough for this outage
    h.e.internet(True)
    h.cut()
    burst()
    assert h.e.state == E.PENDING
    h.e.disarm()
    h.e.arm(E.ARMED_AWAY)
    h.e.timer_fired(E.T_EXIT)
    burst()
    assert h.e.state == E.PENDING  # armed again since: the same outage counts anew
    h = House()
    h.see("living")
    h.e.contact_changed("binary_sensor.window", "off", "on")
    assert h.e.state == E.TRIGGERED  # the contacts, as ever


@pytest.mark.parametrize("mode", [E.ARMED_NIGHT, E.ARMED_HOME])
def test_nothing_new_with_people_home(mode):
    h = House(mode=mode)
    for _ in range(6):
        assert h.modes(h.see("living", 5)) == []
    assert h.e.state == mode


def test_a_visit_is_not_disturbed():
    h = House()
    h.e.visitor = True
    for _ in range(6):
        assert h.modes(h.see("living", 5)) == ["visit"]
    assert h.e.state == E.ARMED_AWAY


# ----------------------------------------------------------------------- when it is offline

def test_the_internet_working_the_model_is_asked():
    h = House(online=True)
    for i in range(3):
        assert h.modes(h.see("living", 50 if i else 0)) == ["llm"]
    h.e.internet(False)
    h.clock.t += 10  # lost, but not for lost_after yet
    assert not h.e.offline()
    assert h.e.internet(True) and not h.e.offline()


def test_a_model_down_while_the_internet_works_changes_nothing():
    h = House(online=True)
    for _ in range(4):
        h.see("living", 5)
    out = h.e.person_result("living", "llm", None, 4)
    assert h.e.state == E.ARMED_AWAY and [c.kind for c in out if isinstance(c, E.Notify)] == ["llm_unavailable"]


def test_offline_mode_off_is_as_before():
    h = House({"offline": {"enabled": False}})
    assert h.modes(h.see("living")) == ["llm"]
    for _ in range(4):
        h.see("living", 5)
    h.e.person_result("living", "llm", None, 4)
    assert h.e.state == E.ARMED_AWAY


def test_detections_made_before_the_outage_was_known_count():
    """The line is cut, then someone walks in: the checks asked meanwhile never get an answer."""
    h = House(online=True)
    h.e.internet(False)
    for _ in range(3):
        h.see("living", 5)
    assert h.e.state == E.ARMED_AWAY
    h.clock.t += 15
    h.e.timer_fired(E.T_INTERNET)
    assert h.e.state == E.PENDING


def test_a_check_left_without_an_answer_counts():
    h = House(online=True)
    h.see("living")
    h.e.internet(False)
    h.clock.t += 31
    h.e.timer_fired(E.T_INTERNET)
    h.see("living", 2)
    assert h.e.state == E.ARMED_AWAY
    h.see("living", 2)
    assert h.e.state == E.PENDING


def test_what_the_model_saw_was_nobody_does_not_count():
    h = House(online=True)
    for _ in range(2):
        h.see("living", 5)
    h.clock.t += 45
    h.e.timer_fired(E.T_RECHECK_PREFIX + "living")  # the second one, looked at too
    h.e.person_result("living", "llm", E.Verdict(False, 0.0, True, "A cat.", "f"), 4)
    assert not h.e.offline_rules.seen
    h.e.internet(False)
    h.clock.t += 31
    h.e.timer_fired(E.T_INTERNET)
    h.see("living")
    assert h.e.state == E.ARMED_AWAY


def test_known_down_at_the_start():
    h = House(online=True)
    h.e.internet_known(False)
    assert not h.e.offline()
    h.clock.t += 30
    assert h.e.offline()
    assert h.e.internet(False) == []  # its ping says it again


# ----------------------------------------------------------------------- a second link (internet.main_link)

TWO = {"internet": {"ping": "binary_sensor.online", "main_link": "binary_sensor.internet", "lost_after": 60}}


def two_links(**k):
    h = House(TWO, online=True, **k)
    h.e.internet_known(True)
    h.e.internet_known(True, other=True)
    return h


def test_the_main_link_cut_alone_is_tampering_and_the_model_is_still_asked():
    h = two_links()
    assert h.e.internet(False) == [E.StartTimer(E.T_INTERNET, 60)]
    h.clock.t += 60
    out = h.e.timer_fired(E.T_INTERNET)
    assert [c.event["event"] for c in out if isinstance(c, E.RecordEvent)] == ["internet_lost"]
    note, = [c for c in out if isinstance(c, E.Notify)]
    assert note.kind == "internet_lost" and "other link" in note.message
    assert ("tamper", {"what": "internet", "key": None, "lost": True}) in h.e.drain_events()
    h.clock.t += 600
    for i in range(4):
        assert h.modes(h.see("living", 50 if i else 0)) == ["llm"]
    snap = h.e.snapshot()
    assert not h.e.offline() and h.e.state == E.ARMED_AWAY and snap["online"] and not snap["internet_up"]
    back = h.e.internet(True)
    assert [c.event["event"] for c in back if isinstance(c, E.RecordEvent)] == ["internet_back"]


def test_the_main_link_cut_during_the_alarm_is_still_a_strong_sign():
    h = two_links()
    h.e.contact_changed("binary_sensor.window", "off", "on")
    h.e.internet(False)
    h.clock.t += 30
    h.e.timer_fired(E.T_INTERNET)
    assert h.e.strong_until > h.clock.t


def test_the_gap_of_a_switch_is_not_an_outage():
    """Both pings miss one look (30 s apart): nothing changes for the detections."""
    h = two_links()
    h.e.internet(False)
    assert h.e.internet(False, other=True) == [E.StartTimer(E.T_OFFLINE, 60)]
    h.clock.t += 30
    note, = [c for c in h.e.timer_fired(E.T_INTERNET) if isinstance(c, E.Notify)]
    assert "main internet link" in note.message and "other link" not in note.message  # not known yet
    h.clock.t += 5
    assert not h.e.offline() and h.modes(h.see("living")) == ["llm"]
    assert h.e.internet(True, other=True) == [E.CancelTimer(E.T_OFFLINE)]
    h.clock.t += 600
    assert not h.e.offline()


def test_both_links_down_is_offline_until_one_is_back():
    h = two_links()
    h.e.internet(False)
    h.clock.t += 300  # on the second link, then it goes too
    h.e.internet(False, other=True)
    for _ in range(3):
        h.see("living", 10)
    assert h.e.state == E.ARMED_AWAY
    h.clock.t += 30
    h.e.timer_fired(E.T_OFFLINE)  # what was detected just before it was known
    assert h.e.offline() and h.e.state == E.PENDING and h.e.offline_used
    h.e.internet(True, other=True)
    assert not h.e.offline() and not h.e.offline_used and not h.e.internet_up  # the main one is still cut


def test_the_second_ping_alone_failing_changes_nothing():
    h = two_links()
    assert h.e.internet(False, other=True) == []
    h.clock.t += 600
    assert not h.e.offline() and h.e.internet_up and h.modes(h.see("living")) == ["llm"]


def test_a_second_ping_that_cannot_tell_leaves_the_main_one_alone():
    h = two_links()
    h.e.internet(False)
    h.e.internet(None, other=True)
    h.clock.t += 60
    assert h.e.offline()


def test_a_second_ping_without_a_main_one():
    h = House({**TWO, "tamper": {}}, online=True)
    h.e.internet(False, other=True)
    h.e.internet(None, other=True)  # nothing else can say it is back
    h.clock.t += 60
    assert h.e.offline() and h.e.internet_up


def test_a_disarm_forgets_the_offline_timer():
    h = two_links()
    assert E.CancelTimer(E.T_OFFLINE) in h.e.disarm()
    assert E.CancelTimer(E.T_OFFLINE) not in House(online=True).e.disarm()


def test_the_second_ping_alone_failing_changes_nothing():
    h = two_links()
    assert h.e.internet(False, other=True) == []
    h.clock.t += 600
    assert not h.e.offline() and h.e.internet_up and h.modes(h.see("living")) == ["llm"]


def test_a_second_ping_that_cannot_tell_leaves_the_main_one_alone():
    h = two_links()
    h.e.internet(False)
    h.e.internet(None, other=True)
    h.clock.t += 60
    assert h.e.offline()


def test_a_second_ping_without_a_main_one():
    h = House({**TWO, "tamper": {}}, online=True)
    h.e.internet(False, other=True)
    h.e.internet(None, other=True)  # nothing else can say it is back
    h.clock.t += 60
    assert h.e.offline() and h.e.internet_up


def test_a_disarm_forgets_the_offline_timer():
    h = two_links()
    assert E.CancelTimer(E.T_OFFLINE) in h.e.disarm()
    assert E.CancelTimer(E.T_OFFLINE) not in House(online=True).e.disarm()


def test_the_second_ping_must_be_another_one():
    with pytest.raises(E.ConfigError, match="internet.main_link"):
        House({"internet": {"ping": "binary_sensor.internet", "main_link": "binary_sensor.internet"}})


# ----------------------------------------------------------------------- the countdown, the alarm

def going_off(h):
    h.e.contact_changed("binary_sensor.window", "off", "on")
    assert h.e.state == E.TRIGGERED and h.e.sirens_on
    return h


def signs(h):
    return [d for t, d in h.e.drain_events() if t == "sign"]


def test_an_alarm_set_off_by_a_contact_believes_each_person_at_once():
    h = going_off(House())
    assert h.modes(h.see("living", 60)) == ["trusted"]
    assert h.modes(h.see("bowls", 5)) == ["evidence"]
    assert h.modes(h.see("living_pir", 5)) == ["evidence"]


def test_a_cat_does_not_keep_an_alarm_the_detections_set_off_ringing():
    h = House()
    for _ in range(3):
        h.see("living", 5)
    h.e.timer_fired(E.T_ENTRY)
    assert h.e.state == E.TRIGGERED
    assert h.modes(h.see("living", 60)) == ["evidence"]
    assert h.modes(h.see("living", 5)) == ["evidence"]
    assert h.modes(h.see("living", 5)) == ["trusted"]  # a rule is met again
    assert h.modes(h.see("living", 5)) == ["evidence"]
    h.e.drain_events()
    h.e.person_result("living", "llm", None, 4)  # an answer that never came is no sign either
    assert signs(h) == []
    h.e.contact_changed("binary_sensor.window", "off", "on")
    assert h.modes(h.see("living", 60)) == ["trusted"]  # someone opened something


# ----------------------------------------------------------------------- the garden

def test_the_garden_warns_and_goes_no_further():
    h = House()
    out = h.see("garden")
    assert E.LightOn("light.floodlight") in out and h.e.garden_level == 1
    assert any(isinstance(c, E.Say) for c in out)
    for _ in range(20):  # 10 min: still there
        out = h.see("garden", 30)
        out += h.e.timer_fired(E.T_GARDEN)
        assert not any(isinstance(c, (E.GardenSiren, E.TriggerAlarm, E.CheckGarden)) for c in out)
    assert h.e.garden_level == 1 and h.e.state == E.ARMED_AWAY
    h.clock.t += 121
    h.e.timer_fired(E.T_GARDEN)
    assert h.e.garden_first is None  # nobody any more: over, without the model


def test_the_garden_s_levels_start_again_once_the_model_answers():
    h = House()
    h.see("garden")
    for _ in range(20):
        h.see("garden", 30)
    h.e.internet(True)
    out = h.e.garden_result(True)
    assert h.e.garden_level == 1 and not any(isinstance(c, E.TriggerAlarm) for c in out)
    h.clock.t += 5
    assert any(isinstance(c, E.CheckGarden) for c in h.e.timer_fired(E.T_GARDEN))


def test_the_garden_never_counts_with_the_house():
    h = House()
    for name in ("garden", "living", "garden", "living"):
        h.see(name, 5)
    assert h.e.state == E.ARMED_AWAY


# ----------------------------------------------------------------------- the configuration

@pytest.mark.parametrize("offline, sensors, match", [
    ({"rule": {"detections": 0}}, {}, "offline.rule.detections"),
    ({"rules": {}}, {}, "offline: unknown key"),
    ({"rule": {"detections": 5, "within": 20, "apart": 10}}, {}, "never fit"),
    ({"joint": {"detections": 2, "zones": 3}}, {}, "offline.joint.zones"),
    ({}, {"living": "maybe"}, r"sensors\[0\].offline.mode"),
    ({}, {"living": {"detections": 4, "within": 2}}, "living: offline"),
])
def test_refused(offline, sensors, match):
    with pytest.raises(E.ConfigError, match=match):
        House({"offline": offline}, sensors=sensors)


def test_a_mode_alone_is_shown_as_its_field_and_keeps_its_meaning():
    doc = copy.deepcopy(RAW)
    full = D.expand(doc)
    assert full["zones"]["bowls"]["sensors"][0]["offline"] == {"mode": "record"}
    assert E.parse_config(full) == E.parse_config(doc)
    assert D.load(D.render(full)) == full


def test_the_overview_says_what_each_sensor_does():
    cfg = E.parse_config(RAW)
    view = E.setup_view(cfg, {})
    said = {s["entity"].split(".")[1]: s["offline"] for z in view["zones"] for s in z["sensors"]}
    assert said["living"] == {"mode": "rule", "detections": 3, "within": 45, "on_for": 0, "joint": True, "garden": False}
    assert said["bowls"]["mode"] == said["living_pir"]["mode"] == "record"
    assert said["garden"]["detections"] == 1 and said["garden"]["garden"] and not said["garden"]["joint"]
    raw = copy.deepcopy(RAW)
    del raw["internet"]
    view = E.setup_view(E.parse_config(raw), {})
    assert view["house"]["offline"] is None and view["zones"][0]["sensors"][0]["offline"] is None


@pytest.mark.parametrize("shown, saved", [
    (None, None), ({}, {}), ({"detections": 2, "within": 30}, {"detections": 2, "within": 30}), ({"mode": "record"}, {"mode": "record"}),
])
def test_the_settings_form_saves_a_sensor_s_offline(shown, saved):
    """As the panel sends it: every field of the sensor, the empty ones null."""
    doc = D.expand(copy.deepcopy(RAW))
    node = D.node_at("zones")
    zones = D.form_value(node, doc["zones"])
    keys = ("mode", "detections", "within", "on_for", "apart", "joint")
    zones["living"]["sensors"][0]["offline"] = None if shown is None else {**dict.fromkeys(keys), **shown}
    new = D.with_changes(doc, {"zones": D.from_form(node, zones)})
    sensor = new["zones"]["living"]["sensors"][0]
    assert sensor.get("offline") == saved and ("offline" in sensor) is (saved is not None)
    assert E.parse_config(new).offline == E.parse_config(RAW).offline
    assert new["zones"]["bowls"]["sensors"][0]["offline"] == {"mode": "record"}  # untouched


# ----------------------------------------------------------------------- the connection's details (internet.status)

def test_the_connections_details_reach_the_panel_and_decide_nothing():
    raw = copy.deepcopy(RAW)
    raw["internet"]["status"] = "sensor.internet_status"
    cfg = E.parse_config(raw)
    assert cfg.internet.pings == E.parse_config(RAW).internet.pings == ("binary_sensor.internet",)
    keys = ("engine", "test_mode", "house_privacy", "quiet", "drill", "hazards", "summary", "alarm", "person", "last_check", "capture",
            "llm_stats", "uploads", "storage", "drive")
    run = dict.fromkeys(keys) | {"images": {}, "presence": (), "captures": {}, "timelines": {}, "private_rooms": ()}

    def shown(c):
        return panel_state(c, lambda e: {"entity": e, "state": "Fibre OK"}, lambda e: None, SessionManager(), run, {}, 1000.0)["internet_status"]
    assert shown(cfg) == {"entity": "sensor.internet_status", "state": "Fibre OK"}
    assert shown(E.parse_config(RAW)) is None
    raw["internet"]["status"] = "binary_sensor.internet"
    with pytest.raises(E.ConfigError, match="internet.status"):
        E.parse_config(raw)
