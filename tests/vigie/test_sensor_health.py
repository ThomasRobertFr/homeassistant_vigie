"""The sensors' health (core/sensor_health.py), what of it goes in the Overview and in Repairs, and the diagnostics' redaction."""

import copy
import json
from pathlib import Path

import pytest
import vigie_core as E
from test_setup import RAW, _all_ok
from vigie_core import document
from vigie_core.diagnostics import HIDDEN, Redactor
from vigie_core.repairs import REPAIRS, repairs

DOOR, WINDOW = "binary_sensor.front_door", "binary_sensor.living_window"
DAY = 86400
NOW = 1_800_000_000.0


def cfg_with(**health):
    return E.parse_config({**copy.deepcopy(RAW), "sensor_health": health})


def look(**kw):
    return {"battery": None, "low": None, "case_open": None, "last_seen": None, "moved": None, **kw}


def codes(cfg, **kw):
    return [(p["code"], p["value"]) for p in E.problems(cfg, {DOOR: look(**kw)}, NOW)]


def test_companions_on_its_device():
    sib = [{"entity": e, "device_class": c} for e, c in (
        (DOOR, "door"), ("sensor.d_battery", "battery"), ("binary_sensor.d_battery_low", "battery"), ("binary_sensor.d_tamper", "tamper"),
        ("sensor.d_voltage", "voltage"), ("sensor.d_last_seen", "timestamp"), ("update.d", "firmware"))]
    c = E.find_companions(DOOR, sib)
    assert (c.battery, c.battery_low, c.tamper, c.last_seen) == ("sensor.d_battery", "binary_sensor.d_battery_low", "binary_sensor.d_tamper",
                                                                 "sensor.d_last_seen")
    assert "update.d" not in c.values and "sensor.d_last_seen" not in c.values and "sensor.d_voltage" in c.values
    assert E.find_companions(DOOR, [*sib, {"entity": "camera.x", "device_class": None}]) == E.Companions()  # pinged instead


def test_a_restart_is_no_sign_of_life():
    life = E.SensorLife()
    assert life.note(DOOR, {DOOR: "off", "sensor.b": "87"}, 100)
    assert not life.note(DOOR, {DOOR: "unavailable", "sensor.b": "unknown"}, 200)
    again = E.SensorLife()
    again.load(json.loads(json.dumps(life.dump())))
    assert not again.note(DOOR, {DOOR: "off", "sensor.b": "87"}, 9000)  # the last message, sent again
    assert again.seen[DOOR]["moved"] == 100
    assert again.note(DOOR, {DOOR: "off", "sensor.b": "86"}, 9500) and again.seen[DOOR]["moved"] == 9500


def test_a_busy_sensor_is_not_saved_at_each_change():
    life = E.SensorLife()
    saves = [life.note("binary_sensor.pir", {"binary_sensor.pir": s}, 1000 + 10 * i) for i, s in enumerate(["off", "on"] * 200)]
    assert sum(saves) == 2  # the first, then an hour later
    assert life.seen["binary_sensor.pir"]["moved"] == 1000 + 10 * 399


def test_what_it_says_now():
    life, comp = E.SensorLife(), E.Companions(battery="sensor.b", battery_low="binary_sensor.l", tamper="binary_sensor.t", last_seen="sensor.s")
    states = {"sensor.b": "5", "binary_sensor.l": "off", "binary_sensor.t": "unknown", "sensor.s": "2026-12-26T06:00:00+00:00"}
    x = life.look(DOOR, comp, states.get)
    assert x["battery"] == 5 and x["low"] is False and x["case_open"] is None and x["last_seen"] == 1798264800
    assert life.look(DOOR, E.Companions(), states.get, 1798264800000)["last_seen"] == 1798264800  # Zigbee2MQTT's epoch
    assert life.look(DOOR, E.Companions(), states.get, "2026-12-26T06:00:00")["last_seen"] is None  # no time zone: no guess


