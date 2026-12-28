"""The sirens' test, the sensors' health, Repairs and the diagnostics, inside a real Home Assistant (skipped without
pytest-homeassistant-custom-component, see docs/development.md)."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError  # noqa: E402
from homeassistant.helpers import device_registry as dr, entity_registry as er, issue_registry as ir  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402
from test_config_store import VIGIE_YAML, _custom, _start  # noqa: E402,F401
from test_ha_safety import DOOR, SIREN, _go_off, house  # noqa: E402,F401

from custom_components.vigie_alarm.diagnostics import async_get_config_entry_diagnostics  # noqa: E402

TEST = {"targets": ["siren_living"]}


@pytest.fixture
def siren(hass, house, monkeypatch):  # noqa: F811
    """The living room's siren, as Zigbee2MQTT shows it: its switch follows what it acknowledges. `sent`: what it got."""
    from custom_components.vigie_alarm import sirens
    monkeypatch.setattr(sirens, "BURST", 0.2)
    hass.states.async_set(SIREN, "off")
    sent, deaf = [], []

    async def number(call):
        sent.append(("duration", call.data["value"]))

    async def select(call):
        sent.append((str(call.data["entity_id"]).rsplit("_", 1)[1], call.data["option"]))

    def switch(state):
        async def run(call):
            sent.append(("alarm", state))
            if not deaf:
                hass.states.async_set(SIREN, state)
        return run
    hass.services.async_register("number", "set_value", number)
    hass.services.async_register("select", "select_option", select)
    hass.services.async_register("switch", "turn_on", switch("on"))
    hass.services.async_register("switch", "turn_off", switch("off"))
    return house[0], sent, deaf


async def _test(hass):
    await hass.services.async_call("vigie_alarm", "test_sounds", TEST, blocking=True)


async def test_a_short_burst_of_the_full_alarm(hass, siren):
    v, sent, _ = siren
    alarm = v.cfg.sounds.alarm.zigbee
    await _test(hass)
    assert sent == [("duration", 0.2), ("melody", str(alarm["melody"])), ("volume", alarm["volume"]), ("alarm", "on"),
                    ("alarm", "off"), ("duration", alarm["duration"])]  # the alarm finds its own duration
    r = v.siren_tests[SIREN]
    assert r["result"] == "ok" and r["ok"] == r["t"] and time.time() - r["t"] < 5
    assert v._data_to_save()["siren_tests"] == {SIREN: r}


async def test_a_switch_left_on_is_no_answer(hass, siren):
    """The switch of a siren that stopped by itself still reads on."""
    v, sent, deaf = siren
    hass.states.async_set(SIREN, "on")
    deaf.append(1)
    await _test(hass)
    assert v.siren_tests[SIREN]["result"] == "unconfirmed" and v.siren_tests[SIREN]["ok"] is None
    deaf.clear()
    await _test(hass)
    good = v.siren_tests[SIREN]["ok"]
    assert good
    hass.states.async_set(SIREN, "unavailable")
    with pytest.raises(HomeAssistantError, match="unreachable"):
        await _test(hass)
    assert v.siren_tests[SIREN]["result"] == "unreachable" and v.siren_tests[SIREN]["ok"] == good  # the last success stays


async def test_never_at_full_volume_when_the_duration_cant_be_set(hass, siren):
    v, sent, _ = siren

    async def refuse(call):
        raise HomeAssistantError("refused")
    hass.services.async_register("number", "set_value", refuse)
    with pytest.raises(HomeAssistantError, match="failed"):
        await _test(hass)
    assert ("alarm", "on") not in sent


async def test_only_while_disarmed(hass, siren):
    v, sent, _ = siren
    await v.alarm_request("arm", "armed_away", by="Alice")
    with pytest.raises(ServiceValidationError, match="disarmed"):
        await _test(hass)
    assert not sent and SIREN not in v.siren_tests


async def test_an_alarm_takes_the_siren_over(hass, siren, monkeypatch):
    from custom_components.vigie_alarm import sirens
    monkeypatch.setattr(sirens, "BURST", 1)
    v, sent, _ = siren
    task = hass.async_create_task(_test(hass))
    async with asyncio.timeout(10):
        while ("alarm", "on") not in sent:
            await asyncio.sleep(0.02)
    await _go_off(v)
    with pytest.raises(ServiceValidationError):
        await task
    assert sent[-1] == ("alarm", "on") and v.engine.sirens_on  # not stopped by the test's end
    assert [x for x in sent if x[0] == "duration"][-1] == ("duration", v.cfg.sounds.alarm.zigbee["duration"])
    assert SIREN not in v.siren_tests


