"""The configuration editor's core: the layout (core/schema.py) against the parser, the document and its YAML
(core/document.py)."""

import copy
import json
import re
from dataclasses import fields
from pathlib import Path

import pytest

from test_engine import RAW
import vigie_core as E  # noqa: E402 - loaded by conftest.py
from vigie_core import config as C
from vigie_core import document as D
from vigie_core.schema import SCHEMA, leaves, node_at


def _fake_secret(key):
    if "pin" in key:
        return "4321"
    if "code" in key or "pin" in key:
        return "1234"
    if "chat" in key:
        return "1@g.us" if "neighbours" in key or "group" in key else "2@c.us"
    return f"value-of-{key}"


# --------------------------------------------------------------------------- the layout

def test_the_layout_has_every_section_the_parser_reads():
    assert {n.key for n in SCHEMA} == set(C._TOP_KEYS)


def test_the_folded_settings_exist_and_can_be_left_alone():
    """Folded in the form ("Advanced"): none that must be filled, and none missing from the layout."""
    from vigie_core import schema

    def walk(n):
        yield n
        for c in (*n.children, *([n.item] if n.item else ())):
            yield from walk(c)
    marked = {n.path: n for s in SCHEMA for n in walk(s) if n.advanced}
    assert set(marked) == schema._ADVANCED
    assert [p for p, n in marked.items() if n.required] == []


@pytest.mark.parametrize("section, cls, extra", [
    ("alarm", C.AlarmCore, set()), ("notify", C.NotifyTargets, set()), ("tts", C.Tts, set()),
    ("entry", C.Entry, set()), ("night", C.Night, set()), ("arming", C.Arming, set()),
    ("visits", C.Visits, set()), ("triggered", C.Triggered, set()), ("capture", C.Capture, set()),
    ("storage", C.Storage, set()),
    ("garden", C.Garden, {"warning_volume"}), ("tamper", C.Tamper, set()), ("lights", C.Lights, set()),
    ("person_check", C.PersonCheck, set()), ("prompts", C.Prompts, set()), ("drive", C.Drive, set()),
    ("summary", C.SummaryCfg, set()), ("whatsapp", C.WhatsApp, set()), ("panel", C.Panel, set()),
    ("retention", C.Retention, set()),
    ("offline", C.Offline, {"rule", "joint"}), ("offline.rule", C.OfflineRule, set()), ("offline.joint", C.OfflineJoint, set()),
])
def test_a_dataclass_section_has_the_keys_its_parser_accepts(section, cls, extra):
    assert {c.key for c in node_at(section).children} == set(C._spec(cls)) | extra


def test_the_hand_declared_sections_match_their_parsers():
    assert {c.key for c in node_at("alarm.exit").children} == set(C.EXIT_KEYS)
    assert {c.key for c in node_at("sounds").children} == {"alarm", "chime"}
    for path, readers in (("sounds.alarm.zigbee", C._ZIGBEE_ALARM), ("sounds.alarm.speaker", C._SPEAKER_SOUND),
                          ("sounds.alarm.siren", C._SIREN_SOUND), ("sounds.chime.zigbee", C._ZIGBEE_SOUND),
                          ("sounds.chime.siren", C._SIREN_SOUND)):
        assert {c.key for c in node_at(path).children} == set(readers), path
    assert {c.key for c in node_at("sounds.alarm").children} == {"zigbee", "speaker", "siren"}
    assert {c.key for c in node_at("sounds.chime").children} == {"zigbee", "siren"}  # no speaker chime
    assert node_at("sounds.chime.zigbee").nullable and node_at("sounds.chime.siren").optional
    assert node_at("sounds.alarm.zigbee.duration").info == {"lo": "30 s", "hi": "10 min"}
    assert {c.key for c in node_at("openai").children} == {"url", "api_key", "fast", "strong"}
    assert {c.key for c in node_at("gemini").children} == {"api_key", "fast", "strong"}


def test_every_setting_has_a_name_and_a_known_kind():
    kinds = {"int", "float", "decimal", "text", "longtext", "bool", "choice", "duration", "entity", "time", "yaml"}
    for n in leaves():
        assert n.name, n.path
        assert n.kind in kinds, n.path


def test_a_node_carries_its_reader_s_bounds_and_field():
    n = node_at("person_check.confirm_threshold")
    assert (n.kind, n.info, n.default, n.attr) == ("float", {"lo": 0, "hi": 1}, 0.5, "confirm")
    assert node_at("alarm.entry").info == {"lo": "0 s", "hi": "10 min"} and node_at("alarm.entry").unit == "s"
    assert node_at("blinds").info == {"domain": "cover"}
    assert node_at("night.at").kind == "time" and node_at("language").info["choices"] == ["en", "fr"]