def test_problems():
    cfg = E.parse_config(RAW)
    assert codes(cfg, battery=15, low=True) == [("battery", 15)]  # said once
    assert codes(cfg, battery=16, low=True) == [("battery_low", None)] and codes(cfg, battery=16) == []
    assert codes(cfg, case_open=True) == [("case_open", None)]
    assert codes(cfg, last_seen=NOW - 3 * DAY, battery=90) == [("unheard", 3)]
    assert codes(cfg, last_seen=NOW - 3600, battery=90, moved=NOW - 90 * DAY) == []  # heard: still is fine
    assert codes(cfg, battery=90, moved=NOW - 40 * DAY) == [("still", 40)]
    assert codes(cfg, moved=NOW - 40 * DAY) == []  # on no battery that we know
    off = cfg_with(battery=0, unheard_after=0, still_after=0)
    assert codes(off, battery=0, last_seen=1) == [] and codes(off, battery=1, moved=1) == []


def test_told_at_arming_once_then_weekly():
    cfg, name = E.parse_config(RAW), {DOOR: "Front door", WINDOW: "Window"}.get
    weak = E.problems(cfg, {DOOR: look(battery=5)}, NOW)
    note, told = E.arming_note(cfg, weak, name, None, NOW)
    assert note.kind == "sensors_weak" and "Front door" in note.message and "5" in note.message and note.fields == {"labels": "Front door"}
    assert E.arming_note(cfg, E.problems(cfg, {DOOR: look(battery=4)}, NOW), name, told, NOW + DAY)[0] is None  # the same one
    more = E.problems(cfg, {DOOR: look(battery=4), WINDOW: look(case_open=True)}, NOW)
    assert E.arming_note(cfg, more, name, told, NOW + DAY)[0] is not None
    assert E.arming_note(cfg, weak, name, told, NOW + 7 * DAY)[0] is not None
    assert E.arming_note(cfg, [], name, told, NOW + DAY) == (None, None)  # solved: told at once if it comes back
    still = E.problems(cfg, {DOOR: look(battery=90, moved=NOW - 60 * DAY)}, NOW)
    assert still and E.arming_note(cfg, still, name, None, NOW)[0] is None
    assert E.arming_note(cfg_with(at_arming=False), weak, name, None, NOW)[0] is None


@pytest.mark.parametrize("lang", ["en", "fr"])
def test_every_problem_has_its_words_at_arming(lang):
    cfg = E.parse_config({**RAW, "language": lang})
    found = [{"entity": DOOR, "code": c, "value": 3} for c in ("battery", "battery_low", "case_open", "unheard")]
    note, _ = E.arming_note(cfg, found, lambda e: "Door", None, NOW)
    assert note.message.count("Door") == 4 and "{" not in note.message


def view(sensors=None, tests=None, **over):
    cfg = E.parse_config(RAW)
    states = _all_ok(cfg, **over)
    return E.setup_view(cfg, states, {"now": NOW, "sensors": sensors or {}, "siren_tests": tests}), states


def test_the_overview_shows_it():
    v, _ = view({DOOR: look(battery=5, moved=NOW)})
    assert {"level": "warn", "code": "battery", "entity": DOOR, "zone": "living", "value": 5, "label": "Front door"} in v["issues"]
    assert v["zones"][0]["contacts"][0]["health"]["battery"] == 5 and v["zones"][0]["contacts"][1]["health"] is None


def test_a_siren_never_tested_is_a_note():
    untested = [i for i in view(tests={})[0]["issues"] if i["code"] == "siren_untested"]
    assert untested == [{"level": "info", "code": "siren_untested", "entity": "switch.siren_1_alarm", "zone": "living"}]
    assert not [i for i in view(tests={"switch.siren_1_alarm": {"ok": 1.0}})[0]["issues"] if i["code"] == "siren_untested"]
    assert [i for i in view(tests={"switch.siren_1_alarm": {"ok": None, "result": "failed"}})[0]["issues"] if i["code"] == "siren_untested"]
    assert not [i for i in view()[0]["issues"] if i["code"] == "siren_untested"]  # Vigie isn't running: unknown


