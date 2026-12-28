"""Fire and leaks inside a real Home Assistant (skipped without pytest-homeassistant-custom-component): what they share
with the alarm (the sirens, the capture, the cameras' privacy), the filters that don't apply to them, a restart."""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import Context  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant_custom_component.common import async_fire_time_changed  # noqa: E402
from test_config_store import VIGIE_YAML, _custom, _start  # noqa: E402,F401

from custom_components.vigie_alarm.capture import CaptureMixin  # noqa: E402
from custom_components.vigie_alarm.core import Say, TestMode  # noqa: E402

SMOKE, LEAK, MAINS, SIREN = "binary_sensor.smoke", "binary_sensor.leak", "switch.water_main", "switch.siren_1_alarm"
HOUSE = VIGIE_YAML.replace("summary:", """  bedroom:
    night: "off"
    sirens: [switch.siren_2_alarm]
    detectors: [{entity: binary_sensor.smoke, hazard: fire, name: Bedroom}]
  yard:
    camera: {image: camera.yard}
    detectors: [{entity: binary_sensor.leak, hazard: leak}]
hazards:
  leak:
    warn_default: {}
    shut_off: [{entity: switch.water_main, retry_every: 2}]
summary:""")


@pytest.fixture
async def house(hass, hass_storage, monkeypatch):
    """Vigie running with its detectors clear; `calls`: (service, entity or title, data) of every device's."""
    from custom_components.vigie_alarm import sirens

    calls = []
    monkeypatch.setattr(sirens, "TARGET_CAP", 5)

    async def nothing(*_):  # the capture's loops never end: its incidents are what is looked at here
        return None

    monkeypatch.setattr(CaptureMixin, "_capture_loop", nothing)
    monkeypatch.setattr(CaptureMixin, "_watch_loop", nothing)
    for e in ("binary_sensor.front_door", SMOKE, LEAK):
        hass.states.async_set(e, "off")
    for e in (MAINS, SIREN, "switch.siren_2_alarm"):
        hass.states.async_set(e, "on" if e == MAINS else "off")
    await _start(hass, hass_storage, HOUSE)

    def service(name):
        async def run(call):
            what = call.data.get("entity_id") or call.data.get("title") or call.data.get("message")
            calls.append((name, what[0] if isinstance(what, list) else what, dict(call.data)))
        hass.services.async_register(*name.split("."), run)

    for n in ("switch.turn_on", "switch.turn_off", "select.select_option", "number.set_value", "media_player.volume_set",
              "tts.speak", "notify.mobile_app_phone", "light.turn_off"):
        service(n)
    v = hass.data["vigie_alarm"]
    v.use_test_mode(TestMode(False))
    yield v, calls
    if "vigie_alarm" in hass.data:
        hass.data["vigie_alarm"].stop()


async def _settle(hass):
    """The hazards' and the alarm's commands are done (async_block_till_done would wait for the capture, endless)."""
    v = hass.data["vigie_alarm"]
    calm = 0
    async with asyncio.timeout(10):
        while calm < 5:
            await asyncio.sleep(0.02)
            busy = v._hazard_lock.locked() or v.sirens._lock.locked() or any(not t.done() for t in v._privacy_tasks.values())
            calm = 0 if busy else calm + 1


async def _set(hass, entity, state):
    hass.states.async_set(entity, state)
    await _settle(hass)


def _switched(calls, entity):
    return [n.rsplit("_", 1)[1] for n, e, _ in calls if e == entity and n.startswith("switch.turn")]


async def _go_off(v):
    await v.alarm_request("arm", "armed_away", by="Alice")
    await v.handle(v.engine.timer_fired("alarm_exit"))
    await v.alarm_request("trigger", reason="test")


