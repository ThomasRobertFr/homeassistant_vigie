"""The test alarm (drill.py) and simulated events inside a real Home Assistant (skipped without pytest-homeassistant-custom-component,
see docs/development.md): what it does and holds back, how it ends, and what something real does meanwhile."""

from __future__ import annotations

from datetime import timedelta

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import callback  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant_custom_component.common import async_fire_time_changed  # noqa: E402
from vigie_core.whatsapp import Incoming  # noqa: E402
from vigie_core.const import (T_CHECK, T_EXIT, T_GROUP_START, T_LEAVE, T_MESSAGE, T_SUMMARY,  # noqa: E402
                              T_TICK)
from test_config_store import VIGIE_YAML, _custom, _start  # noqa: E402,F401

from custom_components.vigie_alarm.core import TestMode  # noqa: E402

HOUSE = ("alarm: {exit: {night: 30}}\n" + VIGIE_YAML).replace("type: resident", "type: resident, presence: person.a").replace("night: false", "night: full").replace(
    "night: {zone: living}", "night: {zone: living, at: '22:00', wake_at: '07:00'}").replace(
    "    speakers:", """    camera: {image: camera.living, led: switch.living_led, privacy: {switch: switch.living_privacy}}
    sensors: [{entity: binary_sensor.living_person, kind: person, check: true}]
    speakers:""") + """\
blinds: cover.all
gemini: {api_key: KEY, strong: [strong-model], fast: [fast-model]}
whatsapp: {url: "http://waha:3000/", api_key: K, webhook_id: hook, hmac_key: secret, home: Home,
  alert_chats: ["1@g.us"], test_chat: "2@g.us"}
"""
DOOR, PERSON, ALARM = "binary_sensor.front_door", "binary_sensor.living_person", "alarm_control_panel.vigie"
SIREN, SHUTTER, LED = "switch.siren_1_alarm", "switch.living_privacy", "switch.living_led"
LOUD = {"tts.speak", "media_player.play_media", "cover.close_cover", "light.turn_off", "light.turn_on"}


@pytest.fixture
async def house(hass, hass_storage, monkeypatch):
    """Vigie running, disarmed, the camera private. `calls`: (service, entity ids, data) of every device's service."""
    from custom_components.vigie_alarm.capture import CaptureMixin
    from custom_components.vigie_alarm.whatsapp import WhatsAppMixin

    async def no_loop(*_a, **_k):
        """The capture's endless loops: async_block_till_done would wait for them."""

    monkeypatch.setattr(CaptureMixin, "_capture_loop", no_loop)
    monkeypatch.setattr(CaptureMixin, "_watch_loop", no_loop)
    monkeypatch.setattr(WhatsAppMixin, "whatsapp_check", no_loop)
    calls, posts, events = [], [], []

    async def service(call):
        ids = call.data.get("entity_id") or []
        ids = [ids] if isinstance(ids, str) else list(ids)
        calls.append((f"{call.domain}.{call.service}", ids, dict(call.data)))
        if call.domain == "switch":
            for e in ids:
                hass.states.async_set(e, call.service.removeprefix("turn_"))

    for ent, state in {"person.a": "home", DOOR: "off", PERSON: "off", SHUTTER: "on", LED: "off", SIREN: "off",
                       "light.lamp": "on"}.items():
        hass.states.async_set(ent, state)
    await _start(hass, hass_storage, HOUSE)
    for n in (*LOUD, "switch.turn_on", "switch.turn_off", "select.select_option", "number.set_value",
              "media_player.volume_set", "media_player.media_stop", "notify.mobile_app_phone"):
        hass.services.async_register(*n.split("."), service)
    v = hass.data["vigie_alarm"]
    v.use_test_mode(TestMode(True, "none"))

    class Waha:
        async def send_text(self, chat, text):
            posts.append((chat, text))

    async def nobody(room, _folder, why=None, seen=()):
        return room, None, {"frames": [], "why": why}

    v.waha = Waha()
    monkeypatch.setattr(v, "_check_room_capped", nobody)  # no camera, no vision model
    monkeypatch.setattr(v, "_door_event", lambda *_: None)  # nor a door's pictures (8 s)
    hass.bus.async_listen("vigie_alarm_event", callback(lambda e: events.append(e.data)))
    yield v, calls, posts, events
    if "vigie_alarm" in hass.data:
        hass.data["vigie_alarm"].stop()


