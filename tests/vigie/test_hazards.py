"""Fire, leaks and the house's own hazards: core/hazards.py and their configuration."""

import copy
import json

import pytest
from vigie_core.commands import ChatPost, HazardRecord, HazardSirens, Notify, Operate, RecordEvent, Say, StartTimer
from vigie_core.config import ConfigError, parse_config
from vigie_core.hazards import FLAP, LOST_AFTER, Hazards, hazard_situation

SMOKE, LEAK, BATH, CELLAR = (f"binary_sensor.{x}" for x in ("smoke", "leak", "bath", "cellar"))
MAINS = "switch.water_main"
BASE = {
    "access": [{"name": "A", "type": "resident", "code": "123456"}],
    "notify": {"targets": ["notify.mobile_app_a"]},
    "tts": {"entity": "tts.x"},
    "entry": {"zone": "kitchen"},
    "zones": {
        "kitchen": {"contacts": [{"entity": "binary_sensor.door", "name": "Door", "main": True}],
                    "speakers": ["media_player.kitchen"], "sirens": ["siren.kitchen"],
                    "detectors": [{"entity": SMOKE, "hazard": "fire"}, {"entity": LEAK, "hazard": "leak", "name": "Sink"},
                                  {"entity": BATH, "hazard": "leak", "name": "Bath"}]},
        "cellar": {"detectors": [{"entity": CELLAR, "hazard": "leak"}]},  # a zone needs no camera
    },
}
WHATSAPP = {"url": "http://waha:3000", "api_key": "k", "webhook_id": "w", "hmac_key": "h", "alert_chats": ["1@g.us"]}


def conf(hazards=None, **top):
    raw = copy.deepcopy(BASE)
    raw.update(top)
    if hazards is not None:
        raw["hazards"] = hazards
    return raw


class House:
    """A Hazards on a fake clock, its timer fired as Home Assistant would."""

    def __init__(self, hazards=None, situation="home", start=1_000_000.0, **top):
        self.now, self.situation, self.states, self.log, self.timers = start, situation, {}, [], {}
        self.cfg = parse_config(conf(hazards, **top))
        self.h = self.make()

    def make(self):
        return Hazards(self.cfg, lambda: self.situation, self.states.get, lambda: self.now)

    def run(self, cmds):
        for c in cmds:
            self.timers.pop(getattr(c, "name", None), None)
            if isinstance(c, StartTimer):
                self.timers[c.name] = self.now + c.seconds
            else:
                self.log.append((round(self.now - 1_000_000.0), c))

    def set(self, entity, state):
        self.run(self.h.detector(entity, state))

    def wait(self, seconds):
        end = self.now + seconds
        while self.timers and min(self.timers.values()) <= end:
            name = min(self.timers, key=self.timers.__getitem__)
            self.now = self.timers.pop(name)
            self.run(self.h.timer_fired(name))
        self.now = end

    def times(self, cls, **attrs):
        return [t for t, c in self.log if isinstance(c, cls) and all(getattr(c, k) == v for k, v in attrs.items())]


# ---- the configuration
def test_defaults():
    cfg = parse_config(conf())
    fire, leak = cfg.hazards["fire"], cfg.hazards["leak"]
    assert (fire.warn("night").voice.after, fire.warn("away").sirens.after) == (0, 0)
    assert (leak.warn("home").voice.after, leak.warn("home").sirens.after, leak.warn("home").sirens.duration) == (60, 600, 600)
    assert (fire.level, leak.level) == ("alarm", "important")
    assert cfg.detectors()[SMOKE].name == "Kitchen"  # the zone's


def test_a_situation_of_its_own_starts_from_nothing():
    leak = parse_config(conf({"leak": {"warn_night": {"voice": {"after": 120}}, "warn_away": {}}})).hazards["leak"]
    assert leak.warn("night").voice.after == 120 and leak.warn("night").sirens is None
    assert leak.warn("away").voice is None and leak.warn("away").sirens is None
    assert leak.warn("home") is leak.warn_default and leak.warn_default.sirens.after == 600


def test_an_own_hazard():
    raw = conf({"small_leak": {"name": "Small leak", "warn_default": {}}})
    raw["zones"]["cellar"]["detectors"][0]["hazard"] = "small_leak"
    assert parse_config(raw).hazards["small_leak"].notify[0].to == ("phones",)


