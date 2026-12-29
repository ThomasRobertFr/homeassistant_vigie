"""An update never stops an alarm that was running: what a public release accepted still starts, with a warning.

What a save now refuses and 2.0.0 accepted is in TOLERATED: each is refused in a save, and at a start only named, the
alarm running as it did (core/tolerance.py). A setting renamed or checked more strictly since the last release needs its
line here and in docs/upgrading.md."""

import copy
import json
from pathlib import Path

import pytest

import vigie_core as E  # noqa: E402 - loaded by conftest.py
from test_engine import RAW, WINDOW
from vigie_core import document as D
from vigie_core.messages import deprecated
from vigie_core.tolerance import stricter

RELEASES = Path(__file__).parent / "releases"  # each file was accepted by the release it is named after


def raw_with(change=None, **top):
    raw = {**copy.deepcopy(RAW), **top}
    if change:
        change(raw)
    return raw


def start(raw):
    """(Config, warnings) as a start reads the configuration."""
    warnings = []
    return E.parse_config(raw, warnings), warnings


def zone(key, **z):
    return lambda r: r["zones"].update({key: z})


# --------------------------------------------------------------------------- a whole configuration of each release

SECRETS = {"google_alarm_pin": "5349", "unquoted_code": 5349, "alarm_code": "1234", "alarm_code_partner": "5678", "alarm_code_cleaner": "2468", "gemini_api_key": "k", "frigate_password": "f"}
EXPECTED = {  # the settings a start names, in order: the old forms, then what a save refuses
    "1.0.0": ["messages.last60", "messages.last30", "alarm.codes", "google_assistant", "sounds.alarm.speaker.loud", "person_check.stuck_reset_after",
              "zones.living_room.sensors[0].stuck_reload", "zones.living_room.camera.privacy.normal_when", "zones.hall_2.camera.privacy.drive",
              "zones.entrée.camera.privacy", "night.sirens_for",
              "access[0].code", "access[1].code", "zones.living_room.contacts[0].main", "zones.living_room.camera.capture", "zones.hall_2.sirens",
              "zones.entrée", "garden", "messages.welcome.text", "messages.night_door.text", "messages.test", "gemini and openai", "lights.exclude", "lights.ignore_automations", "whatsapp"],
    "2.0.0": ["entry.warnings", "alarm.codes", "zones.2.sensors[0].stuck_reload", "night.sirens_for", "triggered.siren_refresh",
              "access[0].code", "zones.2", "garden", "messages.welcome.text", "notifications.triggered.message", "notify.critical", "gemini",
              "lights.exclude", "whatsapp"],
    "2.0.0-cameras": ["messages.last60", "alarm.codes", "sounds.alarm.speaker.quiet", "person_check.stuck_reset_after", "zones.living_room.camera.privacy.normal_when",
                      "zones.bedroom.camera.privacy.normal_when", "zones.hall_2.camera.privacy.drive", "zones.entrée.camera.privacy",
                      "access[0].code", "zones.living_room.camera.capture", "zones.hall_2.sirens", "zones.entrée",
                      "messages.entry_warning.text", "gemini and openai", "lights.exclude", "lights.ignore_automations"],
    "example": ["entry.warnings", "alarm.codes", "arming.residents", "zones.living_room.sensors[0].check"],
}


def release(name):
    """(its document, converted; its warnings; its Config), as a start reads its Store."""
    saved = D.load((RELEASES / f"{name}.yaml").read_text())
    doc, warnings = D.current(saved), deprecated(saved)
    return doc, warnings, E.parse_config(D.resolve(doc, SECRETS.__getitem__), warnings)