# --------------------------------------------------------------------------- the document

def test_render_then_load_gives_the_same_document_and_config():
    doc = copy.deepcopy(RAW)
    text = D.render(doc)
    assert D.load(text) == doc
    assert E.parse_config(D.load(text)) == E.parse_config(RAW)
    assert "  # Entry delay. Time to disarm after a main door opens while away" in text  # each key's name and hint
    assert "[{name, type: resident | visitor | google" in " ".join(text.replace("# ", "").split())  # how a list is written


def test_render_comments_out_what_is_unset_and_the_sections_that_are_off():
    text = D.render({**copy.deepcopy(RAW), "triggered": {"sustain": 200}})
    assert "# openai:   # off" in text  # an optional section, absent
    assert "\n  sustain: 200\n" in text and "\n  # message_every: 45 s\n" in text  # set, and a default
    assert "\n# retention:\n#   # Every image. (at least 1 s)" in text  # absent: its defaults, commented out
    assert D.load(D.render({})) is None  # nothing set: every line a comment


def test_uncommenting_a_built_in_default_keeps_the_default():
    text = D.render({**copy.deepcopy(RAW), "prompts": {"household": "A cat."}})
    assert "\n  # camera_check:   # default: built in" in text
    doc = D.load(text.replace("\n  # camera_check:", "\n  camera_check:"))
    assert "camera_check" in doc["prompts"]  # uncommented: an empty value
    assert E.parse_config(doc).prompts.camera_check == E.parse_config(RAW).prompts.camera_check


def test_a_sound_turned_off_or_left_empty_survives_the_yaml():
    doc = {**copy.deepcopy(RAW), "sounds": {"chime": {"zigbee": None, "siren": {}}}}
    text = D.render(doc)
    assert "\n    zigbee: null   # off\n" in text and "\n    siren: {}" in text
    assert D.load(text) == doc
    cfg = E.parse_config(D.load(text))
    assert cfg.sounds.chime.zigbee is None and cfg.sounds.chime.siren == {}  # Zigbee sirens off, siren.* on


def test_turning_a_nullable_section_off_and_back():
    doc = copy.deepcopy(RAW)
    off = D.with_changes(doc, {"sounds.chime.zigbee": D.OFF})
    assert off["sounds"] == {"chime": {"zigbee": None}}
    assert D.changed_paths(doc, off) == {"sounds.chime.zigbee"}
    back = D.with_changes(off, {"sounds.chime.zigbee": None})
    assert "sounds" not in back  # emptied: gone, the defaults again
    assert D.changed_paths(off, back) == {"sounds.chime.zigbee"}


def test_secrets_stay_references():
    doc = D.load("access:\n  - {name: A, code: !secret alarm_code}\n")
    assert doc["access"][0]["code"] == {"!secret": "alarm_code"}
    assert "code: !secret alarm_code" in D.render(doc)
    assert D.secret_keys(doc) == {"alarm_code"}
    assert D.resolve(doc, lambda k: "1234")["access"][0]["code"] == "1234"
    with pytest.raises(E.ConfigError, match="alarm_code: not in secrets.yaml"):
        D.resolve(doc, lambda k: {}[k])


def test_ambiguous_texts_are_quoted():
    assert D.dump({"at": "22:00", "x": "off", "y": "07:00"}) in ("at: '22:00'\nx: 'off'\ny: 07:00",)
    assert D.load(D.dump({"at": "22:00", "x": "off"})) == {"at": "22:00", "x": "off"}


def test_bad_yaml_is_a_config_error():
    with pytest.raises(E.ConfigError, match="not valid YAML"):
        D.load("a: [")


def test_a_key_written_twice_is_refused():
    with pytest.raises(E.ConfigError, match=r"^entry: written twice in the same section \(lines 2 and 4\)$"):
        D.load("alarm:\n  entry: 60\n  codes: []\n  entry: 5\n")
    with pytest.raises(E.ConfigError, match="^hall: written twice"):
        D.load("zones: {hall: {name: a}, hall: {name: b}}")
    with pytest.raises(E.ConfigError) as err:
        D.load('codes: [{name: A, code: "1234", code: "5678"}]')
    assert "1234" not in str(err.value) and "5678" not in str(err.value)


def test_a_merged_key_may_be_written_again():
    text = """
a: &a {kind: motion, check: ai}
b: &b
  <<: *a
  check: trust
c: {<<: *b, kind: person, code: !secret k}
d: {<<: [*a, *b], check: record}
"""
    doc = D.load(text)
    assert doc["b"] == {"kind": "motion", "check": "trust"}
    assert doc["c"] == {"kind": "person", "check": "trust", "code": {"!secret": "k"}}
    assert doc["d"] == {"kind": "motion", "check": "record"}