@pytest.mark.parametrize("hazards, error", [
    ({"gas": {"warn_default": {}}}, "gas.name"),
    ({"gas": {"name": "Gas"}}, "gas.warn_default"),
    ({"Gas": {"name": "Gas", "warn_default": {}}}, "lowercase"),
    ({"leak": {"warn": {}}}, "unknown key"),
    ({"leak": {"warn_default": {"voice": {"every": 5}}}}, "at least 15"),
    ({"leak": {"notify": []}}, "at least one"),
    ({"leak": {"notify": [{"to": "phones"}]}}, "a list"),
    ({"leak": {"notify": [{"to": ["phones"], "when": ["always"]}]}}, "unknown always"),
    ({"leak": {"notify": [{"to": ["groups"]}]}}, "alert_chats"),
    ({"leak": {"notify": [{"to": ["1@c.us"]}]}}, "needs whatsapp"),
    ({"leak": {"shut_off": [{"entity": "lock.door"}]}}, "lock.door"),
    ({"leak": {"shut_off": [{"entity": "valve.a", "to": "off"}]}}, "closed or open"),
    ({"leak": {"shut_off": [{"entity": MAINS}, {"entity": MAINS}]}}, "twice"),
])
def test_refused(hazards, error):
    with pytest.raises(ConfigError, match=error):
        parse_config(conf(hazards))


def test_a_detector_of_an_unknown_hazard_is_refused():
    raw = conf()
    raw["zones"]["cellar"]["detectors"][0]["hazard"] = "gas"
    with pytest.raises(ConfigError, match="unknown hazard 'gas'"):
        parse_config(raw)


def test_who_gets_it_is_set_in_the_hazard_only():
    with pytest.raises(ConfigError, match=r"hazards\.<key>\.notify"):
        parse_config(conf(notifications={"hazard": {"level": "low"}}))


def test_shut_off_states():
    shut = parse_config(conf({"leak": {"shut_off": [{"entity": MAINS}, {"entity": "valve.a"}, {"entity": "switch.pump", "to": True}]}})).hazards["leak"].shut_off
    assert [x.to for x in shut] == ["off", "closed", "on"]


# ---- the situation
@pytest.mark.parametrize("state, mode, visitor, residents, expected", [
    ("disarmed", None, False, None, "home"), ("disarmed", None, False, "home", "home"),
    ("disarmed", None, False, "not_home", "away"), ("disarmed", None, False, "unavailable", "home"),
    ("arming", "armed_away", False, "home", "home"), ("armed_away", "armed_away", False, "not_home", "away"),
    ("armed_away", "armed_away", True, "not_home", "home"), ("armed_night", "armed_night", False, "home", "night"),
    ("triggered", "armed_night", False, "home", "night"), ("armed_home", "armed_home", False, "home", "home"),
    ("armed_vacation", "armed_vacation", False, None, "away"), ("triggered", None, False, "home", "home"),
])
def test_situation(state, mode, visitor, residents, expected):
    assert hazard_situation(state, mode, visitor, residents) == expected


# ---- a fire
def test_fire_sirens_first_then_they_alternate_with_the_message():
    house = House()
    house.set(SMOKE, "on")
    assert house.times(HazardSirens, on=True) == [0]
    assert house.times(Notify, kind="hazard") == [0]
    house.wait(200)
    said = house.times(Say)
    assert said[0] == 10 and {b - a for a, b in zip(said, said[1:])} == {45}
    assert house.times(HazardSirens, on=False)[:len(said)] == said  # they pause for each message
    assert all(3 < on - t < 15 for t, on in zip(said, house.times(HazardSirens, on=True)[1:]))
    order = [type(c).__name__ for t, c in house.log if t == said[1] and isinstance(c, (HazardSirens, Say))]
    assert order == ["HazardSirens", "Say"]


def test_seen_stops_the_sound_not_the_recording():
    house = House()
    house.set(SMOKE, "on")
    house.wait(60)
    house.run(house.h.seen("Alex"))
    assert not house.h.sirens_on and house.h.warning() == []
    n = len(house.times(Say))
    house.wait(600)
    assert len(house.times(Say)) == n and house.h.record
    house.wait(1300)
    assert house.h.record is None and house.times(HazardRecord, folder=None) == [1800]
    assert [e for e, _ in house.h.events] == ["hazard", "hazard_seen", "hazard_over"]