@pytest.mark.parametrize("name", EXPECTED)
def test_a_configuration_of_each_release_starts_with_its_warnings(name):
    doc, warnings, cfg = release(name)
    assert [w.split(":")[0] for w in warnings] == EXPECTED[name]
    assert "5349" not in str(warnings)
    assert E.CodeCheck(cfg.access).check("1234" if name == "example" else "5349").name == "Me"
    eng = E.Engine(cfg)
    assert eng.arm(E.ARMED_AWAY)
    if name == "example":  # old forms only: a save writes the new ones
        E.parse_config(D.resolve(doc, SECRETS.__getitem__))
        assert deprecated(doc) == []
    else:
        with pytest.raises(E.ConfigError, match=r"access\[0\]\.code: put the code in quotes"):
            E.parse_config(D.resolve(doc, SECRETS.__getitem__))


def test_a_release_s_settings_mean_what_they_did():
    _, _, cfg = release("1.0.0")
    assert [cfg.timing_message("entry_warning", t, t.before) for t in cfg.spoken("entry_warning").before] == ["One minute.", "Thirty seconds."]
    priv = {p.key: p for p in cfg.privacy}
    assert priv["living_room"].auto and "home_and_night" not in priv["living_room"].watch_during
    assert not priv["hall_2"].auto and "disarmed" in priv["entrée"].watch_during
    assert {s.entity for s in cfg.sirens.values()} == {"siren.hall", "siren.stairs", "siren.landing"}
    assert cfg.main_doors and cfg.capture.rooms == ("living_room", "hall_2", "entrée") and not cfg.llm
    assert (cfg.sounds.alarm.speaker or {})["loud"] == E.SOUNDS_URL + "/alarm_loud.wav"
    assert cfg.message("test") == "1" and cfg.message("night_door", label="Window") == "Window open."
    # {label} was accepted in every message and failed when said: the countdown now has its words
    assert cfg.message("welcome", seconds_left=60) == E.DEFAULT_MESSAGES["en"]["welcome"].format(seconds_left=60)
    _, _, cfg = release("2.0.0-cameras")
    assert cfg.vision.provider == "openai" and "home_and_night" in {p.key: p for p in cfg.privacy}["bedroom"].watch_during


def test_what_2_1_0_brought_means_the_same():
    doc, warnings, cfg = release("2.1.0")
    assert [w.split(":")[0] for w in warnings] == ["alarm.codes", "alarm.entry_night", "notifications.contacts_back",
                                                   "zones.living_room.camera.privacy.watch_during"] and E.parse_config(D.resolve(doc, SECRETS.__getitem__)) == cfg
    cam, [priv] = cfg.cameras["living_room"], cfg.privacy
    assert (cfg.alarm.entry_home_and_night, cfg.alarm.entry_no_door) == (45, 30)
    assert (cam.host, cam.signal, cam.separate_queues, cam.live) == ("10.0.0.2", "sensor.living_room_signal", True, "hd")
    assert cfg.capture_pace("living_room") == (5, 20)
    assert (priv.watch_during, priv.auto) == (("away", "vacation"), False)
    f = cam.frigate
    assert (f.camera, f.copy, f.before, f.max, f.pause_in_privacy, f.events) == ("living", False, 30, 600, False, True)
    assert cfg.message("no_door", seconds_left=30) == "Leave. 30 seconds."
    assert not cfg.notifying("contacts_lost") and cfg.notifying("home_during_alarm")


def test_what_2_2_0_brought_means_the_same():
    doc, warnings, cfg = release("2.2.0")
    assert [w.split(":")[0] for w in warnings] == ["alarm.codes", "notifications.drive_back"] and E.parse_config(D.resolve(doc, SECRETS.__getitem__)) == cfg
    assert cfg.cameras["living_room"].frigate.files == "/media/nvr/recordings"
    assert cfg.notifying("drive_failed")