def test_with_changes_sets_and_removes():
    doc = {"summary": {"every": 120}, "garden": {"zone": "garden"}}
    out = D.with_changes(doc, {"summary.every": 90, "alarm.exit.away": 60})
    assert out["summary"]["every"] == 90 and out["alarm"] == {"exit": {"away": 60}}
    assert doc == {"summary": {"every": 120}, "garden": {"zone": "garden"}}  # a copy
    out = D.with_changes(doc, {"summary.every": None, "garden.zone": None})
    assert "summary" not in out  # emptied: gone
    assert out["garden"] == {}  # an optional section stays on
    assert "garden" not in D.with_changes(doc, {"garden": None})
    with pytest.raises(E.ConfigError, match="not a setting"):
        D.with_changes(doc, {"summary.nope": 1})


def test_a_zone_key_is_a_setting_whatever_the_zone():
    assert node_at("zones.living.camera.capture") is node_at("zones.kitchen.camera.capture")
    assert node_at("zones.living.camera.capture").kind == "bool"
    assert node_at("zones.living").kind == "section" and node_at("zones.living.name").kind == "text"
    assert node_at("zones.living.nope") is None and node_at("zones.living.camera.nope") is None
    assert node_at("summary.nope.x") is None


def test_with_changes_sets_a_zone_key():
    doc = copy.deepcopy(RAW)
    out = D.with_changes(doc, {"zones.living.camera.capture": True, "zones.kitchen.name": "Kitchen"})
    assert out["zones"]["living"]["camera"] == {"capture": True}  # the missing level is made
    assert out["zones"]["kitchen"]["name"] == "Kitchen" and doc["zones"]["living"].get("camera") is None
    back = D.with_changes(out, {"zones.kitchen.name": None})
    assert "name" not in back["zones"]["kitchen"] and back["zones"]["kitchen"]["contacts"]
    only = D.with_changes({"zones": {"a": {"name": "A"}}}, {"zones.a.name": None})
    assert only["zones"] == {"a": {}}  # a zone emptied stays: it isn't deleted by changing its key


def test_with_changes_refuses_a_zone_that_does_not_exist():
    with pytest.raises(E.ConfigError, match="no zones entry 'nowhere'"):
        D.with_changes(copy.deepcopy(RAW), {"zones.nowhere.camera.capture": True})


def test_changed_paths():
    old = {"summary": {"every": 120}, "zones": {"a": {}}}
    new = {"summary": {"every": 90}, "zones": {"a": {"name": "A"}}, "garden": {"zone": "a"}}
    assert D.changed_paths(old, new) == {"summary.every", "zones", "garden", "garden.zone"}


def test_form_values_round_trip():
    zones = node_at("zones")
    text = D.form_value(zones, RAW["zones"])
    assert D.from_form(zones, text) == RAW["zones"]
    api = node_at("gemini.api_key")
    assert D.form_value(api, {"!secret": "k"}) == "!secret k"
    assert D.from_form(api, "!secret k") == {"!secret": "k"}
    assert D.from_form(node_at("alarm.entry"), "90") == 90
    assert D.from_form(node_at("alarm.entry"), "") is None


def test_the_secret_settings():
    def walk(nodes):
        for n in nodes:
            yield n
            yield from walk((*n.children, *((n.item,) if n.item else ())))
    every = list(walk(SCHEMA))
    secret = {n.path for n in every if n.info.get("secret")}
    assert secret == {"access[].code", "access[].duress_code", "gemini.api_key",
                      "openai.api_key", "whatsapp.api_key", "whatsapp.webhook_id",
                      "whatsapp.hmac_key", "frigate.password"}
    # a new setting that looks like one: secret=True on its reader
    like = re.compile(r"(^|_)(code|key|password|token|webhook|hmac)(_|$)")
    assert {n.path for n in every if like.search(n.key)} == secret