def test_clear_stops_the_sound_and_flapping_brings_it_back_without_telling_again():
    house = House()
    house.set(SMOKE, "on")
    house.wait(20)
    house.set(SMOKE, "off")
    assert not house.h.sirens_on
    house.wait(FLAP - 1)
    house.set(SMOKE, "on")
    assert house.h.warning() == ["fire"] and house.times(Notify, kind="hazard") == [0]
    house.set(SMOKE, "off")
    house.wait(FLAP + 1)
    house.set(SMOKE, "on")
    assert len(house.times(Notify, kind="hazard")) == 2


def test_seen_then_gone_off_again_later_warns_again():
    house = House()
    house.set(SMOKE, "on")
    house.run(house.h.seen())
    house.set(SMOKE, "off")
    house.wait(300)
    house.set(SMOKE, "on")
    assert house.h.sirens_on and house.times(HazardRecord) == [0]  # the same recording


def test_nobody_sees_it_the_phones_are_told_once_more():
    house = House()
    house.set(SMOKE, "on")
    house.wait(4000)
    assert house.times(Notify, kind="hazard_unseen") == [1800]
    assert not house.h.sirens_on and house.h.record is None  # one still on doesn't record for ever
    assert house.h.detector(SMOKE, "on") == []


def test_continuous_sirens_are_refreshed():
    house = House({"fire": {"warn_default": {"sirens": {}}}})
    house.set(SMOKE, "on")
    house.wait(1000)
    assert not house.times(Say) and house.times(HazardSirens, on=False) == []
    assert house.times(HazardSirens, on=True) == [0, 240, 480, 720, 960]


def test_said_once():
    house = House({"fire": {"warn_default": {"voice": {"every": 0}, "sirens": {}}}})
    house.set(SMOKE, "on")
    house.wait(200)
    assert house.times(Say) == [10] and house.h.sirens_on


# ---- a leak
def test_leak_told_then_said_then_sirens():
    house = House()
    house.set(LEAK, "on")
    house.wait(1500)
    assert house.times(Notify, kind="hazard") == [0]
    assert house.times(Say)[0] == 60 and 600 <= house.times(HazardSirens, on=True)[0] <= 610
    assert max(house.times(HazardSirens, on=True)) < 1200 and not house.h.sirens_on


def test_a_spreading_leak_never_quietens_the_warning():
    house = House()
    house.set(LEAK, "on")
    house.wait(500)
    house.set(BATH, "on")  # before the sirens: they come as if it was alone
    assert house.times(Notify, kind="hazard") == [0, 500] and house.times(Say)[-1] == 500
    house.wait(150)
    assert 600 <= house.times(HazardSirens, on=True)[0] <= 610
    if not house.h.sirens_on:
        house.wait(10)
    n = len(house.log)
    house.set(CELLAR, "on")  # while they sound: a pause for the message, no more
    house.wait(12)
    assert house.h.sirens_on and [c.text for _, c in house.log[n:] if isinstance(c, Say)] == ["Water leak detected: Cellar."]
    house.wait(500)  # past the first one's sirens: the others'
    ons = house.times(HazardSirens, on=True)
    assert max(b - a for a, b in zip(ons, ons[1:])) <= 50 and ons[-1] > 1130
    house.wait(4000)
    assert house.times(HazardRecord, folder=None) and house.h.record is None


def test_another_leak_once_seen_starts_from_the_beginning():
    house = House()
    house.set(LEAK, "on")
    house.wait(650)
    house.run(house.h.seen())
    house.set(BATH, "on")
    assert not house.h.sirens_on
    said = len(house.times(Say))
    house.wait(59)
    assert len(house.times(Say)) == said
    house.wait(2)
    assert len(house.times(Say)) == said + 1