def test_what_2_3_0_brought_is_accepted_as_it_is():
    doc, warnings, cfg = release("2.3.0")
    assert [w.split(":")[0] for w in warnings] == ["alarm.codes"] and E.parse_config(D.resolve(doc, SECRETS.__getitem__)) == cfg
    cam, leak, gas = cfg.cameras["living_room"], cfg.hazards["leak"], cfg.hazards["gas"]
    assert cfg.alarm.exit["armed_home"] == 15 and (cam.fallback, cam.frozen) == ("camera.living_room_own", True)
    assert cfg.message("home_door", label="Window") == "Window open." and cfg.hazard_text(leak, "Boiler") == "Water, Boiler."
    assert not cfg.notifying("camera_blind") and not cfg.notifying("detector_lost") and cfg.notifying("frigate_down")
    assert cfg.zones["cellar"].hide_empty and {d.hazard: d.name for d in cfg.detectors().values()} == {"leak": "Boiler", "gas": "Cellar"}
    night = leak.warn("night")
    assert (night.voice.after, night.voice.duration, night.voice.every, night.sirens) == (120, 600, 60, None)
    assert leak.warn("away").voice is None and leak.warn("home").sirens.after == 600 and gas.warn("home").sirens.duration == 60
    assert [(n.to, n.when, n.after, n.level) for n in leak.notify] == [(("phones",), ("home", "night"), 5, "alarm"), (("notify.neighbour",), ("away",), None, None)]
    [shut] = leak.shut_off
    assert (shut.entity, shut.to, shut.tries, shut.retry_every, leak.record_for) == ("valve.mains", "closed", 3, 20, 900)


def test_what_2_4_0_brought_means_the_same():
    doc, warnings, cfg = release("2.4.0")
    assert [w.split(":")[0] for w in warnings] == [
        "alarm.codes", "tamper.internet_ping", "offline.ping", "tamper.internet_lost_after", "offline.after", "zones.living_room.sensors[0].check",
        "zones.living_room.sensors[1].check", "zones.cat_corner.sensors[0].check"] and E.parse_config(D.resolve(doc, SECRETS.__getitem__)) == cfg
    off, (own, trust) = cfg.offline, cfg.zones["living_room"].sensors
    assert cfg.notify.without_panel == ("notify.mobile_app_partner",) and not cfg.notifying("internet_recap")
    assert (cfg.internet.main_link, cfg.internet.ping, cfg.internet.lost_after) == ("binary_sensor.main_link", "binary_sensor.internet", 30)
    assert (off.rule.detections, off.rule.within, off.rule.on_for, off.rule.apart) == (4, 60, 2, 5)
    assert (off.joint.enabled, off.joint.detections, off.joint.within, off.joint.zones) == (False, 5, 80, 2)
    assert (own.offline.mode, own.offline.detections, own.offline.within, own.offline.joint) == ("rule", 2, 30, False)
    assert trust.offline.mode == "trust" and cfg.zones["cat_corner"].sensors[0].offline.mode == "record"
    living, corner = cfg.cameras["living_room"], cfg.cameras["cat_corner"]
    assert (living.recordings_reindex, living.recordings_events) == (True, "person")
    assert (corner.recordings_reindex, corner.recordings_events) == (False, "")


def test_what_2_5_0_brought_is_accepted_as_it_is():
    doc, warnings, cfg = release("2.5.0")
    assert warnings == [] and E.parse_config(D.resolve(doc, SECRETS.__getitem__)) == cfg
    me, cleaner, google = cfg.access
    assert (me.type, me.code, me.presence, me.notify, me.duress_code) == ("resident", "1234", ("person.me",), "notify.mobile_app_me", "9753")
    assert (cleaner.visitor, cleaner.presence, google.google, google.code) == (7200, ("device_tracker.cleaner_phone",), True, "5349")
    assert (cfg.alarm.entry, cfg.alarm.entry_home_and_night, cfg.arming.leave_after, cfg.home_and_night.sirens_for) == (90, 45, 120, 120)
    assert (cfg.visits.card, cfg.visits.idle, cfg.visits.max) == (True, 600, 10800)
    assert not cfg.notifying("armed_problems") and not cfg.notifying("contact_tampered")
    assert cfg.message("home_and_night_intrusion") == "Someone is in."
    assert (cfg.internet.ping, cfg.internet.main_link, cfg.internet.lost_after) == ("8.8.8.8", "binary_sensor.main_link", 90)
    assert cfg.tamper.group_for == 600 and len(cfg.tamper.camera_restarts) == 1
    health, duress = cfg.sensor_health, cfg.duress
    assert (health.battery, health.unheard_after, health.still_after, health.at_arming) == (20, 3, 20, False)
    assert (duress.to, duress.record_for, tuple(duress.again), duress.open_cameras) == (("residents", "notify.mobile_app_neighbour"), 1200, (120, 300), True)
    assert cfg.entry.zone == "living_room" and cfg.zones["living_room"].night == "silent" and cfg.check_mode("living_room") == "ai"
    assert "home_and_night" in cfg.privacy[0].watch_during and not cfg.cameras["street"].alarm and cfg.cameras["living_room"].alarm