def test_a_new_secret_written_as_a_value_is_found_whatever_the_shape():
    ref = {"!secret": "k"}
    codes = [{"name": "A", "code": ref}, {"name": "B", "type": "resident", "code": "864209"}]
    assert D.new_literal({}, {"access": codes, "openai": {"strong": ["m"]}}) is None  # a code may be written as it is
    assert D.new_literal({"access": codes}, {"gemini": {"api_key": "864209"}}) == "gemini.api_key"
    for v in (12, ["k"], "!secret two words", {"!secret": 5}):  # str() of any would be the key
        assert D.new_literal({}, {"openai": {"api_key": v}}) == "openai.api_key"
    assert D.new_literal({}, {"whatsapp": {"api_key": "k", "webhook_id": "w", "hmac_key": "h"}}) is None  # local: written as they are
    for v in (None, "", ref):
        assert D.new_literal({}, {"openai": {"api_key": v}}) is None
    for doc in ({}, {"alarm": None}, {"access": "x"}, {"access": ["x", None]}, {"zones": {"a": None}}):
        assert D.new_literal(doc, doc) is None


def test_a_yaml_error_says_where_never_the_text():
    for text in ('a: 1\nb: "sk-typed-1\n', "a: 1\nb: [sk-typed-1\n", "a: 1\nb: *sk-typed-1\n", "a: 1\nb: !sk-typed-1 x\n",
                 "a: 1\nb:sk-typed-1\nc: 2\n", "a: 1\nb: !secret sk-typed-1\n"):
        with pytest.raises(E.ConfigError, match="line [234]") as err:
            D.load(text)
        assert "typed" not in str(err.value)


# --------------------------------------------------------------------------- applied at once

def test_every_list_edited_item_by_item_is_a_list_node():
    from vigie_core.schema import _ITEMS, nodes
    assert set(_ITEMS) == {n.path for n in nodes() if n.item is not None and n.widget == "list"}
    for path in _ITEMS:
        n = node_at(path)
        assert n.kind == "yaml" and n.widget == "list" and "item" in n.to_json()
    lists = {n.path for n in leaves() if n.widget == "list"}
    assert lists - set(_ITEMS) == {"vacation.scenarios"}  # a new list setting: give it an item in _ITEMS
    assert {c.key for c in node_at("access").item.children} == {f.name for f in fields(C.Access)}


def test_a_list_of_records_round_trips_through_the_form():
    codes = node_at("access")
    doc = [{"name": "A", "code": {"!secret": "a_code"}}, {"name": "G", "type": "google", "code": {"!secret": "pin"}},
           {"name": "V", "type": "visitor", "code": "1234", "stay": 600, "presence": ["device_tracker.v"]}]
    form = D.form_value(codes, doc)
    assert form == [{"name": "A", "code": "!secret a_code"}, {"name": "G", "type": "google", "code": "!secret pin"},
                    {"name": "V", "type": "visitor", "code": "1234", "stay": "10 min", "presence": ["device_tracker.v"]}]
    # as the panel reads it back: every key, empty ones null, a number's text
    typed = [{"name": "A", "code": "!secret a_code", "presence": [], "stay": None},
             {"name": "G", "type": "google", "code": "!secret pin", "presence": None, "stay": None},
             {"name": "V", "type": "visitor", "code": "1234", "stay": "10 min", "presence": ["device_tracker.v"]},
             {"name": None, "type": None, "code": None, "presence": [], "stay": None}]  # an item added, left empty
    doc[2]["stay"] = "10 min"
    assert D.from_form(codes, typed) == doc
    was = {**doc[2], "stay": 600}  # written as a number: it stays one when nothing changed
    assert D.with_changes({"access": [was]}, {"access": [doc[2]]})["access"] == [was]


def test_a_list_of_values_round_trips_through_the_form():
    models, backoff = node_at("gemini.strong"), node_at("triggered.check_backoff")
    warnings = node_at("messages").item.children[-1]  # messages.<kind>.before
    assert D.form_value(models, ["a", "b"]) == ["a", "b"]
    assert D.from_form(models, ["b", "", None, "a"]) == ["b", "a"]
    assert D.from_form(backoff, [10, "20"]) == [10, 20]
    assert D.from_form(node_at("notify.targets"), []) is None  # its default is the empty list: unset
    assert D.from_form(warnings, []) is None  # left empty: the default (none at all: enabled: false)
    assert D.from_form(backoff, "[5, 10]") == [5, 10]  # a YAML box's text still works


def test_a_list_its_fields_can_t_show_stays_yaml_text():
    assert D.form_value(node_at("notify.targets"), "notify.phone").strip() == "notify.phone"  # a bare target
    assert isinstance(D.form_value(node_at("access"), [{"name": "A", "extra": 1}]), str)
    assert isinstance(D.form_value(node_at("gemini.fast"), [["nested"]]), str)