def test_several_detectors_are_said_in_turn_with_the_messages_that_are_ready():
    house = House()
    for e in (LEAK, BATH, CELLAR):
        house.set(e, "on")
    house.wait(200)
    said = [c.text for _, c in house.log if isinstance(c, Say)]
    assert [x.split(": ")[1] for x in said[:4]] == ["Cellar.", "Bath.", "Sink.", "Cellar."]
    assert set(said) <= set(house.cfg.hazard_messages())
    assert [c for _, c in house.log if isinstance(c, Notify)][-1].title.endswith("Sink, Bath, Cellar")


def test_said_once_names_each_detector():
    house = House({"fire": {}, "leak": {"warn_default": {"voice": {"after": 60, "every": 0}}}})
    house.set(LEAK, "on")
    house.set(BATH, "on")
    house.wait(300)
    assert [c.text for _, c in house.log if isinstance(c, Say)] == ["Water leak detected: Bath.", "Water leak detected: Sink."]


def test_a_store_of_before_the_detections_list():
    house = House()
    house.set(SMOKE, "on")
    saved = json.loads(json.dumps(house.h.dump()))
    for r in saved["runs"]:
        del r["detected"], r["turn"]
    h = house.make()
    h.restore(saved)
    assert h.runs["fire"].detected == [h.runs["fire"].started]


def test_the_situation_is_the_one_at_the_detection():
    house = House({"leak": {"warn_away": {}}}, situation="away")
    house.set(LEAK, "on")
    house.situation = "home"
    house.wait(1000)
    assert not house.times(Say) and not house.times(HazardSirens)
    house.set(BATH, "on")  # another detector: looked at again
    house.wait(61)
    assert house.times(Say) and [c.message for _, c in house.log if isinstance(c, Notify)]


def test_a_fire_during_a_leak_shares_the_loop():
    house = House()
    house.set(LEAK, "on")
    house.wait(100)
    house.set(SMOKE, "on")
    house.wait(100)
    last = max(house.times(Say))
    texts = {c.text for t, c in house.log if isinstance(c, Say) and t == last}
    assert len(texts) == 2 and house.times(HazardRecord) == [0]


# ---- who is told
def test_notify_entries():
    house = House({"leak": {"notify": [{"to": ["phones"], "level": "low"}, {"to": ["groups"], "when": ["away"], "after": 300},
                                       {"to": ["2@c.us", "notify.b"], "when": ["home"]}]}}, whatsapp=WHATSAPP)
    house.set(LEAK, "on")
    house.wait(400)
    phones = [(c.targets, c.data["level"]) for _, c in house.log if isinstance(c, Notify)]
    assert phones == [(("notify.mobile_app_a",), "low"), (("notify.b",), "important")]
    assert [(t, c.chats) for t, c in house.log if isinstance(c, ChatPost)] == [(30, ("2@c.us",))]


def test_seen_in_time_nobody_else_is_told():
    house = House({"fire": {"notify": [{"to": ["phones"]}, {"to": ["groups"], "after": 60}]}}, whatsapp=WHATSAPP)
    house.set(SMOKE, "on")
    house.wait(30)
    house.run(house.h.seen())
    house.wait(100)
    assert not house.times(ChatPost)


# ---- shut off
def test_shut_off_tries_again_then_says_so():
    house = House({"leak": {"shut_off": [{"entity": MAINS, "tries": 3, "retry_every": 10}, {"entity": "valve.a"}]}})
    house.states |= {MAINS: "on", "valve.a": "open"}
    house.set(LEAK, "on")
    house.states["valve.a"] = "closed"
    house.run(house.h.step())  # its state changed
    house.wait(100)
    assert house.times(Operate, entity=MAINS) == [0, 10, 20] and house.times(Operate, entity="valve.a") == [0]
    assert house.times(Notify, kind="shut_off_failed") == [30]
    assert [(d["entity"], d["done"]) for e, d in house.h.events if e == "hazard_shut_off"] == [("valve.a", True), (MAINS, False)]


def test_shut_off_goes_on_once_seen():
    house = House({"leak": {"shut_off": [{"entity": MAINS}]}})
    house.set(LEAK, "on")
    house.run(house.h.seen())
    house.wait(20)
    assert len(house.times(Operate)) == 2


# ---- the detectors' states
def test_unavailable_then_on_counts_and_back_on_doesnt():
    house = House()
    house.set(SMOKE, "unavailable")
    house.set(SMOKE, "on")
    assert house.h.record
    house.run(house.h.seen())
    house.set(SMOKE, "unavailable")
    house.set(SMOKE, "on")  # it was on before: nothing new
    assert not house.h.sirens_on