def test_what_2_6_0_brought_is_accepted_as_it_is():
    doc, warnings, cfg = release("2.6.0")
    assert warnings == [] and E.parse_config(D.resolve(doc, SECRETS.__getitem__)) == cfg
    assert cfg.storage.root == "/media/alarm_pictures" and cfg.internet.status == "sensor.internet_details"
    f = cfg.frigate
    assert (f.url, f.username, f.password, f.verify_ssl, f.instance) == ("https://nvr.local:8971", "vigie", "f", False, "nvr")
    street, yard, porch = (cfg.cameras[k] for k in ("street", "yard", "porch"))
    assert (street.recordings, street.recordings_folders, street.recordings_time) == ("/media/uploads/street", "%Y-%m-%d", "%H%M%S")
    assert [(c.recordings_move, c.recordings_chosen) for c in (street, yard, porch)] == [(True, True), (False, True), (False, False)]


# --------------------------------------------------------------------------- checks stricter than 2.0.0's

SIREN_2 = lambda r: r["zones"].update({"hall": {"sirens": ["siren.a", "siren.b"]}, "hall_2": {"sirens": ["siren.c"]}})  # noqa: E731
CAMERA = {"image": "camera.living"}
MODELS = {"api_key": "k", "strong": ["m"], "fast": ["m"]}
TOLERATED = {  # what: (the configuration, what the warning says, what the running Config has)
    "code": (raw_with(access=[{"name": "A", "type": "resident", "code": 5349}]), "access[0].code: the code is not in quotes",
             lambda c: c.access[0].code == "5349"),
    "flag": (raw_with(visits={"card": "false"}), "visits.card: a text or a number, so it counts as true", lambda c: c.visits.card is True),
    "flag 0": (raw_with(zone("yard", camera={**CAMERA, "capture": 0})), "zones.yard.camera.capture: a text or a number, so it counts as false",
               lambda c: c.capture.rooms == ()),
    "main": (raw_with(lambda r: r["zones"]["kitchen"]["contacts"][0].update(main="yes")), "zones.kitchen.contacts[0].main: a text",
             lambda c: WINDOW in c.main_doors),
    "garden": (raw_with(garden={}), "garden: there but empty, so it is off", lambda c: c.garden == E.Garden()),
    "garden []": (raw_with(garden=[]), "garden: there but empty", lambda c: c.garden == E.Garden()),
    "whatsapp": (raw_with(whatsapp={}), "whatsapp: there but empty, so it is off", lambda c: not c.whatsapp.enabled),
    "gemini": (raw_with(gemini={}), "gemini: no api_key, so no vision model", lambda c: not c.llm),
    "gemini without a key": (raw_with(gemini={"strong": ["m"]}), "gemini: no api_key", lambda c: not c.llm),
    "openai": (raw_with(openai={}), "openai: there but empty, so it is off", lambda c: not c.llm),
    "gemini, openai empty": (raw_with(gemini=MODELS, openai={}), "gemini and openai: only one", lambda c: c.vision.provider == "gemini"),
    "openai, gemini empty": (raw_with(gemini={}, openai=MODELS), "gemini and openai: only one", lambda c: c.vision.provider == "openai"),
    "lights": (raw_with(lights={"exclude": ["light.a", "porch", 5, ["light.b"]]}), "lights.exclude: something in it is not an entity or *suffix, so it has no effect",
               lambda c: not E.light_watched(c, "light.a") and E.light_watched(c, "light.b")),
    "every light": (raw_with(lights={"exclude": ["*"]}), 'lights.exclude: something in it is not an entity or *suffix: "*" leaves out every light',
                    lambda c: not E.light_watched(c, "light.a")),
    "lights, a mapping": (raw_with(lights={"exclude": {"light.a": None}}), "lights.exclude", lambda c: c.lights.exclude == ("light.a",)),
    "automations": (raw_with(lights={"ignore_automations": ["*_lights"]}), "lights.ignore_automations: something in it is not an entity", lambda c: True),
    "accented zone": (raw_with(zone("entrée", camera=CAMERA)), "zones.entrée: a zone key takes lowercase letters without accents", lambda c: "entrée" in c.cameras),
    "zone of digits": (raw_with(zone(2)), "zones.2: a zone key", lambda c: "2" in c.zones),
    "siren key": (raw_with(SIREN_2), "zones.hall_2.sirens: two sirens would be named hall_2",
                  lambda c: {c.sirens[k].entity for k in c.sirens_for(E.FULL_AWAY)[0]} >= {"siren.a", "siren.b", "siren.c"}),
    "spoken": (raw_with(messages={"welcome": "In {seconds_left:03d} s"}), "messages.welcome.text: a placeholder is its name alone, like {seconds_left}",
               lambda c: c.message("welcome", seconds_left=60) == "In 060 s"),
    "spoken before": (raw_with(messages={"entry_warning": {"before": [{"before": 60, "text": "{seconds_left!s}"}]}}),
                      "messages.entry_warning.before[0].text: a placeholder", lambda c: c.fixed_messages()["entry_warning.60"] == "60"),
    "notification": (raw_with(notifications={"triggered": {"message": "{reason[0]}"}}), "notifications.triggered.message: a placeholder", lambda c: True),
}


