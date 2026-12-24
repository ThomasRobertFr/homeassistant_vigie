"""What must hold when something around Vigie fails, inside a real Home Assistant (skipped without
pytest-homeassistant-custom-component, see docs/development.md): the sirens, the notifications, the arming."""

from __future__ import annotations

import asyncio
import time

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from test_config_store import VIGIE_YAML, _custom, _start  # noqa: E402,F401

HOUSE = VIGIE_YAML.replace("[notify.mobile_app_phone]", "[notify.gone, notify.mobile_app_phone]").replace(
    "summary:", """  yard:
    night: false
    sirens: [media_player.yard]
    camera: {image: camera.yard, capture: false}
arming: {residents: [person.a]}
garden: {zone: yard}
summary:""")
SIREN = "switch.siren_1_alarm"
DOOR = "binary_sensor.front_door"


@pytest.fixture
async def house(hass, hass_storage, monkeypatch):
    """Vigie running, every device's service recorded in `calls`; `fail` / `hang`: services that do."""
    from custom_components.vigie_alarm import sirens

    calls, fail, hang = [], set(), set()
    monkeypatch.setattr(sirens, "TARGET_CAP", 1.5)
    monkeypatch.setattr(sirens, "SETTING_CAP", 0.1)
    hass.states.async_set("person.a", "home")
    hass.states.async_set(DOOR, "off")
    await _start(hass, hass_storage, HOUSE)

    def service(name):
        async def run(call):
            calls.append(name)
            if name in fail:
                raise HomeAssistantError("refused")
            if name in hang:
                await asyncio.sleep(60)
        hass.services.async_register(*name.split("."), run)

    for n in ("switch.turn_on", "switch.turn_off", "select.select_option", "number.set_value", "media_player.volume_set",
              "media_player.play_media", "media_player.media_stop", "tts.speak", "light.turn_off", "notify.mobile_app_phone"):
        service(n)  # notify.gone doesn't exist: a phone removed from Home Assistant
    v = hass.data["vigie_alarm"]
    v.sounds_on = True
    yield v, calls, fail, hang
    if "vigie_alarm" in hass.data:
        hass.data["vigie_alarm"].stop()


async def _go_off(v):
    await v.alarm_request("arm", "armed_away", by="Alice")
    await v.handle(v.engine.timer_fired("alarm_exit"))
    await v.alarm_request("trigger", reason="test")
    assert v.engine.state == "triggered"


async def test_no_logbook_no_phone_and_the_siren_sounds(hass, house):
    v, calls, _, _ = house
    hass.services.async_remove("logbook", "log")
    await _go_off(v)
    assert "switch.turn_on" in calls and "notify.mobile_app_phone" in calls


async def test_a_visit_stops_the_sirens_whatever_fails(hass, house, monkeypatch):
    v, calls, _, _ = house
    await _go_off(v)
    calls.clear()

    async def broken(*a, **k):
        raise RuntimeError("bad text")

    monkeypatch.setattr(v, "_quiet_told", broken)
    assert await v.set_quiet("visit", time.time(), source="Bob")
    assert v.engine.state == "armed_away" and "switch.turn_off" in calls


async def test_a_hung_garden_speaker_does_not_hold_the_sirens(hass, house):
    from custom_components.vigie_alarm.core import GardenSiren

    v, calls, _, hang = house
    hang.add("media_player.play_media")
    garden = asyncio.create_task(v.handle([GardenSiren(5)]))
    await asyncio.sleep(0.05)
    assert v._siren_lock.locked()
    async with asyncio.timeout(10):
        await _go_off(v)
        await garden
    assert "switch.turn_on" in calls
    assert "media_player.yard" in v._sound_timers or "media_player.yard" in v._sounding  # stopped all the same


@pytest.mark.parametrize("how", ["fail", "hang"])
async def test_the_alarm_sounds_without_its_settings_a_chime_does_not(hass, house, how):
    v, calls, fail, hang = house
    {"fail": fail, "hang": hang}[how].update({"number.set_value", "select.select_option"})
    async with v._siren_lock:
        await v._each("chime", {"living": v._siren_sound("living", "chime")})
    assert "switch.turn_on" not in calls
    await _go_off(v)
    assert "switch.turn_on" in calls


async def test_leaving_then_a_restart_still_arms(hass, house):
    v, *_ = house
    hass.states.async_set("person.a", "not_home")
    await hass.async_block_till_done()
    assert "person_left" in v._timers
    entry = hass.config_entries.async_entries("vigie_alarm")[0]
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    v = hass.data["vigie_alarm"]
    assert "person_left" in v._timers
    await v.handle(v.engine.timer_fired("person_left"))
    assert v.engine.state == "arming"


async def test_a_door_opened_while_unavailable(hass, house):
    v, calls, _, _ = house
    await v.alarm_request("arm", "armed_away", by="Alice")
    await v.handle(v.engine.timer_fired("alarm_exit"))
    for state in ("unavailable", "on"):
        hass.states.async_set(DOOR, state)
        await hass.async_block_till_done()
    assert v.engine.state == "pending"
