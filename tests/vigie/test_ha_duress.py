"""A silent call for help inside a real Home Assistant (skipped without pytest-homeassistant-custom-component): who is
told, and that nothing in the house tells it from a plain disarm."""

from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import Context  # noqa: E402
from homeassistant.exceptions import ServiceValidationError  # noqa: E402
from test_config_store import VIGIE_YAML, _custom, _start  # noqa: E402,F401

from custom_components.vigie_alarm.capture import CaptureMixin  # noqa: E402
from custom_components.vigie_alarm.core import GroupPost, TestMode  # noqa: E402
from custom_components.vigie_alarm.core.clients import ApiError  # noqa: E402

ALARM, FRIEND, OWNER = "alarm_control_panel.vigie", "notify.friend", "notify.mobile_app_phone"
HOUSE = VIGIE_YAML.replace("code: !secret alarm_code}", "code: !secret alarm_code, duress_code: !secret guest_code}").replace(
    "    contacts:", "    camera: {image: camera.living, privacy: {switch: switch.living_privacy}}\n    contacts:", 1) + (
    "duress: {to: [notify.friend], record_for: 600}\n")
PRIVACY = "switch.living_privacy"


@pytest.fixture
async def house(hass, hass_storage, monkeypatch):
    calls = []

    async def nothing(*_):
        return None

    monkeypatch.setattr(CaptureMixin, "_capture_loop", nothing)
    monkeypatch.setattr(CaptureMixin, "_watch_loop", nothing)
    hass.states.async_set("binary_sensor.front_door", "off")
    hass.states.async_set("switch.siren_1_alarm", "off")
    hass.states.async_set(PRIVACY, "off")
    await _start(hass, hass_storage, HOUSE)

    def service(name):
        async def run(call):
            calls.append((name, dict(call.data)))
            if call.data.get("entity_id") in (PRIVACY, [PRIVACY]):
                hass.states.async_set(PRIVACY, "on" if name.endswith("on") else "off")
        hass.services.async_register(*name.split("."), run)

    for n in ("switch.turn_on", "switch.turn_off", "select.select_option", "number.set_value", "media_player.volume_set",
              "tts.speak", "light.turn_off", FRIEND, OWNER, "logbook.log"):
        service(n)
    v = hass.data["vigie_alarm"]
    v.use_test_mode(TestMode(False))
    yield v, calls
    if "vigie_alarm" in hass.data:
        hass.data["vigie_alarm"].stop()


async def _settle():
    for _ in range(15):
        await asyncio.sleep(0.02)


async def _armed(v):
    await v.alarm_request("arm", "armed_away", by="Alice")
    await v.handle(v.engine.timer_fired("alarm_exit"))
    await _settle()


async def _disarm(hass, code):
    await hass.services.async_call("alarm_control_panel", "alarm_disarm", {"entity_id": ALARM, "code": code}, blocking=True)
    await _settle()


def _seen(hass, v, calls):
    """What the house, its phones and the panel show after a disarm."""
    st = hass.states.get(ALARM)
    ev = hass.states.get("event.vigie")
    return {
        "alarm": (st.state, st.attributes["changed_by"]),
        "event": ev.attributes["event_type"],
        "owner": [(d["title"], d["message"]) for n, d in calls if n == OWNER],
        "logbook": [d["message"] for n, d in calls if n == "logbook.log" and "camera" not in d["message"]],
        "journal": [e.get("msg") for s in v.sessions.sessions for e in s["events"]
                    if e.get("msg") and "camera" not in e["msg"]],
        "feed": [e["type"] for e in v.events_feed.recent],
        "sessions": len(v.sessions.sessions),
        "capture": v.capture_state()["folder"],
        "sirens": [n for n, d in calls if "siren" in str(d.get("entity_id"))],
    }


async def test_a_duress_code_looks_like_a_plain_one(hass, house):
    v, calls = house
    await _armed(v)
    calls.clear()
    await _disarm(hass, "5678")
    forced = _seen(hass, v, calls)
    told = [d for n, d in calls if n == FRIEND]
    assert len(told) == 1 and "Alice" in told[0]["message"]
    assert v._capture["duress"]["folder"] == v.duress.record
    v.duress_stop()
    await _settle()
    # the same again with the plain code, on a journal as empty as the first time
    v.sessions.sessions.clear()
    v.events_feed.recent.clear()
    await _armed(v)
    calls.clear()
    recent = len(v.events_feed.recent)
    await _disarm(hass, "4321")
    plain = _seen(hass, v, calls)
    assert not [d for n, d in calls if n == FRIEND] and recent
    assert forced == plain
    assert forced["alarm"] == ("disarmed", "Alice") and forced["capture"] is None


async def test_the_bus_event(hass, house):
    v, _ = house
    got = []
    hass.bus.async_listen("vigie_alarm_event", lambda e: got.append(e.data))
    await _armed(v)
    await _disarm(hass, "5678")
    ours = [d for d in got if d["type"] == "duress"]
    assert len(ours) == 1 and ours[0]["on"] and ours[0]["by"] == "Alice"
    assert "duress" not in hass.states.get("event.vigie").attributes["event_types"]