async def _drill(hass, v, **data):
    await hass.services.async_call("vigie_alarm", "test_alarm", {"action": "start", **data}, blocking=True)
    await hass.async_block_till_done()
    assert v.drill is not None and v.engine.state == "triggered"


async def _later(hass, seconds):
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


def _devices(calls):
    """What was done in the house, other than the camera's shutter and the phone's notifications."""
    return {(name, *ids) for name, ids, _ in calls if ids != [SHUTTER] and name != "notify.mobile_app_phone"}


def _over(v):
    """No trace of the test alarm in the engine, its capture and its timers."""
    e = v.engine
    assert v.drill is None and e.id_prefix == "incident_" and e.incident is None and e.capture is None
    assert v.incident_capture() is None
    assert not {"drill_end", T_TICK, T_CHECK, T_SUMMARY, T_MESSAGE, T_GROUP_START} & set(v._timers), v._timers


async def _nothing():
    """A person check that does nothing."""


async def test_a_real_alarm_does_all_a_test_alarm_holds_back(hass, house):
    """The control of the next test: the same house, the same commands, carried out."""
    v, calls, posts, _ = house
    v.use_test_mode(TestMode(False))
    await v.alarm_request("arm", "armed_away", by="Alice")
    await v.handle(v.engine.timer_fired(T_EXIT))
    await v.alarm_request("trigger", reason="test")
    await hass.async_block_till_done()
    done = _devices(calls)
    assert {("switch.turn_on", SIREN), ("switch.turn_on", LED), ("cover.close_cover", "cover.all"),
            ("light.turn_off", "light.lamp")} <= done
    assert any(d[0] == "tts.speak" for d in done)
    await v.handle(v.engine.timer_fired(T_GROUP_START))
    await hass.async_block_till_done()
    assert [c for c, _ in posts] == ["1@g.us"]


async def test_a_test_alarm_checks_and_notifies_and_touches_nothing(hass, house, monkeypatch):
    from vigie_core.prompts import RoomCheck

    v, calls, posts, events = house

    async def someone(room, _folder, why=None, seen=()):
        return room, RoomCheck(human=True, confidence=0.9, description="a man", burglary=False, changes="", model="m"), {
            "frames": ["/x.jpg"], "why": why}

    monkeypatch.setattr(v, "_check_room_capped", someone)
    await _drill(hass, v)
    folder = v.engine.incident
    assert folder.startswith("drill_") and v.drill["incident"] == folder == v.incident_capture()["folder"]
    assert hass.states.get(SHUTTER).state == "off"  # open: the pictures aren't black
    alarm = hass.states.get(ALARM)
    assert alarm.state == "disarmed" and alarm.attributes["test_alarm"]
    saved = v._data_to_save()
    assert saved["alarm"]["state"] == "disarmed" and saved["incident"] is None and saved["drill"]["incident"] == folder
    await v.handle(v.engine.timer_fired(T_GROUP_START))
    await v.handle(v.engine.timer_fired(T_MESSAGE))
    await v.handle(v.engine.timer_fired(T_TICK))
    await hass.async_block_till_done()
    assert _devices(calls) == set()
    assert [c for c, _ in posts] == ["2@g.us"] and posts[0][1].startswith("🧪")  # the test chat, never the groups
    phone = [d for name, _, d in calls if name == "notify.mobile_app_phone"]
    assert any("a man" in d["message"] for d in phone)  # the check's result
    assert all(d["title"].startswith("🧪") and "actions" not in d["data"] for d in phone), phone
    assert [(e["type"], e["test_alarm"]) for e in events[:4]] == [
        ("test_alarm", True), ("arming", True), ("armed", True), ("triggered", True)]


async def test_a_test_alarm_is_refused_unless_disarmed(hass, house):
    v, *_ = house
    await v.alarm_request("arm", "armed_night", by="Alice")
    state = v.engine.state
    await v.drill_start()
    assert v.drill is None and v.engine.state == state != "disarmed"


async def test_a_test_alarm_waits_for_the_house_to_arm(hass, house):
    """The last resident just left: a test alarm would take the departure's timer, and the house would stay disarmed."""
    v, calls, _, events = house
    hass.states.async_set("person.a", "not_home")
    await hass.async_block_till_done()
    assert T_LEAVE in v._timers
    await v.drill_start()
    await hass.async_block_till_done()
    assert v.drill is None and v.engine.state == "disarmed"
    assert any("arms soon" in d["message"] for name, _, d in calls if name == "notify.mobile_app_phone")
    await _later(hass, v.cfg.arming.leave_after + 1)
    assert (v.engine.state, v.engine.arm_mode) == ("arming", "armed_away")
    await _later(hass, v.cfg.alarm.exit["armed_away"] + 1)
    assert v.engine.state == "armed_away"


