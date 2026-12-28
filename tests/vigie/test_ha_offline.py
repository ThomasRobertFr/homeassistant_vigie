"""Without internet, inside a real Home Assistant (skipped without pytest-homeassistant-custom-component, see
docs/development.md): the sensors' states reach the engine, and how long a detection lasted is kept."""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant_custom_component.common import async_fire_time_changed  # noqa: E402
from test_config_store import VIGIE_YAML, _custom, _start  # noqa: E402,F401

from custom_components.vigie_alarm.core import TestMode  # noqa: E402

PING, DOOR, SENSOR, HOLDS = ("binary_sensor.internet", "binary_sensor.front_door", "binary_sensor.kitchen_person",
                             "binary_sensor.kitchen_nvr")
HOUSE = VIGIE_YAML.replace("summary:", f"""  kitchen:
    camera: {{image: camera.kitchen, capture: false}}
    sensors:
      - {{entity: {SENSOR}, kind: person, check: ai}}
      - {{entity: {HOLDS}, kind: person, check: ai, offline: {{detections: 1, on_for: 10}}}}
internet: {{ping: {PING}, lost_after: 1}}
gemini: {{api_key: k, fast: [f], strong: [s]}}
summary:""")


@pytest.fixture
async def house(hass, hass_storage, monkeypatch):
    for e in (DOOR, SENSOR, HOLDS):
        hass.states.async_set(e, "off")
    hass.states.async_set(PING, "off")  # down already when Vigie starts
    await _start(hass, hass_storage, HOUSE)
    v = hass.data["vigie_alarm"]

    async def snap(room, kind, path, **_k):
        return True
    asked = []

    async def verdict(*a, **k):
        asked.append(a)
    monkeypatch.setattr(v, "_snap", snap)
    monkeypatch.setattr(v, "_llm_verdict", verdict)
    v.asked = asked
    assert v.engine.internet_down_since is not None
    v.engine.internet_down_since -= 60
    await v.alarm_request("arm", "armed_away", by="Alice")
    await v.handle(v.engine.timer_fired("alarm_exit"))
    assert v.engine.state == "armed_away" and v.engine.offline()
    yield v
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))  # the presence sensor's pulse
    await hass.async_block_till_done()
    if "vigie_alarm" in hass.data:
        v.stop()


async def _until(cond):
    async with asyncio.timeout(5):
        while not cond():
            await asyncio.sleep(0.01)


async def test_a_burst_starts_the_countdown_and_each_length_is_kept(hass, house):
    for i in range(3):
        assert house.engine.state == "armed_away"
        hass.states.async_set(SENSOR, "on")
        await asyncio.sleep(0.15)
        hass.states.async_set(SENSOR, "off")
        await asyncio.sleep(0.05)
    await _until(lambda: house.engine.state == "pending")
    await _until(lambda: len(house.history["kitchen"]) >= 3 and all("lasted" in e for e in house.history["kitchen"]))
    first = house.history["kitchen"][0]
    assert first["mode"] == "evidence" and first["why"] == "sensor_offline" and 0.1 <= first["lasted"] < 2
    assert not house.asked  # the model was never waited for


async def test_a_pulse_over_before_its_event_is_made_is_kept_too(hass, house):
    hass.states.async_set(SENSOR, "on")
    hass.states.async_set(SENSOR, "off")
    await _until(lambda: house.history["kitchen"] and "lasted" in house.history["kitchen"][0])


async def test_a_sensor_that_must_stay_on(hass, house):
    hass.states.async_set(HOLDS, "on")
    await hass.async_block_till_done()
    hass.states.async_set(HOLDS, "off")
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await hass.async_block_till_done()
    assert house.engine.state == "armed_away"
    hass.states.async_set(HOLDS, "on")
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
    await _until(lambda: house.engine.state == "pending")


# ----------------------------------------------------------------------- the internet is back (outage.py)

@pytest.fixture
async def told(hass, house, monkeypatch, tmp_path):
    """`house`, its notifications of the recap in a list, its model's answers chosen by `house.answers` (None: none)."""
    from custom_components.vigie_alarm import outage
    from custom_components.vigie_alarm.core import Verdict

    monkeypatch.setattr(outage, "SETTLE", 0)
    monkeypatch.setattr(outage, "RETRY", (0, 0))
    sent, asked = [], []
    house.person, house.down = False, 0

    async def notify(title, message, data=None, kind="", fields=None, targets=None):
        sent.append((kind, title, message, data or {}))

    async def verdict(models, images, *a, **k):
        asked.append((models[0], list(images)))
        if house.down:
            house.down -= 1
            return None
        return Verdict(house.person, 1.0 if house.person else 0.0, not house.person, "A man." if house.person else "A cat.", models[0])
    monkeypatch.setattr(house, "_notify", notify)
    monkeypatch.setattr(house, "_llm_verdict", verdict)
    house._outage = {"since": time.time() - 60, "until": None}
    house.asked = asked

    def detected(ago, sensor=SENSOR):
        path = tmp_path / f"{ago}.jpg"
        path.write_bytes(b"x")
        return house._history_add("kitchen", {"t": time.time() - ago, "mode": "evidence", "why": "sensor_offline", "sensor": sensor,
                                              "frames": [str(path)], "status": "trace"})
    house.detected = detected
    return lambda: [x[1:] for x in sent if x[0] == "internet_recap"]