async def test_a_watching_camera_goes_on_then_closes(hass, house):
    v, _ = house
    await _armed(v)
    await _disarm(hass, "5678")
    assert hass.states.get(PRIVACY).state == "off" and v._duress_opened == {"living"}
    v.duress_stop()
    await _settle()
    assert hass.states.get(PRIVACY).state == "on" and v._capture["duress"] is None and not v._duress_opened


async def test_a_private_camera_stays_private(hass, house):
    v, _ = house
    hass.states.async_set(PRIVACY, "on")
    await hass.services.async_call("vigie_alarm", "duress", {"reason": "desk button"}, blocking=True)
    await _settle()
    assert v.duress.record and hass.states.get(PRIVACY).state == "on" and v.engine.state in (None, "disarmed")


async def test_in_the_middle_of_an_alarm(hass, house):
    v, calls = house
    await _armed(v)
    await v.alarm_request("trigger", reason="window")
    await _settle()
    folder = v._capture["incident"]["folder"]
    await _disarm(hass, "5678")
    assert v.duress.record == folder == v._capture["duress"]["folder"] and v._capture["incident"] is None
    assert not v.engine.sirens_on and hass.states.get(ALARM).state == "disarmed"


async def test_the_alert_groups_are_not_told_all_is_well(hass, house, monkeypatch):
    v, _ = house
    posts = []

    async def post(cmd):
        posts.append(cmd.kind)

    monkeypatch.setattr(v, "group_post", post)
    over = GroupPost("disarmed", kind="disarmed", incident="incident_1")
    await v.handle([over])
    await _settle()
    assert posts == ["disarmed"]
    v.duress_start("Alice")
    await v.handle([over])
    await _settle()
    assert posts == ["disarmed"]


async def test_the_service(hass, house):
    v, calls = house
    await hass.services.async_call("vigie_alarm", "duress", {"action": "test"}, blocking=True)
    await _settle()
    told = [d for n, d in calls if n == FRIEND]
    assert len(told) == 1 and told[0]["title"].startswith("🧪") and v.duress.record is None
    await hass.services.async_call("vigie_alarm", "duress", {"reason": "desk button"}, blocking=True)
    await _settle()
    assert "desk button" in [d for n, d in calls if n == FRIEND][-1]["message"] and v.duress.record
    await hass.services.async_call("vigie_alarm", "duress", {"action": "stop"}, blocking=True)
    assert v.duress.record is None


async def test_nobody_to_tell(hass, hass_storage):
    await _start(hass, hass_storage)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call("vigie_alarm", "duress", {}, blocking=True)
    hass.data["vigie_alarm"].stop()


async def test_it_goes_on_after_a_restart(hass, house):
    v, calls = house
    await _armed(v)
    await _disarm(hass, "5678")
    folder = v.duress.record
    saved = json.loads(json.dumps(v._data_to_save()["duress"]))
    assert saved["record"] == folder and saved["opened"] == ["living"]
    entry = hass.config_entries.async_entries("vigie_alarm")[0]
    await hass.config_entries.async_reload(entry.entry_id)
    await _settle()
    again = hass.data["vigie_alarm"]
    assert again is not v and again.duress.record == folder and again._capture["duress"]["folder"] == folder
    assert again._duress_opened == {"living"}


async def test_im_on_it(hass, house, hass_admin_user):
    v, calls = house
    v.duress_start("Alice")
    await _settle()
    call = next(d for n, d in calls if n == FRIEND)
    logged = len([1 for n, _ in calls if n == "logbook.log"])
    hass.bus.async_fire("mobile_app_notification_action", {"action": call["data"]["actions"][0]["action"]},
                        context=Context(user_id=hass_admin_user.id))
    await _settle()
    told = [d for n, d in calls if n == FRIEND]
    assert len(told) == 2 and hass_admin_user.name in told[1]["message"] and v.duress.record
    assert len([1 for n, _ in calls if n == "logbook.log"]) == logged and not [1 for n, _ in calls if n == OWNER]


class DownDrive:
    folder = "root"

    def __init__(self):
        self.up = False

    async def _answer(self):
        if not self.up:
            raise ApiError(0, "no answer", "network")

    async def subfolder(self, name):
        await self._answer()
        return name

    async def upload(self, *_a, **_k):
        await self._answer()
        return "id"

    async def ping(self):
        await self._answer()

    async def list_names(self, _parent):
        return set()

    async def find(self, *_):
        return None

    async def update(self, *_a, **_k):
        await self._answer()

    def folder_url(self, name):
        return ""

    def forget(self, _name):
        return None


def _told(calls):
    return [d for n, d in calls if n in (OWNER, "logbook.log")]


