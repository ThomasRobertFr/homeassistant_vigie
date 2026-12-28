"""Wrong configurations a glance doesn't show: each is refused (or read as meant), never misread silently."""

import copy

import pytest

import vigie_core as E  # noqa: E402 - loaded by conftest.py
from test_engine import RAW, WINDOW
from vigie_core import document as D
from vigie_core.service_options import message_speakers


def raw_with(change=None, **top):
    raw = {**copy.deepcopy(RAW), **top}
    if change:
        change(raw)
    return raw


def refused(raw, match):
    with pytest.raises(E.ConfigError, match=match):
        E.parse_config(raw)


# --------------------------------------------------------------------------- true or false

def test_a_text_is_not_true_or_false():
    refused(raw_with(lambda r: r["zones"]["kitchen"]["contacts"][0].update(main="false")),
            r"zones\.kitchen\.contacts\[0\]\.main: true or false")
    refused(raw_with(visits={"card": "no"}), "visits.card: true or false")
    refused(raw_with(visits={"card": 1}), "visits.card: true or false")


def test_an_empty_true_or_false_is_its_default():
    raw = raw_with()
    raw["zones"]["living"]["camera"] = {"image": "camera.living", "capture": None}
    raw["zones"]["kitchen"]["contacts"][0]["main"] = None
    cfg = E.parse_config(raw)
    assert cfg.capture.rooms == ("living",)
    assert WINDOW in cfg.other_contacts


# --------------------------------------------------------------------------- lists of entities

def test_one_entity_is_a_list_of_one():
    cfg = E.parse_config(raw_with(lights={"exclude": "light.porch", "ignore_automations": "automation.holiday_lights"}))
    assert cfg.lights.exclude == ("light.porch",) and cfg.lights.ignore_parents == ("automation.holiday_lights",)
    assert E.light_watched(cfg, "light.hall") and not E.light_watched(cfg, "light.porch")
    cfg = E.parse_config(raw_with(lights={"exclude": "*_floodlight"}))
    assert E.light_watched(cfg, "light.hall") and not E.light_watched(cfg, "light.garden_floodlight")
    assert E.parse_config(raw_with(lights={"exclude": None, "ignore_automations": []})).lights == E.Lights()


@pytest.mark.parametrize("exclude", ["*", ["*"], ["porch"], ["light.deco_*"], {"light.porch": True}, [["light.porch"]]])
def test_a_light_to_exclude_is_an_entity_or_a_suffix(exclude):
    refused(raw_with(lights={"exclude": exclude}), r"lights\.exclude: .* is not an entity or \*suffix")


def test_an_automation_to_ignore_is_an_entity():
    refused(raw_with(lights={"ignore_automations": ["*_lights"]}), r"lights\.ignore_automations: .* is not an entity")


# --------------------------------------------------------------------------- zone keys and what they name

@pytest.mark.parametrize("order", [("hall", "hall_2"), ("hall_2", "hall")])
def test_two_sirens_never_share_a_key(order):
    zones = {"hall": {"sirens": ["switch.a_alarm", "switch.b_alarm"]}, "hall_2": {"sirens": ["switch.c_alarm"]}}
    raw = raw_with(lambda r: r["zones"].update({k: zones[k] for k in order}))
    refused(raw, rf"zones\.{order[1]}\.sirens: .*'hall_2'.*zone (hall|hall_2)\b")
    raw["zones"]["hall_2"]["sirens"] = ["media_player.c"]  # a speaker has no key
    assert E.parse_config(raw).sirens["hall_2"].entity == "switch.b_alarm"


@pytest.mark.parametrize("key", ["entrée", "séjour_2", "cour²", "2", 2, "a-b", "a b", "", "Hall"])
def test_a_zone_key_makes_an_entity_id(key):
    refused(raw_with(lambda r: r["zones"].update({key: {}})), "a zone key is lowercase letters without accents")
    E.parse_config(raw_with(lambda r: r["zones"].update({"room_2": {}, "2nd_floor": {}})))


def test_a_zone_named_garden_keeps_its_own_speakers():
    raw = raw_with()
    raw["zones"]["garden"] = {"speakers": ["media_player.terrace"], "sirens": ["media_player.garden_cam"]}
    entities = lambda cfg, says: [s.entity for c in says for s in cfg.speakers_of(c.speaker)]  # noqa: E731
    cfg = E.parse_config({**raw, "messages": {"tamper": {"speakers": ["garden"]}}})  # no garden watch: the zone
    assert entities(cfg, cfg.say("intrusion", ["living", "garden"])) == ["media_player.living", "media_player.terrace"]
    assert entities(cfg, cfg.say("tamper", ["living"], name="X")) == ["media_player.terrace"]
    assert message_speakers(cfg) == ["living", "bedroom", "garden"] and cfg.speaker_key("garden") == "garden"
    # with one, the zone still has its own; "garden" as someone writes it is the warning's speakers
    cfg = E.parse_config({**raw, "garden": {"zone": "garden"}, "messages": {"tamper": {"speakers": ["garden"]}}})
    assert entities(cfg, cfg.say("intrusion", ["living", "garden"])) == ["media_player.living", "media_player.terrace"]
    assert entities(cfg, cfg.say("garden_warning", [E.GARDEN_SPEAKER])) == ["media_player.garden_cam"]
    assert entities(cfg, cfg.say("tamper", ["living"], name="X")) == ["media_player.garden_cam"]
    assert message_speakers(cfg) == ["living", "bedroom", "garden"] and cfg.speaker_key("garden") == E.GARDEN_SPEAKER


# --------------------------------------------------------------------------- a section that is there is on

@pytest.mark.parametrize("section, match", [
    ("garden", "garden.zone: missing"), ("whatsapp", "whatsapp.url: missing"), ("gemini", "gemini.api_key: missing"),
    ("openai", "openai.strong: at least one model")])
def test_a_section_without_what_it_needs_is_refused(section, match):
    refused(raw_with(**{section: {}}), match)
    assert E.parse_config(raw_with(**{section: None})) == E.parse_config(raw_with())  # null: off


def test_a_section_whose_settings_are_all_optional_may_be_empty():
    for section in ("drive", "vacation", "visits", "capture", "summary", "tamper", "lights", "sounds"):
        E.parse_config(raw_with(**{section: {}}))


# --------------------------------------------------------------------------- sounds

def test_the_night_sirens_are_never_longer_than_their_sound():
    raw = raw_with(sounds={"alarm": {"zigbee": {"duration": 120}}})  # no camera in this house
    raw["night"] = {**raw["night"], "sirens_for": 180}
    refused(raw, "night.sirens_for must be <= sounds.alarm.zigbee.duration")
    raw["night"]["sirens_for"] = 120
    E.parse_config(raw)


# --------------------------------------------------------------------------- codes

def test_a_code_without_quotes_is_refused_and_never_shown():
    code = D.load("code: 012345")["code"]
    assert code == 5349  # what YAML makes of it: the keypad would refuse 012345
    for bad in (code, 1234, 12.5, True):
        with pytest.raises(E.ConfigError, match=r"^access\[1\]\.code: put the code in quotes") as err:
            E.parse_config(raw_with(access=[{"name": "Alice", "type": "resident", "code": "1234"}, {"name": "Bob", "type": "resident", "code": bad}]))
        assert str(bad) not in str(err.value)
    cfg = E.parse_config(raw_with(access=[{"name": "Alice", "type": "resident", "code": D.load('"012345"')}]))
    assert cfg.access[0].code == "012345"