@pytest.mark.parametrize("raw, warning, runs", TOLERATED.values(), ids=TOLERATED)
def test_what_2_0_0_accepted_still_starts_and_a_save_refuses_it(raw, warning, runs):
    with pytest.raises(E.ConfigError):
        E.parse_config(raw)
    cfg, warnings = start(raw)
    assert len(warnings) == 1 and warnings[0].startswith(warning), warnings
    assert runs(cfg)
    E.Engine(cfg)
    with pytest.raises(E.ConfigError):  # the tolerance ends with the start
        stricter(E.ConfigError("refused"), "")


@pytest.mark.parametrize("raw, match", [
    (raw_with(access=[{"name": "A", "type": "resident", "code": 12}]), "4 to 8 digits"),
    (raw_with(access=[{"name": "A", "type": "resident", "code": True}]), "4 to 8 digits"),
    (raw_with(gemini=MODELS, openai=MODELS), "one vision model provider, not both"),
    (raw_with(gemini=[]), "gemini: expected a mapping"),
    (raw_with(openai={"url": "http://x"}), "openai.strong: at least one model"),
    (raw_with(lights={"exclude": 5}), "lights.exclude"),
    (raw_with(zone("Hall")), "a zone key"),
    (raw_with(zone("a-b")), "a zone key"),
    (raw_with(messages={"welcome": "{who!r}"}), "unknown placeholder"),
    (raw_with(notifications={"triggered": {"message": "{label}"}}), "unknown placeholder"),
    (raw_with(messages={"night_door": "{label.x}"}), "bad value"),
])
def test_what_2_0_0_refused_is_still_refused_at_a_start(raw, match):
    with pytest.raises(E.ConfigError, match=match):
        E.parse_config(raw, [])


def old(**top):
    """A configuration as 2.4.0 wrote it: who can come in, in four places."""
    raw = raw_with(**{"alarm": {"codes": [{"name": "Alice", "code": "1234"}]}, **top})
    raw.pop("access")
    return raw