def test_a_lost_detector_is_told_once():
    house = House()
    house.set(SMOKE, "unavailable")
    house.wait(LOST_AFTER / 2)
    house.set(LEAK, "unavailable")
    house.wait(LOST_AFTER * 3)
    assert house.times(Notify, kind="detector_lost") == [LOST_AFTER, LOST_AFTER * 1.5]
    house.set(SMOKE, "off")
    house.set(SMOKE, "unavailable")
    house.wait(LOST_AFTER)
    assert len(house.times(Notify, kind="detector_lost")) == 3


# ---- a restart
def test_a_restart_carries_on():
    house = House({"leak": {"shut_off": [{"entity": MAINS}]}})
    house.set(SMOKE, "on")
    house.wait(100)
    saved, record = json.loads(json.dumps(house.h.dump())), house.h.record
    house.h, house.timers, house.log = house.make(), {}, []
    house.now += 30
    house.h.restore(saved)
    house.set(SMOKE, "on")
    house.run(house.h.resume())
    house.wait(60)
    assert house.h.record == record and house.times(HazardSirens, on=True) and house.times(Say)
    assert not house.times(Notify)  # already told
    house.wait(3600)
    assert house.h.record is None


def test_a_restart_once_seen_is_silent():
    house = House()
    house.set(SMOKE, "on")
    house.run(house.h.seen())
    saved = house.h.dump()
    house.h, house.log = house.make(), []
    house.h.restore(saved)
    house.set(SMOKE, "on")
    house.run(house.h.resume())
    assert not house.times(HazardSirens) and house.times(HazardRecord)


def test_went_off_while_stopped():
    house = House()
    house.h.restore({"known": {SMOKE: "off"}})
    house.set(SMOKE, "on")
    assert house.h.record


@pytest.mark.parametrize("saved", [None, [], {"record": "x"}, {"record": "x", "runs": [{"a": 1}], "shuts": []},
                                   {"record": "x", "started": 1, "shuts": [], "runs": [{"hazard": "gone", "started": 1, "first": 1,
                                                                                         "situation": "home", "entities": ["x.y"]}]}])
def test_an_unreadable_store_is_a_fresh_start(saved):
    house = House()
    house.h.restore(saved)
    assert house.h.resume() == [] and house.h.runs == {}


def test_the_journal():
    house = House()
    house.set(SMOKE, "on")
    house.run(house.h.seen("Alex"))
    house.set(SMOKE, "off")
    assert [c.event["milestone"] for _, c in house.log if isinstance(c, RecordEvent)] == ["detected", "seen", "cleared"]


def test_a_lost_detector_is_told_again_after_a_restart():
    house = House()
    house.h.restore({"known": {SMOKE: "off"}, "lost": [SMOKE]})
    house.set(SMOKE, "off")
    assert not house.h.lost
    house.set(SMOKE, "unavailable")
    house.wait(LOST_AFTER)
    assert house.times(Notify, kind="detector_lost") == [LOST_AFTER]


def test_the_messages_ready_without_internet_are_those_said():
    raw = conf({"gas": {"name": "Gas", "warn_default": {"voice": {}}}, "leak": {"warn_default": {}}})
    raw["zones"]["cellar"]["detectors"][0]["hazard"] = "gas"
    ready = parse_config(raw).hazard_messages()
    assert ready == ["Warning, smoke detected: Kitchen.", "Warning, Gas: Cellar."]  # the leak is never said
    house = House()
    house.set(SMOKE, "on")
    house.wait(11)
    assert {c.text for _, c in house.log if isinstance(c, Say)} <= set(house.cfg.hazard_messages())


# ---- its journal session, its pictures, its page in Drive
def _session(ended=2000.0):
    from vigie_core.sessions import SessionManager

    s = SessionManager(clock=lambda: 1000.0)
    s.on_alarm_state("disarmed", "armed_away", {"arm_mode": "armed_away"}, now=500.0)
    hazard = s.open_hazard("hazard_20261225_120000", now=1000.0)
    for t, m, kw in ((1000.0, "detected", {"label": "Sink", "room": "kitchen"}), (1010.0, "shut_off_failed", {"shut": MAINS, "to": "off", "tries": 5}),
                     (1020.0, "seen", {"by": "Alex"})):
        s.record_event({"t": t, "kind": "hazard", "milestone": m, "hazard": "leak", "name": "Water leak", **kw}, session_id=hazard["id"])
    s.close_hazard(ended)
    return s, hazard