async def _device(hass, battery="87", tamper="off"):
    """The front door's contact on a device, with its battery and its tamper switch, before Vigie starts."""
    other = MockConfigEntry(domain="mqtt")
    other.add_to_hass(hass)
    dev = dr.async_get(hass).async_get_or_create(config_entry_id=other.entry_id, identifiers={("mqtt", "door")})
    reg = er.async_get(hass)
    for domain, name, cls in (("binary_sensor", "front_door", "door"), ("sensor", "front_door_battery", "battery"),
                              ("binary_sensor", "front_door_tamper", "tamper")):
        reg.async_get_or_create(domain, "mqtt", name, suggested_object_id=name, device_id=dev.id, original_device_class=cls)
    hass.states.async_set(DOOR, "off")
    hass.states.async_set("sensor.front_door_battery", battery)
    hass.states.async_set("binary_sensor.front_door_tamper", tamper)


async def test_a_weak_battery_from_the_overview_to_repairs(hass, hass_storage, hass_ws_client):
    await _device(hass, battery="4")
    notes = []
    hass.services.async_register("notify", "mobile_app_phone", lambda call: notes.append(call.data))
    await _start(hass, hass_storage)
    v = hass.data["vigie_alarm"]
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "vigie_alarm/setup"})
    issues = (await client.receive_json())["result"]["issues"]
    assert any(i["code"] == "battery" and i["entity"] == DOOR and i["value"] == 4 for i in issues)

    reg, key = ir.async_get(hass), ("vigie_alarm", f"battery_low_{DOOR}")
    assert key not in reg.issues  # the first look waits
    v.look_repairs()
    assert reg.issues[key].translation_key == "battery_low" and reg.issues[key].severity == ir.IssueSeverity.WARNING

    await v.alarm_request("arm", "armed_away", by="Alice")
    await v.handle(v.engine.timer_fired("alarm_exit"))
    await hass.async_block_till_done()
    assert sum("🔋" in n["message"] for n in notes) == 1 and v._data_to_save()["weak_told"]["keys"] == [f"{DOOR}:battery"]
    await v.alarm_request("disarm", by="Alice")

    hass.states.async_set("sensor.front_door_battery", "100")
    await hass.async_block_till_done()
    assert v.sensor_life.seen[DOOR]["values"]["sensor.front_door_battery"] == "100"
    v.look_repairs()
    assert key not in reg.issues
    v.stop()


async def test_a_contact_torn_off_while_armed(hass, hass_storage):
    await _device(hass)
    notes = []
    hass.services.async_register("notify", "mobile_app_phone", lambda call: notes.append(call.data["title"]))
    await _start(hass, hass_storage)
    v = hass.data["vigie_alarm"]
    await v.alarm_request("arm", "armed_away", by="Alice")
    await v.handle(v.engine.timer_fired("alarm_exit"))
    hass.states.async_set("binary_sensor.front_door_tamper", "unavailable")
    hass.states.async_set("binary_sensor.front_door_tamper", "on")
    await hass.async_block_till_done()
    assert sum("🪛" in n for n in notes) == 1 and v.engine.state == "armed_away"
    v.stop()


async def test_a_refused_configuration_is_in_repairs_and_has_its_diagnostics(hass, hass_storage):
    entry = await _start(hass, hass_storage, VIGIE_YAML + "\nnonsense: 1\n")
    assert "vigie_alarm" not in hass.data
    issue = ir.async_get(hass).issues[("vigie_alarm", "config_refused")]
    assert issue.severity == ir.IssueSeverity.ERROR and "nonsense" in issue.translation_placeholders["error"]
    out = await async_get_config_entry_diagnostics(hass, entry)
    assert not out["running"] and "nonsense" in out["configuration_status"]["startup_error"]


async def test_diagnostics(hass, hass_storage):
    await _device(hass, battery="4")
    entry = await _start(hass, hass_storage)
    out = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(out)
    assert out["running"] and out["version"] and out["states"][DOOR]["state"] == "off" and out["sensors"][DOOR]["battery"] == 4
    assert "4321" not in text and "alarm_code" not in text and "mobile_app_phone" not in text
    assert ("vigie_alarm", "config_refused") not in ir.async_get(hass).issues
    hass.data["vigie_alarm"].stop()