async def test_a_fire_while_disarmed(hass, house):
    v, calls = house
    await _set(hass, SMOKE, "on")
    assert v.engine.state in (None, "disarmed")
    assert _switched(calls, SIREN) == _switched(calls, "switch.siren_2_alarm") == ["on"]  # the bedroom's too
    note = next(d for n, _, d in calls if n == "notify.mobile_app_phone")
    assert note["data"]["channel"] == "alarm_stream" and note["data"]["actions"][0]["action"] == "VIGIE_HAZARD_SEEN"
    state = hass.states.get("binary_sensor.vigie_hazard_fire")
    assert state.state == "on" and state.attributes["warning"] and state.attributes["labels"] == ["Bedroom"]
    session = v.sessions.sessions[-1]
    assert session["kind"] == "hazard" and session["name"] == "Smoke" and v.sessions.active is None
    assert v._capture["hazard"]["folder"] == v.hazards.record and v._capture["incident"] is None
    hass.bus.async_fire("mobile_app_notification_action", {"action": "VIGIE_HAZARD_SEEN"})
    await _settle(hass)
    assert _switched(calls, SIREN) == ["on", "off"] and v._capture["hazard"] is not None
    assert hass.states.get("binary_sensor.vigie_hazard_fire").attributes["warning"] is False


async def test_anyone_may_say_seen_from_the_dashboard(hass, house, hass_read_only_user):
    v, _ = house
    hass_read_only_user.groups = []
    hass_read_only_user.mock_policy({"entities": {"entity_ids": {"button.vigie_hazard_seen": {"control": True}}}})
    await _set(hass, SMOKE, "on")
    await hass.services.async_call("button", "press", {"entity_id": "button.vigie_hazard_seen"}, blocking=True,
                                   context=Context(user_id=hass_read_only_user.id))
    await _settle(hass)
    assert v.hazards.warning() == [] and not v.hazards.sirens_on


async def test_a_disarm_ends_the_alarm_not_the_fire(hass, house):
    v, calls = house
    await _set(hass, SMOKE, "on")
    await _go_off(v)
    await _settle(hass)
    assert v._capture["incident"]["folder"].startswith("incident_") and v._capture["hazard"]["folder"].startswith("hazard_")
    calls.clear()
    await v.alarm_request("disarm", by="Vigie", how="home")  # nobody typed a code
    await _settle(hass)
    assert v.engine.state == "disarmed" and v._capture["incident"] is None and v._capture["hazard"] is not None
    assert "off" not in _switched(calls, SIREN) and v.hazards.sirens_on
    await v.alarm_request("disarm", by="Alice", how="code")  # a code: seen
    await _settle(hass)
    assert _switched(calls, SIREN)[-1] == "off" and not v.hazards.sirens_on


async def test_seen_leaves_an_intrusions_sirens_on(hass, house):
    v, calls = house
    await _set(hass, SMOKE, "on")
    await _go_off(v)
    calls.clear()
    v.hazard_seen()
    await _settle(hass)
    assert "off" not in _switched(calls, SIREN) and v.engine.sirens_on


async def test_a_visit_does_not_silence_a_fire(hass, house):
    v, calls = house
    await v.alarm_request("arm", "armed_away", by="Alice")
    await v.handle(v.engine.timer_fired("alarm_exit"))
    await v.set_quiet("visit", time.time() + 3600)
    await _set(hass, SMOKE, "on")
    assert _switched(calls, SIREN) == ["on"] and v.quiet.visit and v.engine.state == "armed_away"


async def test_test_mode_mutes_the_sirens_once_told(hass, house):
    v, calls = house
    v.use_test_mode(TestMode(True, "voice"))
    await _set(hass, SMOKE, "on")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await _settle(hass)
    await v._hazard_sirens(True)
    assert _switched(calls, SIREN).count("on") == 0
    phone = [d for n, _, d in calls if n == "notify.mobile_app_phone"]
    assert sum(d["data"].get("tag") == "vigie_muted" for d in phone) == 1
    await v._hazard_execute(Say("living", "Fire"))
    await _settle(hass)
    assert "tts.speak" in {n for n, *_ in calls}
    [fire] = [d for d in phone if "Test mode: the sirens are muted." in d["message"]]
    assert "🧪" not in fire["title"]  # it may be a real one