ZONES = {
    "living": {"name": "Living", "icon": "sofa", "night": False,
               "camera": {"image": "camera.living", "privacy": {"switch": "switch.living_privacy"},
                          "timeouts": {"hd": 12}, "recordings": {"path": "/media/cam", "time": "%Y%m%d%H%M%S"}},
               "contacts": [{"entity": "binary_sensor.door", "name": "Door", "main": True},
                            {"entity": "binary_sensor.window", "name": "Window", "main": False}],
               "sensors": ["binary_sensor.pir", {"entity": "binary_sensor.cam_person", "kind": "person", "check": "ai"},
                           {"entity": "binary_sensor.cam_motion"}],
               "sirens": ["switch.neo_alarm", {"entity": "switch.other", "duration": "number.d", "melody": "select.m",
                                               "volume": "select.v"}],
               "speakers": [{"entity": "media_player.living", "volume": 0.6}, "media_player.kitchen"]},
    "garden": {"area": "garden_area"},
    "empty": {},
}


def test_a_zone_has_every_key_its_parser_reads():
    zone = node_at("zones").item
    keyed = {f.name for f in fields(C.Zone) if "read" in f.metadata}
    from vigie_core.schema import ZONE_KEYS
    assert {c.key for c in zone.children} == keyed | set(ZONE_KEYS)
    named = set(re.findall(r"\w+", node_at("zones").keys_help))  # the YAML's words on a zone name every key
    assert {n.key for c in zone.children for n in (c, *c.children, *(c.item.children if c.item else ()))} <= named
    cam = next(c for c in zone.children if c.key == "camera")
    assert {c.key for c in cam.children} == {f.metadata["yaml"] or f.name for f in fields(C.Camera)
                                             if f.metadata.get("part") == ""} | {"privacy", "recordings", "timeouts", "frigate"}
    lists = {c.key: c.item for c in zone.children if c.item is not None}
    assert {c.key for c in lists["contacts"].children} == {"entity", "name", "main"}  # _contact's
    assert {c.key for c in lists["sirens"].children} == {"entity", "duration", "melody", "volume"}  # _siren's
    assert {c.key for c in lists["sensors"].children} == {f.name for f in fields(C.Sensor) if "read" in f.metadata} | {"offline"}
    assert {c.key for c in lists["speakers"].children} == {f.name for f in fields(C.Speaker) if "read" in f.metadata}


def test_zones_round_trip_through_the_form_as_written():
    zones = node_at("zones")
    form = D.form_value(zones, ZONES)
    living = form["living"]
    assert living["night"] == "off" and living["sensors"][1]["check"] == "ai"  # shown as the choices
    assert living["sirens"][0] == {"entity": "switch.neo_alarm", D.SHORT: True}
    assert living["camera"]["recordings"].startswith("path: /media/cam")  # a YAML box inside
    back = D.from_form(zones, form)
    assert back["living"]["night"] == "off" and back["living"]["sensors"][1]["check"] == "ai"
    back["living"]["night"] = False  # as it was written
    doc = D.with_changes({"zones": ZONES}, {"zones": back})
    assert D.dump(doc) == D.dump({"zones": ZONES})  # same keys, same order: a save changes nothing


def test_a_zone_edited_in_the_form():
    zones = node_at("zones")
    form = D.form_value(zones, ZONES)
    form["living"]["sirens"].append({"entity": "siren.hall", "duration": None, "melody": None, "volume": None})
    form["living"]["camera"]["privacy"] = None  # turned off
    form["new_zone"] = {"name": "New", "area": None, "contacts": [{"entity": "binary_sensor.x", "name": "X",
                                                                    "main": None}]}
    back = D.from_form(zones, form)
    assert back["living"]["sirens"][-1] == {"entity": "siren.hall"}  # a new item stays a record
    assert "privacy" not in back["living"]["camera"]
    assert back["new_zone"] == {"name": "New", "contacts": [{"entity": "binary_sensor.x", "name": "X"}]}
    E.parse_config({**RAW, "zones": {**RAW["zones"], **{k: v for k, v in back.items() if k != "living"}}})


def test_zones_its_fields_can_t_show_stay_yaml():
    assert isinstance(D.form_value(node_at("zones"), {"living": {"camera": {"image": "camera.x", "odd": 1}}}), str)


def test_a_malformed_value_still_opens_in_the_editor():
    assert D.form_value(node_at("entry.zone"), {"oops": 1}) == {"oops": 1}  # as it is, no error
    assert isinstance(D.form_value(node_at("zones"), [1, 2]), str)