@pytest.mark.parametrize("hidden", [True, False])
async def test_drive_down_gives_nothing_away(hass, house, monkeypatch, tmp_path, hidden):
    """An outage of Drive meanwhile: told for an incident's files, never for a call for help's."""
    from custom_components.vigie_alarm import cloud, resend
    from custom_components.vigie_alarm.core import uplink

    v, calls = house
    monkeypatch.setattr(cloud, "UPLOAD_PAUSES", (0,))
    monkeypatch.setattr(uplink, "DOWN_AFTER", 1)
    object.__setattr__(v.cfg.storage, "root", str(tmp_path))
    monkeypatch.setattr(resend, "resend_pause", lambda *_: 0.05)
    if hidden:
        v.duress_start("Alice")
        await _settle()
    v.drive = drive = DownDrive()
    folder = v.duress.record or "incident_20260101_000000"
    picture = tmp_path / "living_1.jpg"
    picture.write_bytes(b"x")
    calls.clear()
    v._send_to_incident([str(picture)], folder)
    await _settle()
    assert folder in v._held and v._uplink.down
    if hidden:
        v.duress_stop()  # over, its files still waiting
    drive.up = True
    async with asyncio.timeout(5):
        while v._held:
            await asyncio.sleep(0.02)
    await _settle()
    said = [d for d in _told(calls) if "privacy" not in str(d) and "cameras" not in str(d)]
    assert not v._uplink.down
    if hidden:
        assert said == []
    else:  # the outage and its end: two notifications, their journal lines
        assert len([d for n, d in calls if n == OWNER]) == 2 and len(said) >= 5


async def test_drive_refusing_gives_nothing_away(hass, house, monkeypatch):
    v, calls = house

    async def refused(*_a, **_k):
        return "failed"

    monkeypatch.setattr(v, "_try_upload", refused)
    v.duress_start("Alice")
    await _settle()
    calls.clear()
    await v._upload_batch(["/a.jpg"], v.duress.record, False)
    assert _told(calls) == []
    await v._upload_batch(["/a.jpg"], "incident_20260101_000000", False)
    await _settle()
    assert [n for n, _ in calls] == [OWNER]


async def test_whatsapp_down_gives_nothing_away(hass, house, monkeypatch):
    from custom_components.vigie_alarm import duress
    from custom_components.vigie_alarm.core.whatsapp import WahaError

    class Down:
        async def send_text(self, *_):
            raise WahaError("down")

        async def session(self, *_):
            raise WahaError("down")

    v, calls = house
    monkeypatch.setattr(duress, "CHAT_TRIES", (0, 0, 0))
    v.waha = Down()
    stats = dict(v.wa_stats)
    calls.clear()
    await v._duress_chat("1@c.us", "help", pictures=False)
    await _settle()
    assert _told(calls) == [] and v.wa_stats == stats


async def test_a_resident_who_is_out(hass, hass_storage, house, monkeypatch):
    """Told while surely out; the message leaves their phone when they come home."""
    v, calls = house
    entry = hass.config_entries.async_entries("vigie_alarm")[0]
    await hass.config_entries.async_unload(entry.entry_id)
    away = {"latitude": hass.config.latitude + 1, "longitude": hass.config.longitude}
    hass.states.async_set("person.alice", "not_home", away)
    hass.states.async_set("person.bob", "not_home", away)
    store = hass.data["vigie_alarm_config"]
    text = HOUSE.replace("to: [notify.friend]", "to: [residents]").replace("}]\nlanguage", ", presence: person.alice, notify: notify.alice}, "
        "{name: Bob, type: resident, presence: person.bob, notify: notify.bob}]\nlanguage")
    from custom_components.vigie_alarm.core import document
    hass_storage["vigie_alarm.config"]["data"]["doc"] = store.doc = document.load(text)

    def phone(name):
        async def run(call):
            calls.append((name, dict(call.data)))
        hass.services.async_register("notify", name, run)

    phone("alice")
    phone("bob")
    await hass.config_entries.async_setup(entry.entry_id)
    await _settle()
    v = hass.data["vigie_alarm"]
    assert v.duress_out() == set()  # out since when isn't known yet
    for who in v.resident_left:
        v.resident_left[who] -= 700
    assert v.duress_out() == {"Alice", "Bob"}
    calls.clear()
    v.duress_start("Alice")
    await _settle()
    assert [n for n, _ in calls if n in ("alice", "bob")] == ["bob"]
    hass.states.async_set("person.bob", "Work", away)  # from one place to another
    await _settle()
    assert v.duress_out() == {"Alice", "Bob"} and len([1 for n, _ in calls if n == "bob"]) == 1
    hass.states.async_set("person.bob", "home")
    await _settle()
    assert [d["message"] for n, d in calls if n == "bob"][1:] == ["clear_notification"] * 2 and v.duress_out() == {"Alice"}
    hass.states.async_set("person.alice", "not_home", {**away, "latitude": hass.config.latitude})  # at the corner
    await _settle()
    assert v.duress_out() == set()