async def test_back_the_pictures_are_checked_and_one_notification_says_it(hass, house, told):
    entry = house.detected(40)
    house.detected(20)
    hass.states.async_set(PING, "on")
    await _until(lambda: house._outage is None)
    assert [(t, d["level"]) for t, _m, d in told()] == [("🌐 Internet back: nobody was seen", "info")]
    assert entry["mode"] == "llm" and entry["why"] == "sensor_late" and entry["status"] == "pet"
    assert len(house.asked) == 2 and house.engine.state == "armed_away"


async def test_someone_seen_moments_ago_starts_the_countdown(hass, house, told):
    house.person = True
    house.detected(30)
    hass.states.async_set(PING, "on")
    await _until(lambda: house._outage is None)
    assert house.engine.state == "pending"
    (title, message, data), = told()
    assert "countdown is running" in title and "Kitchen: A man." in message and data["actions"]
    assert [m for m, _i in house.asked] == ["f", "s"]  # the strong model double-checks


async def test_someone_seen_long_ago_is_only_told(hass, house, told):
    house._outage["since"] -= 1200
    house.person = True
    house.detected(600)
    hass.states.async_set(PING, "on")
    await _until(lambda: house._outage is None)
    assert house.engine.state == "armed_away" and told()[0][0].endswith("someone was seen")


async def test_an_alarm_is_told_before_the_checks(hass, house, told):
    house.detected(30)
    await house.alarm_request("trigger", reason="Window opened")
    hass.states.async_set(PING, "on")
    await _until(lambda: house._outage is None)
    first, last = told()
    assert first[1].endswith("Checking the pictures.") and "Window opened" in first[1]
    assert last[1].endswith("Nobody on the pictures.") and first[2]["tag"] == last[2]["tag"]
    await house.alarm_request("disarm", by="Alice")


async def test_a_model_slow_to_come_back_is_asked_again(hass, house, told):
    house.down = 2
    for ago in (20, 35, 50):
        house.detected(ago)
    hass.states.async_set(PING, "on")
    await _until(lambda: house._outage is None)
    assert told()[0][1].endswith("Nobody on the pictures.")


async def test_a_model_that_never_answers_does_not_hold_the_news(hass, house, told):
    house.down = 99
    house.detected(20)
    hass.states.async_set(PING, "on")
    await _until(lambda: house._outage is None)
    assert told()[0][0].endswith("detections not checked") and told()[0][1].endswith("Not checked: 1.")


async def test_lost_again_before_it_was_told_is_the_same_outage(hass, house, told, monkeypatch):
    from custom_components.vigie_alarm import outage
    monkeypatch.setattr(outage, "SETTLE", 30)
    since = house._outage["since"]
    house.detected(20)
    hass.states.async_set(PING, "on")
    await asyncio.sleep(0.05)  # not async_block_till_done: it would wait for the recap
    hass.states.async_set(PING, "off")
    await asyncio.sleep(0.05)  # not async_block_till_done: it would wait for the recap
    assert house._outage == {"since": since, "until": None, "told": False} and not told()
    monkeypatch.setattr(outage, "SETTLE", 0)
    hass.states.async_set(PING, "on")
    await _until(lambda: house._outage is None)
    assert len(told()) == 1


async def test_a_blip_and_a_quiet_outage_say_nothing(hass, house, told):
    house._outage["since"] = time.time()
    hass.states.async_set(PING, "on")
    await hass.async_block_till_done()
    assert house._outage is None and not told()
    house._outage = {"since": time.time() - 60, "until": None}
    house.engine.internet(False)
    hass.states.async_set(PING, "off")
    hass.states.async_set(PING, "on")
    await _until(lambda: house._outage is None)
    assert not told()


async def test_a_sensor_that_only_records_is_not_checked(hass, house, told):
    from custom_components.vigie_alarm.core.config import SensorOffline
    from dataclasses import replace
    zone = house.cfg.zones["kitchen"]
    object.__setattr__(zone, "sensors", tuple(replace(s, offline=SensorOffline(mode="record")) for s in zone.sensors))
    house.detected(20)
    hass.states.async_set(PING, "on")
    await _until(lambda: house._outage is None)
    assert not house.asked and not told()