def test_dictionaries_are_edited_key_by_key():
    from vigie_core.lang import DEFAULT_MESSAGES
    from vigie_core.messages import NOTIFY, SPOKEN
    msgs = node_at("messages")
    assert msgs.widget == "dict" and msgs.info["keys"]["choices"] == list(SPOKEN)
    assert set(DEFAULT_MESSAGES["fr"]) == set(DEFAULT_MESSAGES["en"])  # one list of keys for both languages
    assert set(SPOKEN) <= set(DEFAULT_MESSAGES["en"])  # every kind has its default text
    # a text alone is written bare, and stays so
    assert D.form_value(msgs, {"intrusion": "Out!"}) == {"intrusion": {"text": "Out!", D.SHORT: True}}
    assert D.from_form(msgs, D.form_value(msgs, {"intrusion": "Out!"})) == {"intrusion": "Out!"}
    assert D.from_form(msgs, {"intrusion": {"text": "Out!", "enabled": None, "speakers": None, "volume": None,
                                            "before": None}, "welcome": None, "": "x"}) == {"intrusion": {"text": "Out!"}}
    doc = {"entry_warning": {"before": [65, {"before": "35 s", "text": "Thirty."}]}, "armed": {"enabled": True}}
    doc["entry_warning"]["before"][0] = "65 s"
    assert D.from_form(msgs, D.form_value(msgs, doc)) == doc
    # as the panel reads a row back: every key, the unset lists empty -> left out (else they'd be refused or
    # turn the warnings off)
    typed = {"intrusion": {"enabled": None, "text": "Out!", "speakers": [], "volume": None, "before": [], D.SHORT: True},
             "entry_warning": {"enabled": None, "text": None, "speakers": [], "volume": None,
                               "before": [{"before": 65, "text": None, D.SHORT: True}, {"before": 35, "text": "Thirty."}]}}
    assert D.from_form(msgs, typed) == {"intrusion": "Out!", "entry_warning": {"before": [65, {"before": 35, "text": "Thirty."}]}}
    notes = node_at("notifications")
    assert notes.widget == "dict" and notes.info["keys"]["choices"] == list(NOTIFY)
    doc = {"summary": {"enabled": False}, "changes_seen": {"level": "low", "targets": ["notify.a"]}}
    assert D.from_form(notes, D.form_value(notes, doc)) == doc
    typed = {"summary": {"enabled": False, "title": None, "message": None, "targets": [], "level": None, "before": []}}
    assert D.from_form(notes, typed) == {"summary": {"enabled": False}}
    assert D.from_form(msgs, {}) is None  # none left: unset
    # the messages and notifications editor (www/js/messages.js): its own table over the same values, with the
    # catalogue as data, and what it sends back (a bare time marked short, a text edited off its short form)
    assert msgs.info["editor"] == "messages" and notes.info["editor"] == "notifications"
    for node, kinds in ((msgs, SPOKEN), (notes, NOTIFY)):
        cat = node.info["keys"]
        assert set(cat["kinds"]) == set(kinds) and sorted(k for _, ks in cat["groups"] for k in ks) == sorted(kinds)
    assert msgs.info["keys"]["kinds"]["garden_warning"]["to"] == "garden" and "level" in notes.info["keys"]["kinds"]["summary"]
    sent = {"intrusion": {"text": "Out now!"}, "visit_ending": {"speakers": ["living"], "volume": 0.6, "before": [
        {"before": 900, D.SHORT: True}, {"before": 300, D.SHORT: True}]}, "armed": {"enabled": True}}
    doc = D.from_form(msgs, sent)
    assert doc == {"intrusion": {"text": "Out now!"}, "visit_ending": {"speakers": ["living"], "volume": 0.6, "before": [900, 300]},
                   "armed": {"enabled": True}}
    E.parse_config({**RAW, "messages": doc, "notifications": D.from_form(notes, {"summary": {"level": "info", "targets": ["notify.a"]}})})
    opts = node_at("tts.options")
    assert D.from_form(opts, D.form_value(opts, {"voice": "orus", "speed": 1.2})) == {"voice": "orus", "speed": 1.2}
    assert D.from_form(opts, {"speed": "1.5"}) == {"speed": 1.5}  # a value read as YAML
    E.parse_config({**RAW, "messages": {"intrusion": "Out!"}, "tts": {**RAW["tts"], "options": {"voice": "x"}}})


def _outcome(doc):
    try:
        return E.parse_config(copy.deepcopy(doc))
    except E.ConfigError:
        return "refused"


def _in_zone(**keys):
    return {**copy.deepcopy(RAW), "zones": {**copy.deepcopy(RAW["zones"]), "yard": keys}}