def test_its_session_stands_beside_the_arm_session():
    s, hazard = _session()
    assert s.active["mode"] == "armed_away" and s.last is s.active
    s.record_event({"kind": "contact", "entity": "x"})
    assert len(hazard["events"]) == 3  # the arm session's own events stay with it
    s.on_alarm_state("armed_away", "disarmed", {}, now=3000.0)
    assert s.active is None and hazard["ended"] == 2000.0
    card = next(x for x in s.summaries() if x.get("kind") == "hazard")
    assert (card["labels"], card["seen"], card["failed"], card["incidents"]) == (["Sink"], True, [MAINS], [])


def test_its_pictures_are_kept_as_an_incidents():
    from datetime import timezone

    from vigie_core.config import Retention
    from vigie_core.retention import capture_deletions, drive_folder_expired
    from vigie_core.sessions import incident_spans

    day, rules = 86400, Retention()
    _, hazard = _session()
    (span,) = incident_spans(hazard)
    assert span["kind"] == "hazard"
    now = 1000 + rules.thin_until + 10 * day
    images = [(1500 * 1000, False), (9000 * 1000, False)]
    assert capture_deletions(images, now, rules, set(), [(span["t0"], span["t1"])]) == [9000 * 1000]
    start = 1798200000.0  # 2026-12-25
    expired = [drive_folder_expired("hazard_20261225_120000", start + d * day, rules, timezone.utc) for d in (20, 60)]
    assert expired == [False, True]


def test_its_report():
    from vigie_core.report import build_report, folder_start, pick_session

    s, hazard = _session()
    folder = hazard["record"]
    assert pick_session(list(s.sessions), 1500.0, folder) is hazard and pick_session(list(s.sessions), 1500.0) is s.active
    page = build_report(folder=folder, t0=folder_start(folder), session=hazard, events=hazard["events"], captures=None, updated=1.0,
                        running=False, image_since=0, names={"kitchen": "Kitchen"}).html
    assert "Arm session" not in page and "Water leak</b> · Sink" in page and "Kitchen" in page
    assert "seen by Alex" in page and f"{MAINS} did not go off" in page


def test_the_panel_knows_a_detector_is_on():
    from vigie_core.panel_state import panel_state
    from vigie_core.sessions import SessionManager

    raw = conf()
    raw["zones"]["cellar"]["hide_empty"] = True
    cfg = parse_config(raw)
    run = {k: None for k in ("engine", "sounds_on", "camera_loud", "house_privacy", "quiet", "drill", "hazards", "summary", "alarm", "person", "last_check",
                             "capture", "llm_stats", "uploads", "storage", "drive")} | {"images": {}, "presence": (), "captures": {}, "timelines": {},
                                                                                       "private_rooms": ()}
    states = {CELLAR: {"entity": CELLAR, "state": "on"}}
    out = panel_state(cfg, lambda e: states.get(e), lambda e: None, SessionManager(), run, {}, 1000.0)
    assert {z["room"]: z["detecting"] for z in out["zones"]} == {"kitchen": False, "cellar": True}
    by = {z["room"]: [(d["hazard"], d.get("state")) for d in z["detectors"]] for z in out["zones"]}
    assert by["cellar"] == [("leak", "on")]
    assert {z["key"]: z["hide_empty"] for z in out["zone_info"]} == {"kitchen": False, "cellar": True}


def test_the_hazards_on_now_for_the_panel():
    h = House()
    assert h.h.now() == []
    h.set(LEAK, "on")
    assert h.h.now() == [{"key": "leak", "name": "Water leak", "labels": ["Sink"], "warning": True}]
    h.run(h.h.seen("A"))
    assert [(x["key"], x["warning"]) for x in h.h.now()] == [("leak", False)]
    h.set(LEAK, "off")
    assert h.h.now() == []