@pytest.mark.parametrize("ping", ["on", "off", None])
async def test_a_restart_in_the_middle_keeps_the_outage(hass, hass_storage, ping, monkeypatch):
    """Down, a detection, a restart: told once the internet is back, whether it came back meanwhile, comes back later, or
    its ping speaks only after the start."""
    from custom_components.vigie_alarm import outage
    monkeypatch.setattr(outage, "SETTLE", 0)
    calls = []
    hass.services.async_register("notify", "mobile_app_phone", lambda call: calls.append(call.data))
    since = time.time() - 600
    hass_storage["vigie_alarm.journal"] = {"version": 1, "minor_version": 1, "key": "vigie_alarm.journal", "data": {
        "outage": {"since": since, "until": None}, "saved_at": time.time(),
        "history": {"kitchen": [{"t": time.time() - 300, "mode": "trusted", "why": "x", "sensor": SENSOR, "room": "kitchen",
                                 "kind": "camera", "frames": ["/gone.jpg"], "hd": None, "status": "likely_human"}]}}}
    for e in (DOOR, SENSOR, HOLDS):
        hass.states.async_set(e, "off")
    if ping:
        hass.states.async_set(PING, ping)
    await _start(hass, hass_storage, HOUSE)
    v = hass.data["vigie_alarm"]
    if ping != "on":
        assert v._outage["since"] == since
        if ping == "off":
            assert v.engine.internet_down_since == since and v.engine.offline()
        hass.states.async_set(PING, "on")
    await _until(lambda: v._outage is None)
    recaps = [c for c in calls if "Internet back" in c["title"]]
    assert len(recaps) == 1 and "Not checked: 1." in recaps[0]["message"]
    v.stop()


# ----------------------------------------------------------------------- a second link (internet.main_link)

ONLINE = "binary_sensor.online"
TWO_LINKS = HOUSE.replace(f"{{ping: {PING}, ", f"{{ping: {ONLINE}, main_link: {PING}, ").replace("gemini:", "offline: {after: 1}\ngemini:", 1)


async def _two_links(hass, hass_storage, main, online):
    for e in (DOOR, SENSOR, HOLDS):
        hass.states.async_set(e, "off")
    hass.states.async_set(PING, main)
    if online:
        hass.states.async_set(ONLINE, online)
    await _start(hass, hass_storage, TWO_LINKS)
    return hass.data["vigie_alarm"]


async def test_started_on_the_second_link_there_is_no_outage(hass, hass_storage):
    v = await _two_links(hass, hass_storage, "off", "on")
    assert v._outage is None and v.engine.online() and not v.engine.internet_up
    v.stop()


async def test_the_second_link_is_followed_and_ends_an_outage(hass, hass_storage, monkeypatch):
    from custom_components.vigie_alarm import outage
    monkeypatch.setattr(outage, "SETTLE", 0)
    v = await _two_links(hass, hass_storage, "on", "on")
    hass.states.async_set(PING, "off")
    await hass.async_block_till_done()
    assert not v.engine.internet_up and v._outage is None  # the main link alone
    hass.states.async_set(ONLINE, "off")
    await hass.async_block_till_done()
    assert v._outage is not None and v._outage["until"] is None
    v._outage["since"] -= 60
    v.engine.internet_down_since -= 60
    assert v.engine.offline()
    hass.states.async_set(ONLINE, "on")
    await _until(lambda: v._outage is None)
    assert not v.engine.offline() and not v.engine.internet_up
    v.stop()


@pytest.mark.parametrize("online", ["on", None])
async def test_an_outage_from_before_a_restart_is_over_on_the_second_link(hass, hass_storage, monkeypatch, online):
    """The second ping knows it at the start, or speaks only later."""
    from custom_components.vigie_alarm import outage
    monkeypatch.setattr(outage, "SETTLE", 0)
    since = time.time() - 600
    hass_storage["vigie_alarm.journal"] = {"version": 1, "minor_version": 1, "key": "vigie_alarm.journal", "data": {
        "outage": {"since": since, "until": None}, "saved_at": time.time()}}
    v = await _two_links(hass, hass_storage, "off", online)
    if online is None:
        assert v._outage["since"] == since and v.engine.offline()
        hass.states.async_set(ONLINE, "on")
    await _until(lambda: v._outage is None)
    assert not v.engine.offline()
    v.stop()


async def test_a_ping_that_cannot_tell_yet_does_not_end_an_outage(hass, hass_storage):
    since = time.time() - 600
    hass_storage["vigie_alarm.journal"] = {"version": 1, "minor_version": 1, "key": "vigie_alarm.journal", "data": {
        "outage": {"since": since, "until": None}, "saved_at": time.time()}}
    v = await _two_links(hass, hass_storage, "unavailable", "unknown")
    hass.states.async_set(ONLINE, "unavailable")
    await hass.async_block_till_done()
    assert v._outage["since"] == since and v._outage["until"] is None
    hass.states.async_set(ONLINE, "off")
    await hass.async_block_till_done()
    assert v._outage["until"] is None and v.engine.offline()
    v.stop()


async def test_simulated_outages(hass, hass_storage):
    v = await _two_links(hass, hass_storage, "on", "on")
    v.use_test_mode(TestMode(True))
    await v.simulate("main_link_lost", None, None)
    assert not v.engine.internet_up and v.engine.online() and v._outage is None
    await v.simulate("internet_lost", None, None)
    assert not v.engine.online() and v._outage is not None
    await v.simulate("internet_back", None, None)
    assert v.engine.online() and v.engine.internet_up
    v.stop()


async def test_the_main_link_scenario_needs_a_second_one(hass, house):
    from homeassistant.exceptions import ServiceValidationError
    with pytest.raises(ServiceValidationError, match="internet.main_link"):
        await house.simulate("main_link_lost", None, None)