SHORT_DOCS = [
    *({**copy.deepcopy(RAW), n.key: v} for n in SCHEMA if n.kind == "section" for v in (None, True, False, {}, [], ["notify.a"])),
    *({**copy.deepcopy(RAW), n.key: {c.key: None}} for n in SCHEMA for c in n.children if c.kind == "section"),
    *({**copy.deepcopy(RAW), "sounds": {n.key: {c.key: None}}} for n in node_at("sounds").children for c in n.children),
    *(_in_zone(**{k: v}) for k in ("camera", "contacts", "sensors", "sirens", "speakers") for v in (None, True, False, {}, [], "")),
    *(_in_zone(camera={"image": "camera.y", k: v}) for k in ("frigate", "privacy", "timeouts", "recordings")
      for v in (None, True, False, {})),
    {**copy.deepcopy(RAW), "zones": None}, {**copy.deepcopy(RAW), "zones": {"a": None}}, {**copy.deepcopy(RAW), "zones": [1]},
]


@pytest.mark.parametrize("doc", SHORT_DOCS, ids=lambda d: str({k: v for k, v in d.items() if RAW.get(k) != v})[-90:])
def test_the_short_forms_written_out_mean_the_same(doc):
    before = copy.deepcopy(doc)
    new = D.expand(doc)
    assert doc == before and D.expand(new) == new
    assert _outcome(new) == _outcome(doc)  # the same Config, or refused as before
    for d in (doc, new):
        assert D.same(D.load(D.render(d)), d)  # the YAML tab holds all of it, whatever its shape
    if _outcome(new) == "refused":
        return
    form = D.form_value(node_at("zones"), new["zones"])
    assert isinstance(form, dict)  # fields, not a YAML box
    back = D.with_changes(new, {"zones": D.from_form(node_at("zones"), form)})
    assert _outcome(back) == _outcome(doc)  # saved from the form: nothing lost


def test_the_short_forms_are_shown_as_fields():
    doc = D.expand({**_in_zone(contacts=None, camera={"image": "camera.y", "frigate": True, "privacy": True}),
                    "notify": ["notify.a", "script.b"], "access": [{"name": "A", "presence": "person.a"}, {"presence": ""}, "x"]})
    assert doc["notify"] == {"targets": ["notify.a", "script.b"]} and doc["access"] == [{"name": "A", "presence": ["person.a"]}, {"presence": []}, "x"]
    assert doc["zones"]["yard"] == {"camera": {"image": "camera.y", "frigate": {}}}
    assert "  targets:\n    - notify.a\n    - script.b\n" in D.render(doc)
    secret = {"codes": [{"name": "A", "type": "resident", "code": {"!secret": "alarm_code"}}], "tts": {"!secret": "x"}}
    assert D.expand(secret) == secret and D.load(D.render(secret)) == secret  # references stay


@pytest.mark.parametrize("value", ["1.10", "10", "true", "off", "null", "", " a ", "a: b", "a # b", "!secret x", "2026-01-02", "1:30", "é 🎉 \"q\" \\", "[a",
                                   "two\nlines", "- word " * 40, "alloy", 1.0, 1.5, 1e-7, 3, True, False, {"!secret": "k"}])
def test_an_option_keeps_its_type_through_the_form(value):
    """tts.options: a text that looks like a number stays a text, on the one line its box has."""
    opts = node_at("tts.options")
    shown = json.loads(json.dumps(D.form_value(opts, {"x": value}), ensure_ascii=False))["x"]
    typed = "true" if shown is True else "false" if shown is False else str(shown)  # as the box holds it
    assert "\n" not in typed and typed == typed.strip()
    back = D.from_form(opts, {"x": typed})
    assert D.same(back, {"x": value}), (shown, back)


def _parsed_alike(a, b):  # a bool: a failure must not print a house's configuration
    return E.parse_config(D.resolve(a, _fake_secret)) == E.parse_config(D.resolve(b, _fake_secret))


def test_the_house_zones_round_trip_unchanged():
    storage = Path(__file__).parents[2] / ".storage"
    store = next((s for s in (storage / "vigie_alarm.config", storage / "vigie.config") if s.exists()), None)
    if store is None:
        pytest.skip("no Store of Vigie's in .storage")
    from vigie_core.messages import migrate

    saved = json.loads(store.read_text())["data"]["doc"]
    doc = D.current(saved)  # as the Store loads it
    assert _parsed_alike(migrate(saved)[0], doc) and D.same(D.load(D.render(doc)), doc)
    zones = node_at("zones")
    assert isinstance(D.form_value(zones, doc["zones"]), dict)
    new = D.with_changes(doc, {"zones": D.from_form(zones, D.form_value(zones, doc["zones"]))})
    assert json.dumps(new) == json.dumps(doc)