# ------------------------------------------------------------------ Repairs
def test_repairs_keep_what_needs_someone():
    v, states = view({DOOR: look(battery=5)}, **{WINDOW: {"state": "on"}, "camera.garden": {"state": "unavailable", "since": NOW - 60},
                                                 "camera.living": {"state": "unavailable", "since": NOW - 2 * DAY, "name": "Living camera"}})
    del states["light.floodlight"]
    v = E.setup_view(E.parse_config(RAW), states, {"now": NOW, "sensors": {DOOR: look(battery=5)}})
    found = repairs(v, states, NOW)
    assert set(found) == {f"battery_low_{DOOR}", "entity_unavailable_camera.living", "entity_missing_light.floodlight"}
    assert found["entity_missing_light.floodlight"]["error"] and not found[f"battery_low_{DOOR}"]["error"]
    assert found[f"battery_low_{DOOR}"]["placeholders"]["name"] == "Front door"


def test_every_repair_has_its_words():
    import string
    assert set(REPAIRS) <= set(E.ISSUES)
    tr = Path(__file__).resolve().parents[2] / "custom_components/vigie_alarm/translations"
    for lang in ("en", "fr"):
        issues = json.loads((tr / f"{lang}.json").read_text())["issues"]
        assert set(issues) == {k for k, _ in REPAIRS.values()} | {"config_refused"}
        for key, words in issues.items():
            used = {f for t in words.values() for _, f, _, _ in string.Formatter().parse(t) if f}
            assert used <= ({"error"} if key == "config_refused" else {"entity", "name", "zone", "days"}), key


# ------------------------------------------------------------------ diagnostics
SECRETS = """
language: en
access: [{name: Alexandra, type: resident, code: !secret alarm_code, presence: person.alexandra, notify: notify.mobile_app_alexs_phone}, {name: Granny, type: visitor, presence: [device_tracker.granny]}]
alarm: {exit: {home: 0, away: 90}}
notify: {targets: [notify.mobile_app_alexs_phone]}
gemini: {api_key: !secret gem, fast: [m], strong: [m]}
drive: {credentials: /config/drive.json, folder: abcdef123}
whatsapp: {url: "http://waha:3000", api_key: k, alert_chats: [12036304@g.us], home: Alexandra's place}
prompts: {household: "Alexandra and her cat"}
zones: {living: {camera: {image: camera.living, host: 192.168.1.40}, note: "Alexandra's desk", contacts: [{entity: binary_sensor.d, name: Door}]}}
"""


def test_nothing_private_in_the_diagnostics():
    doc = document.load(SECRETS)
    r = Redactor(doc, document.resolve(doc, {"alarm_code": "4321", "gem": "AIzaKey"}.__getitem__))
    out = r.clean({"configuration": r.document(), "error": "codes: 4321 for person.alexandra at 192.168.1.40",
                   "states": {"person.alexandra": {"state": "home"}, "camera.living": {"state": "idle"}}, "llm": "HTTP 400 key=AIzaKey", "n": 14321, "words": "the name of a person, a phone"})
    text = json.dumps(out)
    for private in ("4321 ", "AIzaKey", "lexandra", "alexs_phone", "Granny", "granny", "192.168", "waha", "12036304", "abcdef123", "drive.json", "alarm_code"):
        assert private not in text, private
    conf = out["configuration"]
    assert conf["zones"]["living"]["contacts"] == [{"entity": "binary_sensor.d", "name": "Door"}]  # what a report needs stays
    assert conf["alarm"]["exit"] == {"home": 0, "away": 90} and conf["access"] == HIDDEN and out["n"] == 14321
    assert out["words"] == "the name of a person, a phone"  # Vigie's words, access's types included
    assert out["states"]["camera.living"] == {"state": "idle"}


def test_diagnostics_of_nothing():
    r = Redactor({})
    assert r.clean({"configuration": r.document(), 1: (True, None, {"a"})}) == {"configuration": {}, "1": [True, None, ["a"]]}