async def test_a_test_alarm_starts_once_someone_is_back(hass, house):
    v, *_ = house
    for state in ("not_home", "home"):
        hass.states.async_set("person.a", state)
        await hass.async_block_till_done()
    await _drill(hass, v)


@pytest.mark.parametrize("how", ["service", "whatsapp", "card", "panel"])
async def test_a_visit_ends_the_test_alarm(hass, house, how):
    """The house is really disarmed: the visit has nothing to keep quiet, and nothing is left armed after it."""
    v, calls, *_ = house
    await _drill(hass, v)
    if how == "service":
        await hass.services.async_call("vigie_alarm", "visit", {"action": "start", "minutes": 30, "source": "button"}, blocking=True)
    elif how == "whatsapp":
        assert not await v.set_quiet("visit", until=None, chat="2@g.us", source="WhatsApp, Alice")
    elif how == "card":
        assert not await v.start_visit("card", "NFC card")
    else:
        assert not await v.set_quiet("visit", source="panel")
    await hass.async_block_till_done()
    _over(v)
    assert v.engine.state == "disarmed" and not v.quiet.visit and not v.engine.visitor
    assert hass.states.get(ALARM).state == "disarmed" and hass.states.get(SHUTTER).state == "on"
    assert _devices(calls) - {("switch.turn_off", SIREN)} == set()


@pytest.mark.parametrize("how", ["time", "stop", "whatsapp"])
async def test_a_test_alarm_ends(hass, house, how):
    v, calls, _, events = house
    await _drill(hass, v, minutes=2)
    if how == "time":
        await _later(hass, 121)
    elif how == "stop":
        await hass.services.async_call("vigie_alarm", "test_alarm", {"action": "stop"}, blocking=True)
    else:
        await v._wa_message(Incoming("1", "2@g.us", "33600000000@c.us", "stop", "Alice"))
    await hass.async_block_till_done()
    _over(v)
    assert v.engine.state == "disarmed"
    assert hass.states.get(SHUTTER).state == "on" and "test_alarm" not in hass.states.get(ALARM).attributes
    assert _devices(calls) - {("switch.turn_off", SIREN)} == set()
    over = [e for e in events if e["type"] == "test_alarm"][-1]
    assert over["on"] is False and over["reason"].startswith({"time": "time over", "stop": "stopped", "whatsapp": "'stop'"}[how])
    assert [e["test_alarm"] for e in events if e["type"] == "disarmed"] == [True]


async def _real_alarm(hass, v, calls, events, mode):
    """After a test alarm something real ended: the alarm arms at the end of its exit delay, and goes off for real."""
    _over(v)
    v.use_test_mode(TestMode(False))
    assert (v.engine.state, v.engine.arm_mode) == ("arming", mode) and T_EXIT in v._timers
    assert hass.states.get(ALARM).state == "arming"
    assert [e["test_alarm"] for e in events if e["type"] == "arming"] == [True, False]
    calls.clear()
    await _later(hass, v.cfg.alarm.exit[mode] + 1)
    assert v.engine.state == mode
    await v.alarm_request("trigger", reason="test")
    await hass.async_block_till_done()
    assert v.engine.incident.startswith("incident_") and ("switch.turn_on", SIREN) in _devices(calls)