@pytest.mark.parametrize("before,after,path", [
    ({"summary": {"every": 120}}, {"summary": {"every": 120, "evry": 90}}, "summary"),  # a typo: refused at the save
    ({"notify": ["notify.a"]}, {"notify": ["notify.b"]}, "notify"),  # the short form
    ({"sounds": {"chime": {"siren": {}}}}, {"sounds": {"chime": {"siren": None}}}, "sounds.chime.siren"),
    ({"zones": {"a": {}, "b": {}}}, {"zones": {"b": {}, "a": {}}}, "zones"),  # the panel's order
    ({"zones": {"a": {"night": True}}}, {"zones": {"a": {"night": 1}}}, "zones"),
])
def test_no_difference_goes_unseen(before, after, path):
    """An empty answer means "nothing to save": it must never hide a change."""
    assert any(p == path or p.startswith(path) or path.startswith(p) for p in D.changed_paths(before, after))
    assert D.changed_paths(before, copy.deepcopy(before)) == set()


def test_the_order_of_settings_is_no_change():
    assert D.changed_paths({"summary": {"every": 1, "first_after": 2}}, {"summary": {"first_after": 2, "every": 1}}) == set()


def test_the_stuck_detection_settings_are_dropped():
    from vigie_core.messages import migrate

    raw = {"person_check": {"lock": 30, "stuck_reset_after": 60},
           "zones": {"salon": {"sensors": [{"entity": "binary_sensor.a", "check": "ai", "stuck_reload": True},
                                           {"entity": "binary_sensor.b"}]}}}
    out, changed = migrate(raw)
    assert changed and out == {"person_check": {"lock": 30}, "zones": {"salon": {"sensors": [
        {"entity": "binary_sensor.a", "check": "ai"}, {"entity": "binary_sensor.b"}]}}}
    assert migrate(out) == (out, False)
    assert migrate({"person_check": {"stuck_reset_after": 60}}) == ({}, True)


# --------------------------------------------------------------------------- one part as YAML

_DEMO = Path(__file__).resolve().parents[2] / "tools" / "vigie_ui" / "house" / "vigie.yaml"
PARTED = D.current(D.load(_DEMO.read_text()))


@pytest.mark.parametrize("path", D.part_paths(PARTED))
def test_a_part_saved_as_it_is_shown_changes_nothing(path):
    text = D.render_part(PARTED, path)
    key = path.rsplit(".", 1)[-1]
    first = next(ln for ln in text.split("\n") if not ln.startswith("# ") or ln.startswith(f"# {key}:"))
    assert first.removeprefix("# ").startswith(f"{key}:")
    assert D.same(D.current(D.with_part(PARTED, path, text)), PARTED)


def test_a_part_is_replaced_as_written():
    doc = {"alarm": {"entry": 30, "exit": {"away": 60}}, "zones": {"a": {"name": "A"}, "b": {"name": "B"}}}
    assert D.with_part(doc, "alarm.exit", "exit:\n  away: 90\n")["alarm"] == {"entry": 30, "exit": {"away": 90}}
    assert "exit" not in D.with_part(doc, "alarm.exit", "# exit:\n#   away: 90\n")["alarm"]
    assert list(D.with_part(doc, "zones", "zones:\n  b: {name: B}\n  a: {name: A}\n")["zones"]) == ["b", "a"]
    out = D.with_part(doc, "zones.a", "a:\n  name: New\n  camera: {image: camera.a}\n")
    assert out["zones"] == {"a": {"name": "New", "camera": {"image": "camera.a"}}, "b": {"name": "B"}}
    assert D.with_part(out, "zones.a.camera", "")["zones"]["a"] == {"name": "New"}
    assert D.with_part(doc, "zones.a", "a:\n")["zones"]["a"] == {}
    assert D.with_part(doc, "sounds.chime", "chime:\n  zigbee: null\n")["sounds"] == {"chime": {"zigbee": None}}
    assert doc["zones"]["a"] == {"name": "A"}  # a copy


@pytest.mark.parametrize("path, text, said", [
    ("zones.a", "c:\n  name: A\n", "zones.a: only a: goes here"), ("zones.a", "", "zones.a: its key a: is missing"),
    ("alarm.exit", "exit: {}\nentry: 3\n", "alarm.exit: only exit:"), ("alarm.exit", "- 1", "alarm.exit: expected its key"),
    ("alarm.exit", "exit: [", "alarm.exit: not valid YAML"), ("zones.c", "c: {}", "zones.c: no zones entry"), ("nope", "nope: 1", "nope: not a setting"),
])
def test_a_part_that_is_not_its_own_is_refused(path, text, said):
    with pytest.raises(C.ConfigError, match=said):
        D.with_part({"alarm": {}, "zones": {"a": {}}}, path, text)