def test_who_can_come_in_in_its_old_form():
    """alarm.codes, arming.residents, visitors.devices and google_assistant (until 2.4.0): one entry per name."""
    raw = old(alarm={"entry": 45, "codes": [{"name": "Alice", "code": {"!secret": "alice"}}, {"name": "Cleaner", "code": "5678", "visitor": 7200},
                                            {"name": "Sitter", "code": "2468", "visitor": True}, {"name": "Home", "google": True}]},
              arming={"residents": ["person.alice", "person.anna_lee"], "leave_after": 90},
              visitors={"devices": {"device_tracker.c": "Cleaner", "device_tracker.g": "Granny", "device_tracker.g2": "Granny"}, "card": True, "idle": 600},
              google_assistant={"pin_secret": "pin"})
    doc = D.current(raw)
    assert doc["access"] == [
        {"name": "Alice", "type": "resident", "code": {"!secret": "alice"}, "presence": ["person.alice"]},
        {"name": "Cleaner", "type": "visitor", "code": "5678", "stay": 7200, "presence": ["device_tracker.c"]},
        {"name": "Sitter", "type": "visitor", "code": "2468"},
        {"name": "Home", "type": "google", "code": {"!secret": "pin"}},
        {"name": "Anna Lee", "type": "resident", "presence": ["person.anna_lee"]},
        {"name": "Granny", "type": "visitor", "presence": ["device_tracker.g", "device_tracker.g2"]}]
    assert doc["alarm"] == {"entry": 45} and doc["arming"] == {"leave_after": 90} and doc["visits"] == {"card": True, "idle": 600}
    assert not {"visitors", "google_assistant"} & set(doc) and deprecated(doc) == []
    cfg = E.parse_config(D.resolve(doc, {"alice": "1234", "pin": "4321"}.__getitem__))
    assert cfg.resident_entities == ("person.alice", "person.anna_lee") and cfg.google.code == "4321"
    assert cfg.visitor_devices == {"device_tracker.c": "Cleaner", "device_tracker.g": "Granny", "device_tracker.g2": "Granny"}
    c = E.CodeCheck(cfg.access)
    assert [c.check(x).visitor for x in ("1234", "5678", "2468")] == [None, 7200, 0] and not c.check("4321").ok and c.check("4321", via_google=True).ok
    assert [w.split(":")[0] for w in deprecated(raw)] == ["alarm.codes", "arming.residents", "visitors.devices", "google_assistant", "visitors"]


def test_the_entrance_light_is_ignored_with_a_warning():
    raw = raw_with(entrance_light={"light": "light.hall", "after_disarm": 600})
    doc = D.current(raw)
    assert "entrance_light" not in doc and D.current(doc) == doc
    E.parse_config(doc)
    [w] = deprecated(raw)
    assert w.startswith("entrance_light: does nothing any more") and "light.hall" not in w
    assert deprecated(raw_with(entrance_light=None)) == [w]  # an empty section too


def test_notifications_that_are_gone_are_ignored_with_a_warning():
    raw = raw_with(notifications={"armed_quiet": {"level": "info"}, "silent_started": {"enabled": False}, "armed": {"enabled": True}})
    doc = D.current(raw)
    assert doc["notifications"] == {"armed": {"enabled": True}} and D.current(doc) == doc
    E.parse_config(doc)
    assert [w.split(",")[0] for w in deprecated(raw)] == [f"notifications.{k}: does nothing any more" for k in ("armed_quiet", "silent_started")]