async def test_test_mode_without_noise_mutes_a_hazards_voice(hass, house):
    v, calls = house
    v.use_test_mode(TestMode(True, "none"))
    await _set(hass, SMOKE, "on")
    await v._hazard_execute(Say("living", "Fire"))
    await _settle(hass)
    assert not {n for n, *_ in calls} & {"tts.speak", "media_player.play_media"} and _switched(calls, SIREN).count("on") == 0


async def test_a_real_fire_ends_a_test_alarm(hass, house):
    v, calls = house
    await v.alarm_request("disarm")
    v.engine.state = "disarmed"
    v.use_test_mode(TestMode(True, "quiet"))
    await v.drill_start(3)
    assert v.drill is not None
    await _set(hass, SMOKE, "on")
    assert v.drill is None and v.hazards.runs["fire"].situation == "home" and _switched(calls, SIREN)[-1] == "on"


async def test_a_leak_shuts_the_water_off(hass, house):
    v, calls = house
    await _set(hass, LEAK, "on")
    assert _switched(calls, MAINS) == ["off"] and v.hazards.shuts
    await _set(hass, MAINS, "off")
    assert not v.hazards.shuts and not v.hazards.sirens_on
    assert [e["milestone"] for e in v.sessions.sessions[-1]["events"] if e["kind"] == "hazard"] == ["detected", "shut_off"]


async def test_the_cameras_open_for_it_and_close_after(hass, house):
    v, _ = house
    v.set_logical_privacy("yard", True)
    await _set(hass, LEAK, "on")
    assert not v.private_rooms
    await v.alarm_request("arm", "armed_night", by="Alice")
    await v.alarm_request("disarm", by="Vigie")
    await _settle(hass)
    assert not v.private_rooms  # the alarm's changes don't close it meanwhile
    await _set(hass, MAINS, "off")
    v.hazards.clock = lambda: time.time() + 4000
    v.hazard_run(v.hazards.step())
    await _settle(hass)
    assert v.hazards.record is None and v.private_rooms == {"yard"}
    assert v.sessions.sessions[-1]["ended"] and v._capture["hazard"] is None


async def test_a_camera_open_before_stays_open(hass, house):
    v, _ = house
    v.set_house_privacy(False)
    await _settle(hass)
    await _set(hass, LEAK, "on")
    await _set(hass, MAINS, "off")
    v.hazards.clock = lambda: time.time() + 4000
    v.hazard_run(v.hazards.step())
    await _settle(hass)
    assert v.hazards.record is None and not v.private_rooms


async def test_a_restart_carries_on(hass, house, hass_storage):
    v, calls = house
    await _set(hass, SMOKE, "on")
    record = v.hazards.record
    entry = hass.config_entries.async_entries("vigie_alarm")[0]
    calls.clear()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await _settle(hass)
    v2 = hass.data["vigie_alarm"]
    assert v2 is not v and v2.hazards.record == record and v2._capture["hazard"]["folder"] == record
    assert "on" in _switched(calls, SIREN)
    assert not [1 for n, _, _ in calls if n == "notify.mobile_app_phone"]  # already told
    assert sum(s.get("kind") == "hazard" for s in v2.sessions.sessions) == 1


async def test_what_a_detector_did_during_a_restart_is_in_the_hazards_session(hass, house):
    v, _ = house
    await _set(hass, SMOKE, "on")
    entry = hass.config_entries.async_entries("vigie_alarm")[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    hass.states.async_set(SMOKE, "off")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await _settle(hass)
    session = next(s for s in hass.data["vigie_alarm"].sessions.sessions if s.get("kind") == "hazard")
    assert [e["milestone"] for e in session["events"]] == ["detected", "cleared"]


async def test_a_restart_without_its_detector_ends_it(hass, house):
    v, _ = house
    v.set_logical_privacy("yard", True)
    await _set(hass, LEAK, "on")
    v.hazards.detectors = {}  # taken out of the configuration
    saved = v.hazards.dump()
    v.hazards.runs, v.hazards.record = {}, None
    v.hazards.restore(saved)
    v.resume_hazards()
    await _settle(hass)
    assert v.hazards.record is None and v.sessions.sessions[-1]["ended"] and v.private_rooms == {"yard"}