async def test_an_arming_ends_the_test_alarm(hass, house):
    v, calls, _, events = house
    await _drill(hass, v)
    await hass.services.async_call("alarm_control_panel", "alarm_arm_away", {"entity_id": ALARM}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get(SHUTTER).state == "off"  # the arming's request, after the test alarm's end closed it
    await _real_alarm(hass, v, calls, events, "armed_away")


async def test_a_departure_ends_the_test_alarm_and_arms(hass, house):
    v, calls, _, events = house
    await _drill(hass, v)
    hass.states.async_set("person.a", "not_home")
    await hass.async_block_till_done()
    _over(v)
    assert v.engine.state == "disarmed" and T_LEAVE in v._timers
    await _later(hass, v.cfg.arming.leave_after + 1)
    await _real_alarm(hass, v, calls, events, "armed_away")


async def test_the_night_ends_the_test_alarm_and_arms(hass, house):
    v, calls, _, events = house
    await _drill(hass, v)
    v._time_cb(v.engine.night_time)(None)  # night.at
    await hass.async_block_till_done()
    await _real_alarm(hass, v, calls, events, "armed_night")


async def test_a_trigger_request_ends_the_test_alarm_only(hass, house):
    """The house is disarmed: asked for the alarm, it does what it does without a test alarm, nothing."""
    v, calls, *_ = house
    await _drill(hass, v)
    await hass.services.async_call("alarm_control_panel", "alarm_trigger", {"entity_id": ALARM}, blocking=True)
    await hass.async_block_till_done()
    _over(v)
    assert v.engine.state == "disarmed" and _devices(calls) - {("switch.turn_off", SIREN)} == set()


async def test_a_door_and_a_person_are_part_of_the_test_alarm(hass, house):
    """Someone home moves about: signs of the test alarm's alarm, which goes on. The house stays disarmed."""
    v, calls, _, events = house
    await _drill(hass, v)
    hass.states.async_set(DOOR, "on")
    hass.states.async_set(PERSON, "on")
    await hass.async_block_till_done()
    assert v.drill is not None and v.engine.state == "triggered"
    assert [(e["zone"], e["then"], e["test_alarm"]) for e in events if e["type"] == "detection"] == [("living", "check", True)]
    assert [(e["what"], e["test_alarm"]) for e in events if e["type"] == "sign"] == [("contact", True)]
    assert hass.states.get(ALARM).state == "disarmed" and _devices(calls) == set()
    await v.drill_stop()
    await v.alarm_request("arm", "armed_away", by="Alice")
    await _later(hass, v.cfg.alarm.exit["armed_away"] + 1)
    assert v.engine.bypassed == [DOOR]  # the real alarm knows the door is open


async def test_a_restart_ends_the_test_alarm_and_closes_the_camera(hass, house):
    v, calls, *_ = house
    await _drill(hass, v)
    assert hass.states.get(SHUTTER).state == "off"
    entry = hass.config_entries.async_entries("vigie_alarm")[0]
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    v = hass.data["vigie_alarm"]
    _over(v)
    assert v.engine.state == "disarmed" and hass.states.get(ALARM).state == "disarmed" and v._drill_leftover
    await _later(hass, 61)
    assert hass.states.get(SHUTTER).state == "on" and v._drill_leftover is None
    assert v._data_to_save()["drill"] is None and _devices(calls) - {("switch.turn_off", SIREN)} == set()


@pytest.mark.parametrize("on", ["test_alarm", "triggered"])
@pytest.mark.parametrize("what", ["arming", "departure", "stop"])
async def test_something_real_as_the_test_alarm_starts(hass, house, what, on):
    """On the test alarm's first event, or on its alarm's, before its commands are carried out: the test alarm is over,
    none of them are, and the real alarm goes on."""
    v, calls, _, events = house

    async def act():
        if what == "arming":
            await v.alarm_request("arm", "armed_away", by="Alice")
        elif what == "departure":
            hass.states.async_set("person.a", "not_home")
        else:
            await v.drill_stop()

    @callback
    def at_start(event):
        if event.data["type"] == on and event.data.get("on", True):
            hass.async_create_task(act())

    hass.bus.async_listen("vigie_alarm_event", at_start)
    await v.drill_start()
    await hass.async_block_till_done()
    _over(v)
    assert v.engine.state == ("arming" if what == "arming" else "disarmed")
    assert on == "triggered" or "triggered" not in [e["type"] for e in events]
    assert {"cover.close_cover", "light.turn_off"}.isdisjoint(name for name, *_ in calls)
    assert not any("Intrusion" in d.get("message", "") for name, _, d in calls if name == "tts.speak")
    assert {T_EXIT, T_LEAVE} & set(v._timers) == {"arming": {T_EXIT}, "departure": {T_LEAVE}, "stop": set()}[what]
    if what == "arming":
        v.use_test_mode(TestMode(False))
        await _later(hass, v.cfg.alarm.exit["armed_away"] + 1)
        await v.alarm_request("trigger", reason="test")
        await hass.async_block_till_done()
        assert v.engine.incident.startswith("incident_") and ("switch.turn_on", SIREN) in _devices(calls)


# ---- the noise, and what is only possible in test mode

@pytest.mark.parametrize("noise, siren, voice", [("none", False, False), ("voice", False, True), ("quiet", True, True)])
async def test_a_test_alarm_makes_the_noise_of_test_mode(hass, house, noise, siren, voice):
    v, calls, posts, _ = house
    v.use_test_mode(TestMode(True, noise))
    await _drill(hass, v)
    done = _devices(calls)
    assert (("switch.turn_on", SIREN) in done, any(n == "tts.speak" for n, *_ in done)) == (siren, voice)
    said = [d["message"] for n, _, d in calls if n == "tts.speak"]
    assert not any("arm" in x.lower() and "alarm" not in x.lower() for x in said), said  # neither armed nor arming
    assert not {n for n, *_ in done} & {"cover.close_cover", "light.turn_off", "light.turn_on"}
    calls.clear()
    await v.drill_stop()
    await hass.async_block_till_done()
    _over(v)
    assert (("switch.turn_off", SIREN) in _devices(calls)) is siren and not any(n == "tts.speak" for n, *_ in calls)


async def test_a_test_alarm_needs_test_mode_and_ends_with_it(hass, house):
    v, calls, *_ = house
    v.use_test_mode(TestMode(False))
    await hass.services.async_call("vigie_alarm", "test_alarm", {"action": "start"}, blocking=True)
    await hass.async_block_till_done()
    assert v.drill is None and v.engine.state == "disarmed"
    assert any("test mode is off" in d["message"] for n, _, d in calls if n == "notify.mobile_app_phone")
    v.use_test_mode(TestMode(True, "quiet"))
    await hass.services.async_call("vigie_alarm", "test_alarm", {"action": "start"}, blocking=True)
    assert v.drill is not None
    calls.clear()
    await v.set_test_mode(False)
    await hass.async_block_till_done()
    _over(v)
    assert ("switch.turn_off", SIREN) in _devices(calls) and ("switch.turn_on", SIREN) not in _devices(calls)


async def _arm_away(v):
    await v.alarm_request("arm", "armed_away", by="Alice")
    await v.handle(v.engine.timer_fired(T_EXIT))


async def test_an_event_is_only_simulated_in_test_mode(hass, house, for_real):
    from homeassistant.exceptions import ServiceValidationError

    v, *_ = house
    await _arm_away(v)
    with pytest.raises(ServiceValidationError, match="only in test mode"):
        await hass.services.async_call("vigie_alarm", "simulate", {"scenario": "contact_open"}, blocking=True)
    assert v.engine.state == "armed_away"


def _phone(calls):
    return {d["data"].get("tag"): d for n, _, d in calls if n == "notify.mobile_app_phone" and d["title"]}


async def test_what_follows_a_simulated_event_is_marked(hass, house):
    """The countdown, then the alarm its timer sets off, with their buttons; not what is asked for afterwards."""
    v, calls, posts, _ = house
    await _arm_away(v)
    await hass.async_block_till_done()
    calls.clear()
    await hass.services.async_call("vigie_alarm", "simulate", {"scenario": "contact_open"}, blocking=True)
    await hass.async_block_till_done()
    assert v.engine.state == "pending"
    phone = _phone(calls)
    assert all(d["title"].startswith("🧪") for d in phone.values()) and any(d["data"].get("actions") for d in phone.values()), phone
    await _later(hass, v.cfg.alarm.entry + 1)
    assert v.engine.state == "triggered"
    n = _phone(calls)["vigie_triggered"]
    assert n["title"].startswith("🧪") and n["message"].endswith("\nTest mode: nothing sounds.")
    calls.clear()
    await v.alarm_request("disarm", by="Alice")
    await hass.async_block_till_done()
    assert _phone(calls) and not any(d["title"].startswith("🧪") for d in _phone(calls).values())


async def test_a_real_alarm_in_test_mode_is_not_marked_and_the_groups_not_told(hass, house):
    v, calls, posts, _ = house
    await _arm_away(v)
    hass.states.async_set(DOOR, "on")
    await hass.async_block_till_done()
    await _later(hass, v.cfg.alarm.entry + 1)
    n = _phone(calls)["vigie_triggered"]
    assert not n["title"].startswith("🧪") and "Test mode: nothing sounds." in n["message"]
    assert "VIGIE_ITS_ME" in [a["action"] for a in n["data"]["actions"]]
    await v.handle(v.engine.timer_fired(T_GROUP_START))
    await hass.async_block_till_done()
    assert [c for c, _ in posts] == ["2@g.us"]


# ---- vigie_alarm.trigger: a real alarm, from any state (the engine's part: test_trigger_service.py)

@pytest.fixture
def for_real(house):
    house[0].use_test_mode(TestMode(False))


async def _trigger(hass, reason="Panic button"):
    await hass.services.async_call("vigie_alarm", "trigger", {"reason": reason}, blocking=True)
    await hass.async_block_till_done()


async def test_the_trigger_service_while_disarmed(hass, house, for_real):
    v, calls, posts, events = house
    await _trigger(hass)
    alarm = hass.states.get(ALARM)
    assert alarm.state == "triggered" and alarm.attributes["trigger_reason"] == "Panic button"
    assert alarm.attributes["arm_mode"] is None
    assert hass.states.get("binary_sensor.vigie_lockdown").state == "off"  # people are home: the buttons work
    done = _devices(calls)
    assert ("switch.turn_on", SIREN) in done and not {name for name, *_ in done} & (LOUD - {"tts.speak", "media_player.play_media"}), done
    assert hass.states.get(SHUTTER).state == "off" and v.incident_capture() is not None
    phone = [d for name, _, d in calls if name == "notify.mobile_app_phone"]
    assert [d["message"] for d in phone if d["data"].get("tag") == "vigie_triggered"] == ["Panic button"]
    assert T_GROUP_START not in v._timers
    hass.bus.async_fire("mobile_app_notification_action", {"action": "VIGIE_TELL_GROUPS"})
    await hass.async_block_till_done()
    assert [c for c, _ in posts] == ["1@g.us"] and "Panic button" in posts[0][1]
    assert not await v.set_quiet("visit", source="Cleaner")  # a visit doesn't stop it
    assert v.engine.state == "triggered"
    await v.handle(v.engine.timer_fired("alarm_trigger_end"))
    await hass.async_block_till_done()
    assert hass.states.get(ALARM).state == "disarmed" and v.incident_capture() is None and len(posts) == 1
    phone = [d for name, _, d in calls if name == "notify.mobile_app_phone"]
    assert any(d["data"].get("tag") == "vigie_incident_over" for d in phone), phone
    assert [e["type"] for e in events if e["type"] in ("triggered", "alarm_over", "disarmed")] == ["triggered", "alarm_over"]


async def test_the_trigger_service_ends_a_test_alarm_and_is_real(hass, house):
    v, calls, *_ = house
    v.use_test_mode(TestMode(True, "quiet"))
    await _drill(hass, v)
    await _trigger(hass)
    sirens = [name for name, ids, _ in calls if ids == [SIREN]]
    assert sirens[-1] == "switch.turn_on"  # the end of the test doesn't stop the real alarm's sirens
    assert v.drill is None and hass.states.get(ALARM).state == "triggered"
    assert v.engine.unarmed_alarm and ("switch.turn_on", SIREN) in _devices(calls)


async def test_the_trigger_service_needs_a_reason_and_an_admin(hass, house, hass_read_only_user):
    import probatio as vol
    from homeassistant.core import Context
    from homeassistant.exceptions import Unauthorized

    v, *_ = house
    with pytest.raises(vol.Invalid):
        await _trigger(hass, "  ")
    with pytest.raises(Unauthorized):
        await hass.services.async_call("vigie_alarm", "trigger", {"reason": "x"}, blocking=True,
                                       context=Context(user_id=hass_read_only_user.id))
    assert v.engine.state == "disarmed"


async def test_the_trigger_service_during_a_visit(hass, house, for_real):
    """It ends the visit, and the alarm is that of the mode the house is armed in."""
    v, calls, *_ = house
    await v.alarm_request("arm", "armed_away", by="Alice")
    await v.handle(v.engine.timer_fired(T_EXIT))
    assert await v.set_quiet("visit", source="Cleaner")
    await hass.async_block_till_done()
    calls.clear()
    await _trigger(hass)
    assert not v.quiet.visit and hass.states.get(ALARM).state == "triggered"
    assert ("switch.turn_on", SIREN) in _devices(calls) and hass.states.get("binary_sensor.vigie_lockdown").state == "on"


async def test_the_trigger_service_during_a_night_alarm(hass, house, for_real):
    v, calls, *_ = house
    await v.alarm_request("arm", "armed_night", by="Alice")
    await v.handle(v.engine.timer_fired(T_EXIT))
    await v.alarm_request("trigger", reason="window")
    await hass.async_block_till_done()
    await _trigger(hass)  # it goes off already
    assert hass.states.get(ALARM).attributes["trigger_reason"] == "window" and T_GROUP_START not in v._timers