def test_two_people_never_become_one():
    """Only the same name and type are one entry; a name someone else has gives way to the entity."""
    doc = D.current(old(alarm={"codes": [{"name": "Thomas", "code": "1234"}, {"name": "Bob", "code": "5678", "visitor": True}]},
                        arming={"residents": ["person.tom", "person.bob", "device_tracker.thomas", "person.thomas", "person.tom"]}, google_assistant=None))
    assert [(a["name"], a["type"], a.get("presence")) for a in doc["access"]] == [
        ("Thomas", "resident", ["device_tracker.thomas"]), ("Bob", "visitor", None), ("Tom", "resident", ["person.tom"]),
        ("person.bob", "resident", ["person.bob"]), ("person.thomas", "resident", ["person.thomas"]), ("Google", "google", None)]
    assert doc["access"][-1]["code"] == {"!secret": "google_alarm_pin"}  # google_assistant alone: its default PIN
    E.parse_config(D.resolve(doc, lambda k: "4321"))


def test_the_new_list_wins_over_the_old_settings():
    both = {**old(arming={"residents": ["person.a"]}, visitors={"devices": {"device_tracker.x": "X"}, "idle": 600, "max": 3600}),
            "access": [{"name": "New", "type": "resident", "code": "1111"}], "visits": {"idle": 900}}
    cfg = E.parse_config(D.current(both))
    assert [a.name for a in cfg.access] == ["New"] and (cfg.visits.idle, cfg.visits.max) == (900, 3600)
    warnings = deprecated(both)
    assert all("not used" in w for w in warnings[:3]) and "1234" not in str(warnings)


def test_old_forms_that_cannot_be_converted_are_refused():
    for top, match in (({"alarm": {"codes": "1234"}}, "alarm.codes"), ({"arming": {"residents": "person.a"}}, "arming.residents"),
                       ({"visitors": ["x"]}, "visitors"), ({"visitors": {"devices": ["x"]}}, "visitors.devices"), ({"visitors": {"grace": 5}}, "visits: unknown key"),
                       ({"google_assistant": {"pin_secret": "a b"}}, "pin_secret"), ({"google_assistant": {"pin": "x"}}, "google_assistant"), ({"google_assistant": "yes"}, "google_assistant"),
                       ({"alarm": {"codes": []}}, "at least one resident with a code"), ({"alarm": {}}, "at least one resident with a code"),
                       ({"alarm": {"codes": [{"name": "A", "code": "1234", "pin": 1}]}}, r"access\[0\]: unknown key")):
        with pytest.raises(E.ConfigError, match=match) as err:
            start(D.current(old(**top)))
        assert "1234" not in str(err.value)
    for raw in (old(), {**raw_with(), "codes": []}, {**raw_with(), "residents": []}):  # not converted, never public: refused, not ignored
        with pytest.raises(E.ConfigError, match="unknown key|access"):
            start(raw)


def test_every_siren_sounds_whatever_the_order_of_the_zones():
    raw = raw_with(lambda r: r["zones"].update({"hall_2": {"sirens": ["siren.c"]}, "hall": {"sirens": ["siren.a", "siren.b"]}}))
    cfg, _ = start(raw)
    assert {s.entity for s in cfg.sirens.values()} >= {"siren.a", "siren.b", "siren.c"}
    assert all(k == s.key for k, s in cfg.sirens.items())
    assert len(cfg.sirens_for(E.FULL_AWAY)[0]) == len(cfg.sirens)


def test_a_text_that_fails_when_it_is_said_leaves_vigie_s_own():
    cfg, _ = start(raw_with(messages={"disarmed": "Bye {who[0]}"}))
    assert cfg.message("disarmed", who="Alex") == "Bye A"
    assert cfg.message("disarmed", who="") == E.DEFAULT_MESSAGES["en"]["disarmed"].format(who="")


def test_a_warning_never_shows_a_value():
    """A value may come from secrets.yaml, and a warning goes to the log, a notification and the panel."""
    secret = "s3cr3t"
    raw = raw_with(access=[{"name": "A", "type": "resident", "code": 87654321, "stay": 0}], visits={"card": secret}, lights={"exclude": [secret]},
                   gemini={}, messages={"welcome": secret + " {seconds_left!s}"})
    _, warnings = start(raw)
    assert len(warnings) == 5 and secret not in json.dumps(warnings) and "87654321" not in json.dumps(warnings)
