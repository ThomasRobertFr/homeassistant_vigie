"""The configuration editor inside a real Home Assistant: the Store, the panel's
commands (config_store.py, config_panel.py) and a refused configuration.

They need pytest-homeassistant-custom-component, and are skipped without it:
    (see docs/development.md, "Tests" for the command)
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

# The plugin's testing config ships a `custom_components` package that shadows ours: add this repository's.
_ROOT = Path(__file__).resolve().parents[2]
try:
    import custom_components  # noqa: E402
except ImportError:
    sys.path.insert(0, str(_ROOT))
    import custom_components  # noqa: E402
_CC = str(_ROOT / "custom_components")
if _CC not in list(custom_components.__path__):
    custom_components.__path__.append(_CC)

from homeassistant.core import HomeAssistant, callback  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402
from vigie_core import document  # noqa: E402 - loaded by conftest.py

VIGIE_YAML = """\
access: [{name: Alice, type: resident, code: !secret alarm_code}]
language: en
notify: {targets: [notify.mobile_app_phone]}
tts: {entity: tts.test}
entry: {zone: living}
night: {zone: living}
zones:
  living:
    night: false
    contacts: [{entity: binary_sensor.front_door, name: Front door, main: true}]
    sirens: [switch.siren_1_alarm]
    speakers: [{entity: media_player.living, volume: 0.6}]
summary: {every: 120}
"""


@pytest.fixture(autouse=True)
def _custom(enable_custom_integrations, hass: HomeAssistant, tmp_path):
    hass.config.config_dir = str(tmp_path)
    (tmp_path / "secrets.yaml").write_text('alarm_code: "4321"\nguest_code: "5678"\n')
    yield


GOOGLE = "access: [{name: Google, type: google, code: !secret google_alarm_pin}, "


async def _start(hass: HomeAssistant, hass_storage, text=VIGIE_YAML):
    """Start Vigie on a Store holding `text` (None: no Store, a first start)."""
    if text is not None:
        hass_storage["vigie_alarm.config"] = {"version": 1, "minor_version": 1, "key": "vigie_alarm.config", "data": {
            "doc": document.load(text), "revision": 1, "saved_at": 1.0, "source": "panel", "history": [], "defaults": 2}}
    hass.services.async_register("logbook", "log", lambda call: None)  # the journal's entries
    entry = MockConfigEntry(domain="vigie_alarm", title="Vigie", data={})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _ws(client, **msg):
    await client.send_json_auto_id(msg)
    return await client.receive_json()


async def test_edit_and_save(hass: HomeAssistant, hass_storage, hass_ws_client):
    await _start(hass, hass_storage)
    vigie, store = hass.data["vigie_alarm"], hass.data["vigie_alarm_config"]
    assert store.revision == 1
    assert store.doc["access"][0]["code"] == {"!secret": "alarm_code"}  # a reference, never the value
    assert vigie.cfg.access[0].code == "4321"
    client = await hass_ws_client(hass)

    r = await _ws(client, type="vigie_alarm/setup")
    assert r["success"] and r["result"]["saved"] is None  # nothing waits: the running configuration
    r = await _ws(client, type="vigie_alarm/config")
    assert r["success"], r
    res = r["result"]
    assert res["running"] and res["values"]["summary.every"] == "2 min"
    assert "code: !secret alarm_code" in res["yaml"] and "4321" not in str(res)

    # saved: Vigie goes on with what it started with
    r = await _ws(client, type="vigie_alarm/config_save", revision=1, changes={"summary.every": 90})
    assert r["success"], r
    assert r["result"]["changed"] == r["result"]["status"]["pending"] == ["summary.every"]
    assert vigie.cfg.summary.every == 120 and store.revision == 2

    # an editor still on revision 1: refused
    r = await _ws(client, type="vigie_alarm/config_save", revision=1, changes={"summary.every": 60})
    assert not r["success"] and r["error"]["code"] == "stale"

    # a value Vigie refuses: nothing saved
    r = await _ws(client, type="vigie_alarm/config_save", revision=2, changes={"alarm.entry": 9999})
    assert not r["success"] and r["error"]["code"] == "invalid" and "alarm.entry" in r["error"]["message"]
    assert store.revision == 2

    # the whole YAML
    text = r2 = (await _ws(client, type="vigie_alarm/config"))["result"]["yaml"]
    assert "\n# triggered:\n" in text  # absent: commented out, with its defaults
    text += "triggered:\n  sustain: 900\n"
    r = await _ws(client, type="vigie_alarm/config_check", yaml=text)
    assert r["success"] and r["result"]["changed"] == ["triggered.sustain"], r
    r = await _ws(client, type="vigie_alarm/config_save", revision=2, yaml=text)
    assert r["success"], r
    assert r["result"]["changed"] == ["triggered.sustain"]
    assert vigie.cfg.triggered.sustain == 300
    assert r["result"]["status"]["pending"] == ["summary.every", "triggered.sustain"]
    assert store.doc["triggered"] == {"sustain": 900} and r2

    # back to an older version
    r = await _ws(client, type="vigie_alarm/config_save", revision=3, restore=1)
    assert r["success"], r
    assert store.revision == 4 and store.doc["summary"]["every"] == 120
    assert r["result"]["status"]["pending"] == []  # back to what Vigie runs: nothing to apply
    assert [h["revision"] for h in r["result"]["status"]["history"]] == [3, 2, 1]

    # a nullable section turned off: the Zigbee sirens don't chime
    r = await _ws(client, type="vigie_alarm/config_save", revision=4, changes={"sounds.chime.zigbee": False})
    assert r["success"], r
    assert store.doc["sounds"] == {"chime": {"zigbee": None}} and r["result"]["off"] == ["sounds.chime.zigbee"]
    r = await _ws(client, type="vigie_alarm/config_save", revision=5, changes={"sounds.chime.zigbee": None})
    assert r["success"] and "sounds" not in store.doc and r["result"]["off"] == []
    r = await _ws(client, type="vigie_alarm/config_save", revision=6, changes={"sounds.alarm": False})
    assert not r["success"] and "can't be turned off" in r["error"]["message"]

    # an optional section turned on, then off
    r = await _ws(client, type="vigie_alarm/config_save", revision=6, changes={"vacation": {}})
    assert r["success"], r
    assert store.doc["vacation"] == {} and "vacation" in r["result"]["present"]
    r = await _ws(client, type="vigie_alarm/config_save", revision=7, changes={"vacation": None})
    assert r["success"] and "vacation" not in store.doc

    # one that needs a setting: refused without it, saved with it
    c = await _ws(client, type="vigie_alarm/config_check", changes={"garden": {}})
    assert not c["success"] and c["error"]["message"] == "garden.zone: missing"
    c = await _ws(client, type="vigie_alarm/config_check", changes={"garden": {}, "garden.zone": "living"})
    assert c["success"] and "garden.zone" in c["result"]["changed"], c

    # a list of records, as the form sends it: the secret stays a reference, empty keys are left out
    assert r["result"]["values"]["access"] == [{"name": "Alice", "type": "resident", "code": "!secret alarm_code"}]
    codes = [{"name": "Alice", "type": "resident", "code": "!secret alarm_code", "stay": None, "presence": []},
             {"name": "Guest", "type": "visitor", "code": "!secret guest_code", "duress_code": None, "stay": "7200"}]
    r = await _ws(client, type="vigie_alarm/config_save", revision=8, changes={"access": codes})
    assert r["success"], r
    assert store.doc["access"] == [{"name": "Alice", "type": "resident", "code": {"!secret": "alarm_code"}},
                                   {"name": "Guest", "type": "visitor", "code": {"!secret": "guest_code"}, "stay": 7200}]
    r = await _ws(client, type="vigie_alarm/config_save", revision=9, changes={"access": codes[1:]})
    assert not r["success"] and "resident" in r["error"]["message"]  # no resident's code left: refused

    # the zones, as the Setup tab's editor sends them: unchanged, then a zone added
    r = await _ws(client, type="vigie_alarm/config")
    zones = r["result"]["values"]["zones"]
    assert zones["living"]["contacts"] == [{"entity": "binary_sensor.front_door", "name": "Front door", "main": True}]
    assert zones["living"]["sirens"] == [{"entity": "switch.siren_1_alarm", "~short": True}]
    r = await _ws(client, type="vigie_alarm/config_save", revision=9, changes={"zones": zones})
    assert r["success"] and r["result"]["status"]["revision"] == 9  # nothing changed: nothing saved
    setup = await _ws(client, type="vigie_alarm/setup")
    assert setup["success"] and setup["result"]["saved"] == 9  # the codes aren't applied: the saved one
    kitchen = {"name": "Kitchen", "area": None, "contacts": [{"entity": "binary_sensor.kitchen_window",
                                                              "name": "Kitchen window", "main": None}],
               "sirens": [], "camera": None}
    r = await _ws(client, type="vigie_alarm/config_save", revision=9, changes={"zones": {**zones, "kitchen": kitchen}})
    assert r["success"], r
    assert store.doc["zones"]["kitchen"] == {"name": "Kitchen", "contacts": [{"entity": "binary_sensor.kitchen_window",
                                                                              "name": "Kitchen window"}]}
    assert store.doc["zones"]["living"]["sirens"] == ["switch.siren_1_alarm"]  # kept as written
    assert store.doc["zones"]["living"]["night"] is False  # shown as "off", given back unchanged: kept as written
    assert "zones" in r["result"]["status"]["pending"]
    r = await _ws(client, type="vigie_alarm/config_save", revision=10, changes={"messages": {"intrusion": "Out!", "welcome": None}})
    assert r["success"] and store.doc["messages"] == {"intrusion": "Out!"}, r
    setup = await _ws(client, type="vigie_alarm/setup")  # the saved configuration's, until it is applied
    assert setup["result"]["saved"] == 11 and [z["key"] for z in setup["result"]["zones"]] == ["living", "kitchen"]


async def test_a_part_edited_as_yaml(hass: HomeAssistant, hass_storage, hass_ws_client):
    """Shown with what isn't saved yet, saved in one revision with the form's changes, and checked like them."""
    await _start(hass, hass_storage)
    client, store = await hass_ws_client(hass), hass.data["vigie_alarm_config"]
    changes = {"summary.every": 90}
    r = await _ws(client, type="vigie_alarm/config_yaml", path="summary", changes=changes)
    assert r["success"] and "\n  every: 90\n" in r["result"]["yaml"] and store.revision == 1, r
    text = (await _ws(client, type="vigie_alarm/config_yaml", path="zones.living"))["result"]["yaml"]
    parts = {"zones.living": text.replace("Front door", "Main door"), "alarm.exit": "exit:\n  away: 45\n"}
    r = await _ws(client, type="vigie_alarm/config_yaml", path="alarm", parts=parts)  # a part inside another
    assert "    away: 45\n" in r["result"]["yaml"]
    r = await _ws(client, type="vigie_alarm/config_yaml", path="access")
    assert "code: !secret alarm_code" in r["result"]["yaml"]
    r = await _ws(client, type="vigie_alarm/config_save", revision=1, changes=changes, parts=parts)
    assert r["success"] and r["result"]["changed"] == ["alarm.exit.away", "summary.every", "zones"], r
    assert store.revision == 2 and store.doc["zones"]["living"]["contacts"][0]["name"] == "Main door"

    for bad, said in (({"access": "access: [{name: Bob, type: resident, code: '9876x'}]\n"}, "4 to 8 digits"), ({"alarm": "alarm:\n  entry: 9999\n"}, "alarm."),
                      ({"zones.living": ""}, "zones.living"), ({"zones.other": "other: {}"}, "zones.other")):
        r = await _ws(client, type="vigie_alarm/config_save", revision=2, changes={}, parts=bad)
        assert not r["success"] and r["error"]["code"] == "invalid" and said in r["error"]["message"], r
        assert "9876" not in str(r)
    r = await _ws(client, type="vigie_alarm/config_save", revision=2, restore=1, parts=parts)
    assert not r["success"] and store.revision == 2


async def test_a_refused_configuration_keeps_the_editor(hass: HomeAssistant, hass_storage, hass_ws_client):
    await _start(hass, hass_storage, VIGIE_YAML.replace("entry: {zone: living}", "entry: {zone: {garage: 1}}"))
    assert "vigie_alarm" not in hass.data
    store = hass.data["vigie_alarm_config"]
    assert "entry.zone: unknown zone" in store.startup_error
    client = await hass_ws_client(hass)
    r = await _ws(client, type="vigie_alarm/config")  # a mapping where a text goes: the editor still opens
    assert r["success"] and not r["result"]["running"] and r["result"]["values"]["entry.zone"] == {"garage": 1}
    assert "unknown zone" in r["result"]["status"]["startup_error"]
    r = await _ws(client, type="vigie_alarm/setup")
    assert not r["success"] and r["error"]["code"] == "not_running"
    r = await _ws(client, type="vigie_alarm/config_save", revision=1, changes={"entry.zone": "living"})
    assert r["success"], r
    assert store.doc["entry"]["zone"] == "living"
    r = await _ws(client, type="vigie_alarm/setup")  # the Setup tab shows what it will start with
    assert r["success"] and r["result"]["saved"] == 2 and r["result"]["zones"][0]["key"] == "living"


async def _apply(client, **msg):
    return await _ws(client, type="vigie_alarm/config_apply", **msg)


async def test_apply_makes_vigie_run_what_is_saved(hass: HomeAssistant, hass_storage, hass_ws_client):
    await _start(hass, hass_storage)
    old, store = hass.data["vigie_alarm"], hass.data["vigie_alarm_config"]
    client = await hass_ws_client(hass)
    zones = {**store.doc["zones"], "attic": {"sirens": ["siren.attic"]}}
    text = document.dump({**store.doc, "zones": zones, "summary": {"every": 90}})
    assert (await _ws(client, type="vigie_alarm/config_save", revision=1, yaml=text))["success"]
    assert not hass.states.get("binary_sensor.vigie_siren_attic_unreachable")
    r = await _apply(client)
    await hass.async_block_till_done()
    assert r["success"] and r["result"]["running"] and r["result"]["status"]["pending"] == [], r
    new = hass.data["vigie_alarm"]
    assert new is not old and new.cfg.summary.every == 90 and "attic" in new.cfg.zones
    assert hass.data["vigie_alarm_config"] is store and store.revision == 2
    assert hass.states.get("alarm_control_panel.vigie").state == "disarmed"
    assert hass.states.get("binary_sensor.vigie_siren_attic_unreachable")  # a new zone's entities too
    assert "settings applied (Vigie tools): summary.every, zones" in str(new.sessions.system_events)
    assert (await _ws(client, type="vigie_alarm/setup"))["result"]["saved"] is None
    assert (await _apply(client))["success"]  # again, nothing saved since: a secret may have changed


async def test_apply_is_refused_when_the_alarm_is_needed(hass: HomeAssistant, hass_storage, hass_ws_client):
    from homeassistant.core import CoreState

    await _start(hass, hass_storage)
    v = hass.data["vigie_alarm"]
    client = await hass_ws_client(hass)

    async def refused(code, **msg):
        r = await _apply(client, **msg)
        assert not r["success"] and r["error"]["code"] == code, r
        assert hass.data["vigie_alarm"] is v

    await v.alarm_request("arm", "armed_away", by="Alice")
    await refused("armed", force=True)  # during the exit delay already: unless the caller says it knows
    await v.handle(v.engine.timer_fired("alarm_exit"))
    await refused("armed")
    v.engine.garden_first = 1.0
    await refused("detection", armed=True, force=True)
    v.engine.garden_first = None
    checking = v._spawn(asyncio.sleep(60), "person check living")
    await refused("detection", armed=True, force=True)
    checking.cancel()
    await hass.async_block_till_done()
    for state in ("off", "on"):
        hass.states.async_set("binary_sensor.front_door", state)
    await hass.async_block_till_done()
    assert v.engine.state == "pending"
    await refused("alarm", armed=True, force=True)
    await v.alarm_request("trigger")
    assert v.engine.state == "triggered"
    await refused("alarm", armed=True, force=True)
    await v.alarm_request("disarm", by="Alice")
    await hass.async_block_till_done()
    v.drill = {}
    await refused("test_alarm", armed=True, force=True)
    v.drill = None
    v.hazards.record = "hazard_1"
    await refused("hazard", force=True)
    v.hazards.record = None
    async with v._hazard_lock:  # its sirens being stopped
        await refused("finishing", force=True)
    hass.set_state(CoreState.starting)
    await refused("starting")
    hass.set_state(CoreState.running)
    v.drive, v._held = object(), {"incident_1": {"a.jpg": None}}
    await refused("uploading")
    v._held = {}
    sending = v._spawn(asyncio.sleep(60), "past-hour upload")
    await refused("uploading")
    assert (await _apply(client, force=True))["success"]
    await hass.async_block_till_done()
    assert sending.cancelled() and hass.data["vigie_alarm"] is not v


async def test_applied_while_armed_the_alarm_comes_back_as_it_was(hass: HomeAssistant, hass_storage, hass_ws_client, monkeypatch):
    """The exit delay goes on, then the mode with what is ignored, then a visit with its end and its record."""
    from custom_components.vigie_alarm.capture import CaptureMixin

    async def nothing(*_a, **_k):
        """No camera to read."""

    for name in ("start_capture", "capture_sync", "stop_capture"):
        monkeypatch.setattr(CaptureMixin, name, nothing)
    hass.states.async_set("binary_sensor.front_door", "on")
    await _start(hass, hass_storage, VIGIE_YAML.replace("    night: false\n", "    night: false\n    camera: {image: camera.a}\n"))
    client = await hass_ws_client(hass)
    v = hass.data["vigie_alarm"]

    async def applied(**msg):
        r = await _apply(client, armed=True, **msg)
        await hass.async_block_till_done()
        new = hass.data["vigie_alarm"]
        assert r["success"] and new is not v, r
        return new

    await v.alarm_request("arm", "armed_away", by="Alice")
    end = v.engine.deadline
    v = await applied()
    assert v.engine.state == "arming" and v.engine.deadline == pytest.approx(end, abs=0.01) and "alarm_exit" in v._timers
    await v.handle(v.engine.timer_fired("alarm_exit"))
    ignored = list(v.engine.bypassed)
    assert ignored == ["binary_sensor.front_door"]
    v = await applied()
    assert v.engine.state == "armed_away" and v.engine.bypassed == ignored and v.engine.changed_by == "Alice"
    assert hass.states.get("alarm_control_panel.vigie").state == "armed_away"
    assert await v.set_quiet("visit", source="test")
    record, quiet = v.engine.visit_record, v.quiet
    assert record and quiet.until
    v = await applied()
    assert v.engine.visitor and v.quiet == quiet and v.engine.visit_record == record and "visit_end" in v._timers
    v.drive, v._held = object(), {"incident_1": {"a.jpg": None}}
    r = await _apply(client, armed=True)
    assert r["error"]["code"] == "uploading"  # each is agreed to on its own
    r = await _apply(client, force=True)
    assert r["error"]["code"] == "armed" and hass.data["vigie_alarm"] is v
    v._held = {}
    v.drive = None


def test_the_tasks_that_send_files_or_check_exist():
    """Vigie.busy finds them by name."""
    from custom_components.vigie_alarm.vigie import CHECKING_TASKS, SENDING_TASKS

    code = "".join(p.read_text() for p in (_ROOT / "custom_components" / "vigie_alarm").glob("*.py"))
    assert [n for n in SENDING_TASKS if f'), "{n}")' not in code] == []
    assert [n for n in CHECKING_TASKS if f'), "{n}"' not in code and f'), f"{n} ' not in code] == []


async def test_apply_keeps_vigie_when_the_configuration_would_be_refused(hass: HomeAssistant, hass_storage, hass_ws_client, tmp_path):
    await _start(hass, hass_storage)
    v = hass.data["vigie_alarm"]
    client = await hass_ws_client(hass)
    assert (await _ws(client, type="vigie_alarm/config_save", revision=1, changes={"summary.every": 90}))["success"]
    (tmp_path / "secrets.yaml").write_text("other: 1\n")
    r = await _apply(client)
    assert not r["success"] and r["error"]["code"] == "invalid" and "alarm_code" in r["error"]["message"]
    assert hass.data["vigie_alarm"] is v and hass.states.get("alarm_control_panel.vigie").state == "disarmed"


async def test_apply_starts_a_vigie_whose_configuration_is_fixed(hass: HomeAssistant, hass_storage, hass_ws_client):
    from homeassistant.components import persistent_notification

    notes = lambda: hass.data.get(persistent_notification.DOMAIN, {})  # noqa: E731
    await _start(hass, hass_storage, VIGIE_YAML.replace("entry: {zone: living}", "entry: {zone: attic}"))
    assert "vigie_alarm" not in hass.data and "vigie_alarm_config" in notes()
    client = await hass_ws_client(hass)
    r = await _apply(client)
    assert not r["success"] and r["error"]["code"] == "invalid"
    assert (await _ws(client, type="vigie_alarm/config_save", revision=1, changes={"entry.zone": "living"}))["success"]
    r = await _apply(client)
    await hass.async_block_till_done()
    assert r["success"] and r["result"]["running"] and r["result"]["status"]["startup_error"] == "", r
    assert hass.states.get("alarm_control_panel.vigie").state == "disarmed" and "vigie_alarm_config" not in notes()


async def test_apply_says_when_vigie_does_not_come_back(hass: HomeAssistant, hass_storage, hass_ws_client, monkeypatch):
    from custom_components.vigie_alarm.vigie import Vigie

    await _start(hass, hass_storage)
    client = await hass_ws_client(hass)

    async def broken(self):
        raise RuntimeError("no")
    monkeypatch.setattr(Vigie, "load_journal", broken)
    r = await _apply(client)
    assert not r["success"] and r["error"]["code"] == "not_started", r


async def test_a_save_during_an_apply_waits_for_it(hass: HomeAssistant, hass_storage, hass_ws_client):
    await _start(hass, hass_storage)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "vigie_alarm/config_apply"})
    await client.send_json_auto_id({"type": "vigie_alarm/config_save", "revision": 1, "changes": {"summary.every": 90}})
    applied, saved = await client.receive_json(), await client.receive_json()
    assert applied["success"] and saved["success"], (applied, saved)
    store = hass.data["vigie_alarm_config"]
    assert store.revision == 2 and saved["result"]["status"]["pending"] == ["summary.every"]
    assert hass.data["vigie_alarm"].cfg.summary.every == 120


async def test_only_an_admin_applies(hass: HomeAssistant, hass_storage, hass_ws_client, hass_read_only_access_token):
    await _start(hass, hass_storage)
    v = hass.data["vigie_alarm"]
    r = await _apply(await hass_ws_client(hass, hass_read_only_access_token))
    assert not r["success"] and r["error"]["code"] == "unauthorized" and hass.data["vigie_alarm"] is v


async def test_without_vigie_each_command_says_the_alarm_is_off(hass: HomeAssistant, hass_storage, hass_ws_client):
    """Vigie not running: `not_running` with its words, never Home Assistant's "Unknown error"; the settings still work."""
    await _start(hass, hass_storage, VIGIE_YAML.replace("main: true", "main: false"))
    assert "vigie_alarm" not in hass.data
    client = await hass_ws_client(hass)
    from custom_components.vigie_alarm import panel
    settings = {"config", "config_check", "config_save", "config_apply", "config_yaml", "setup"}
    fields = {"capture_images": {"room": "living", "at": 1}, "camera_health": {"since": 0, "until": 60, "step": 60},
              "image": {"room": "living"}, "frigate_still": {"room": "living", "t": 1},
              "frigate_vod": {"room": "living", "start": 1, "end": 2}, "set_test_mode": {"on": False},
              "set_quiet": {"mode": "visit"}}
    commands = {c.removeprefix("vigie_alarm/") for c in hass.data["websocket_api"] if c.startswith("vigie_alarm/")}
    assert len(commands - settings) == 11
    for c in commands - settings:
        r = await _ws(client, type=f"vigie_alarm/{c}", **fields.get(c, {}))
        assert not r["success"] and r["error"] == {"code": "not_running", "message": panel.NOT_RUNNING}, c
    assert "the alarm is off" in panel.NOT_RUNNING
    r = await _ws(client, type="vigie_alarm/config")
    assert r["success"] and not r["result"]["running"]
    r = await _ws(client, type="vigie_alarm/config_yaml", path="zones.living")
    assert r["success"] and r["result"]["yaml"].startswith("living:")
    r = await _ws(client, type="vigie_alarm/config_check", yaml=VIGIE_YAML)
    assert r["success"]
    r = await _ws(client, type="vigie_alarm/config_save", revision=1, yaml=VIGIE_YAML)
    assert r["success"]


async def test_a_first_start_takes_its_configuration_from_the_editor(hass: HomeAssistant, hass_storage, hass_ws_client):
    await _start(hass, hass_storage, None)
    assert "vigie_alarm" not in hass.data
    store = hass.data["vigie_alarm_config"]
    assert store.startup_error == "no configuration yet" and store.revision == 0
    client = await hass_ws_client(hass)
    r = await _ws(client, type="vigie_alarm/config")
    assert r["success"] and not r["result"]["running"], r
    r = await _ws(client, type="vigie_alarm/config_save", revision=0, yaml=VIGIE_YAML)
    assert r["success"], r
    assert store.revision == 1 and store.source == "panel (YAML)"


async def test_vigie_is_added_from_a_config_flow_and_unloaded(hass: HomeAssistant, hass_storage):
    hass_storage["vigie_alarm.config"] = {"version": 1, "minor_version": 1, "key": "vigie_alarm.config", "data": {
        "doc": document.load(VIGIE_YAML), "revision": 1, "saved_at": 1.0, "source": "panel", "history": []}}
    hass.services.async_register("logbook", "log", lambda call: None)
    r = await hass.config_entries.flow.async_init("vigie_alarm", context={"source": "user"})
    assert r["type"] == "form"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    assert r["type"] == "create_entry"
    await hass.async_block_till_done()
    assert "vigie_alarm" in hass.data and hass.states.get("alarm_control_panel.vigie")
    assert hass.services.has_service("vigie_alarm", "test_sounds")
    again = await hass.config_entries.flow.async_init("vigie_alarm", context={"source": "user"})
    assert again["type"] == "abort"  # one Vigie
    entry = hass.config_entries.async_entries("vigie_alarm")[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert "vigie_alarm" not in hass.data and not hass.services.has_service("vigie_alarm", "test_sounds")


async def test_a_reloaded_vigie_never_writes_its_journal_again(hass: HomeAssistant, hass_storage):
    """After a reload, HA stopping must not write the unloaded Vigie's journal over the new one's."""
    from homeassistant.const import EVENT_HOMEASSISTANT_FINAL_WRITE, EVENT_HOMEASSISTANT_STOP

    hass_storage["vigie_alarm.config"] = {"version": 1, "minor_version": 1, "key": "vigie_alarm.config", "data": {
        "doc": document.load(VIGIE_YAML), "revision": 1, "saved_at": 1.0, "source": "panel", "history": []}}
    hass.services.async_register("logbook", "log", lambda call: None)
    entry = MockConfigEntry(domain="vigie_alarm", title="Vigie")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    old = hass.data["vigie_alarm"]
    old.sessions.record_event({"kind": "action", "msg": "before the reload"})
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    msgs = lambda: [e.get("msg") for e in hass_storage["vigie_alarm.journal"]["data"]["system_events"]]  # noqa: E731
    assert "before the reload" in msgs()  # on disk before the new Vigie loaded it
    new = hass.data["vigie_alarm"]
    assert new is not old and old._stop_listener is None
    old.sessions.record_event({"kind": "action", "msg": "stale"})
    old._save(0)  # a callback left over: nothing written
    new.sessions.record_event({"kind": "action", "msg": "after the reload"})
    new._save(0)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    assert "after the reload" in msgs() and "stale" not in msgs()



async def test_old_stores_taken_over_once(hass: HomeAssistant, hass_storage):
    """The Stores of the integration's first domain, vigie: the alarm starts on them, under the current names."""
    hass_storage["vigie.config"] = {"version": 1, "minor_version": 1, "key": "vigie.config", "data": {
        "doc": document.load(VIGIE_YAML), "revision": 3, "saved_at": 1.0, "source": "panel", "history": []}}
    hass_storage["vigie.journal"] = {"version": 1, "minor_version": 1, "key": "vigie.journal", "data": {}}
    hass_storage["vigie_alarm.journal"] = {"version": 1, "minor_version": 1, "key": "vigie_alarm.journal",
                                           "data": {"kept": True}}  # a current Store is never replaced
    hass.services.async_register("logbook", "log", lambda call: None)
    r = await hass.config_entries.flow.async_init("vigie_alarm", context={"source": "user"})
    await hass.config_entries.flow.async_configure(r["flow_id"], {})
    await hass.async_block_till_done()
    assert hass.states.get("alarm_control_panel.vigie") and hass.data["vigie_alarm_config"].revision == 3
    assert "vigie.config" not in hass_storage and hass_storage["vigie_alarm.config"]["data"]["revision"] == 3
    assert "vigie.journal" in hass_storage and hass_storage["vigie_alarm.journal"]["data"].get("kept")
    entry = hass.config_entries.async_entries("vigie_alarm")[0]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_vigie_pings_the_cameras_itself(hass: HomeAssistant, hass_storage, hass_ws_client, monkeypatch):
    """ping.py: only the configuration's addresses, the signal, a camera lost, pings that can't be sent."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    from custom_components.vigie_alarm import ping as P

    def camera(domain: str, data: dict, cams: int) -> list[str]:
        conf = MockConfigEntry(domain=domain, data=data)
        conf.add_to_hass(hass)
        return [er.async_get(hass).async_get_or_create(
            "camera", domain, f"{domain}{i}", config_entry=conf, device_id=dr.async_get(hass).async_get_or_create(
                config_entry_id=conf.entry_id, identifiers={(domain, str(i))}).id).entity_id for i in range(cams)]

    [own, other, asleep] = [camera(f"tapo{i}", {"host": f"10.0.0.{i}", "ip_address": f"10.0.0.{i}"}, 1)[0] for i in (4, 9, 7)]
    answers: dict = {"10.0.0.4": 12.0}
    asked = []

    def ping_all(hosts):
        asked.append(hosts)
        if answers.get("error"):
            raise OSError("Operation not permitted")
        return {h: answers.get(h) for h in hosts}

    monkeypatch.setattr(P, "ping_all", ping_all)
    hass.states.async_set("sensor.rssi", "-61")
    text = VIGIE_YAML.replace("    night: false\n", f"    night: false\n    camera: {{image: {own}, host: 10.0.0.4, "
                              "signal: sensor.rssi, capture: false}\n")
    text = text.replace("summary:", f"  yard:\n    camera: {{image: {other}, capture: false}}\n"
                        f"  shed:\n    camera: {{image: {asleep}, host: 10.0.0.7, capture: false, ping: false}}\nsummary:")
    entry = await _start(hass, hass_storage, text)
    await hass.async_block_till_done(wait_background_tasks=True)
    vigie = hass.data["vigie_alarm"]
    assert vigie.ping_hosts == {"living": "10.0.0.4"} and asked[0] == ["10.0.0.4"]  # `yard`: its integration's address isn't taken
    assert vigie.engine.watched == {"living"} and vigie.engine.cam_up == {"living": True}
    assert hass.states.get("binary_sensor.vigie_camera_living_unreachable").state == "off"
    assert hass.states.get("binary_sensor.vigie_camera_yard_unreachable") is None
    client = await hass_ws_client(hass)
    setup = (await _ws(client, type="vigie_alarm/setup"))["result"]
    notes = {(i["code"], i.get("zone")) for i in setup["issues"]}
    assert next(i["level"] for i in setup["issues"] if i["code"] == "no_ping") == "warn"
    assert ("no_ping", "yard") in notes and not {("no_ping", "living"), ("no_ping", "shed")} & notes
    from custom_components.vigie_alarm.diagnostics import async_get_config_entry_diagnostics
    assert vigie.camera_pings()["living"]["host"] == "10.0.0.4"
    assert "10.0.0." not in str(await async_get_config_entry_diagnostics(hass, entry))

    answers.clear()  # it stops answering
    for _ in range(3):
        assert vigie.engine.cam_up["living"] is True
        await vigie._ping_round()
    assert vigie.engine.cam_up["living"] is False and vigie.camera_pings()["living"]["state"] == "off"
    assert vigie.health.current()[-1]["c"]["living"]["x"] == 1

    answers.update({"10.0.0.4": 9.0, "error": True})  # nothing can be sent: says nothing about the camera
    await vigie._ping_round()
    assert vigie.engine.cam_up["living"] is False and vigie.ping_failing
    setup = (await _ws(client, type="vigie_alarm/setup"))["result"]
    assert "ping_failing" in {i["code"] for i in setup["issues"]}
    answers.pop("error")
    await vigie._ping_round()
    assert vigie.engine.cam_up["living"] is True and vigie.ping_failing is None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_preset_move_reads_the_selects_options(hass: HomeAssistant, hass_storage):
    """privacy.py: a camera's presets come from its select's state, also there while it reads unavailable (private)."""
    from types import SimpleNamespace

    sent = []
    entry = await _start(hass, hass_storage)
    hass.services.async_register("select", "select_option", lambda call: sent.append(call.data["option"]))
    hass.services.async_register("homeassistant", "update_entity", lambda call: None)
    hass.states.async_set("select.living_preset", "unavailable", {"options": ["Normal", "Wall"]})
    vigie, cam = hass.data["vigie_alarm"], SimpleNamespace(key="living", preset_select="select.living_preset")
    await vigie._move(cam, "Normal")
    assert sent == ["Normal"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_save_never_reports_what_it_did_not_write(hass: HomeAssistant, hass_storage, hass_ws_client):
    await _start(hass, hass_storage)
    client = await hass_ws_client(hass)
    store = hass.data["vigie_alarm_config"]

    async def save(text):
        return await _ws(client, type="vigie_alarm/config_save", revision=store.revision, yaml=text)

    res = await save(VIGIE_YAML.replace("every: 120", "every: 120, evry: 90"))
    assert not res["success"] and "evry" in res["error"]["message"] and store.revision == 1
    res = await save(VIGIE_YAML.replace("{targets: [notify.mobile_app_phone]}", "[notify.other]"))
    assert res["success"] and store.revision == 2 and store.doc["notify"] == {"targets": ["notify.other"]}
    res = await save(VIGIE_YAML.replace("{targets: [notify.mobile_app_phone]}", "[notify.other]"))
    assert res["success"] and res["result"]["changed"] == [] and store.revision == 2  # really nothing to save


async def test_a_stored_short_form_is_shown_as_fields(hass: HomeAssistant, hass_storage, hass_ws_client):
    await _start(hass, hass_storage, VIGIE_YAML.replace("{targets: [notify.mobile_app_phone]}", "[notify.mobile_app_phone]")
                 .replace("    night: false\n", "    night: false\n    camera: {image: camera.a, capture: false, frigate: true}\n"))
    assert "vigie_alarm" in hass.data
    res = (await _ws(await hass_ws_client(hass), type="vigie_alarm/config"))["result"]
    assert res["values"]["notify.targets"] == ["notify.mobile_app_phone"]
    assert res["values"]["zones"]["living"]["camera"]["frigate"] == {}  # the zones' form, not a YAML box
    assert "    - notify.mobile_app_phone\n" in res["yaml"] and res["status"]["pending"] == []


# The same house, in an older shape and in the current one.
OLD_YAML = VIGIE_YAML.replace("entry: {zone: living}", """entry:
  zone: living
  warnings: [{before: 50, message: Old words.}]""").replace("    night: false\n", "    night: false\n    camera: "
    "{image: camera.a, capture: false, privacy: {switch: switch.a_privacy, drive: false, normal_when: away}}\n").replace(
    "summary:", "  yard:\n    camera: {image: camera.b, capture: false, privacy: null}\nperson_check: {stuck_reset_after: 60}\nsummary:")
CURRENT_YAML = VIGIE_YAML.replace("    night: false\n", "    night: false\n    camera: {image: camera.a, capture: false, "
    "privacy: {switch: switch.a_privacy, auto: false, watch_during: [away, vacation, visit]}}\n").replace(
    "summary:", "  yard:\n    camera: {image: camera.b, capture: false, privacy: {watch_during: "
    "[disarmed, home_and_night, away, vacation, visit]}}\n"
    "messages: {entry_warning: {before: [{before: 50, text: Old words.}]}}\nsummary:")


async def test_a_store_in_an_older_shape_starts_and_is_saved_in_the_current_one(hass: HomeAssistant, hass_storage, hass_ws_client):
    await _start(hass, hass_storage, OLD_YAML)
    vigie, store = hass.data["vigie_alarm"], hass.data["vigie_alarm_config"]
    assert vigie.cfg == await store.async_parse(document.load(CURRENT_YAML))
    assert store.doc == document.load(CURRENT_YAML)
    client = await hass_ws_client(hass)
    res = (await _ws(client, type="vigie_alarm/config"))["result"]
    assert res["status"]["pending"] == [] and res["values"]["messages"]["entry_warning"]["before"]
    # nothing else to change: a save writes the current shape all the same, once
    assert res["status"]["outdated"] and len(res["status"]["warnings"]) == 5
    r = await _ws(client, type="vigie_alarm/config_save", revision=1, changes={})
    assert r["success"] and r["result"]["changed"] == [] and store.revision == 2, r
    assert not r["result"]["status"]["outdated"] and r["result"]["status"]["warnings"] == []
    assert hass_storage["vigie_alarm.config"]["data"]["doc"] == document.load(CURRENT_YAML)
    assert "old forms replaced" in str(vigie.sessions.system_events)
    # an older export pasted in the YAML tab: the same configuration, nothing to save
    r = await _ws(client, type="vigie_alarm/config_save", revision=2, yaml=OLD_YAML)
    assert r["success"] and r["result"]["changed"] == [] and store.revision == 2, r
    # with a change: checked and saved in the current shape
    text = OLD_YAML.replace("every: 120", "every: 90")
    r = await _ws(client, type="vigie_alarm/config_check", yaml=text)
    assert r["success"] and r["result"]["changed"] == ["summary.every"], r
    r = await _ws(client, type="vigie_alarm/config_save", revision=2, yaml=text)
    assert r["success"] and r["result"]["changed"] == ["summary.every"], r
    saved = hass_storage["vigie_alarm.config"]["data"]
    assert saved["doc"] == document.load(CURRENT_YAML.replace("every: 120", "every: 90"))
    assert saved["history"][0]["doc"] == document.load(CURRENT_YAML)


async def test_an_old_key_a_new_one_replaces_is_logged_without_its_value(hass: HomeAssistant, hass_storage, caplog):
    await _start(hass, hass_storage, OLD_YAML + "messages: {entry_warning: New words.}\n")
    assert hass.data["vigie_alarm"].cfg.messages["entry_warning"].text == "New words."
    log = _logged(caplog)
    assert "configuration: entry.warnings: an old setting, not used, as messages.entry_warning beside it says otherwise" in log
    assert "configuration: zones.yard.camera.privacy: an old form" in log and "Old words" not in log


async def test_a_failure_to_list_the_old_forms_never_stops_the_start(hass: HomeAssistant, hass_storage, monkeypatch, caplog):
    from custom_components.vigie_alarm import config_store

    monkeypatch.setattr(config_store, "deprecated", lambda doc: 1 / 0)
    await _start(hass, hass_storage, OLD_YAML)
    assert await _disarms_with(hass, "4321") and "couldn't be listed" in _logged(caplog)


async def test_going_back_to_a_version_in_an_older_shape(hass: HomeAssistant, hass_storage, hass_ws_client):
    bad = document.load(VIGIE_YAML.replace("entry: {zone: living}", "entry: {zone: living, warnings: 3}"))
    hass_storage["vigie_alarm.config"] = {"version": 1, "minor_version": 1, "key": "vigie_alarm.config", "data": {
        "doc": document.load(VIGIE_YAML), "revision": 3, "saved_at": 3.0, "source": "panel", "defaults": 2, "history": [
            {"revision": 2, "saved_at": 2.0, "source": "panel", "doc": document.load(OLD_YAML)},
            {"revision": 1, "saved_at": 1.0, "source": "panel", "doc": bad}]}}
    await _start(hass, hass_storage, None)
    assert "vigie_alarm" in hass.data  # whatever an old version holds
    store = hass.data["vigie_alarm_config"]
    assert store.version(2) == document.load(CURRENT_YAML) and store.version(1) == bad
    client = await hass_ws_client(hass)
    r = await _ws(client, type="vigie_alarm/config_save", revision=3, restore=1)
    assert not r["success"] and r["error"]["code"] == "invalid" and "entry.warnings: a list" in r["error"]["message"]
    r = await _ws(client, type="vigie_alarm/config_save", revision=3, restore=2)
    assert r["success"] and store.revision == 4, r
    assert hass_storage["vigie_alarm.config"]["data"]["doc"] == document.load(CURRENT_YAML)


async def test_an_older_shape_that_cant_be_converted_is_refused_and_editable(hass: HomeAssistant, hass_storage, hass_ws_client):
    for key, extra, why in (("warnings: [{before: 30}]", "", "entry.warnings[0].message: the text to say"),
                            ("warnings: [{before: 30, message: a}]", "messages: {entry_warning: 3}\n",
                             "messages.entry_warning: a text")):
        text = VIGIE_YAML.replace("entry: {zone: living}", f"entry: {{zone: living, {key}}}") + extra
        hass_storage["vigie_alarm.config"] = {"version": 1, "minor_version": 1, "key": "vigie_alarm.config", "data": {
            "doc": document.load(text), "revision": 7, "saved_at": 1.0, "source": "panel",
            "history": [{"revision": 6, "saved_at": 0.5, "source": "panel", "doc": document.load(VIGIE_YAML)}]}}
        entry = await _start(hass, hass_storage, None)
        assert "vigie_alarm" not in hass.data
        store = hass.data["vigie_alarm_config"]
        assert why in store.startup_error
        client = await hass_ws_client(hass)
        r = await _ws(client, type="vigie_alarm/config")
        assert r["success"] and why in r["result"]["status"]["startup_error"]
        assert document.load(r["result"]["yaml"]) == {**document.load(text), "storage": {"root": "/media/cameras"}}  # as saved (2.5.0), to fix
        assert r["result"]["status"]["revision"] == 7 and len(r["result"]["status"]["history"]) == 1
        r = await _ws(client, type="vigie_alarm/config_save", revision=7, changes={"summary.every": 90})
        assert not r["success"] and why in r["error"]["message"]
        r = await _ws(client, type="vigie_alarm/config_save", revision=7, yaml=VIGIE_YAML)
        assert r["success"] and [h["revision"] for h in r["result"]["status"]["history"]] == [7, 6], r
        await hass.config_entries.async_remove(entry.entry_id)


def _logged(caplog) -> str:
    """The log, without Home Assistant's own debug lines (they hold every websocket message received)."""
    return "\n".join(r.getMessage() for r in caplog.records if r.levelno > 10 or "vigie" in r.name)


async def test_a_secret_typed_as_a_value_is_neither_saved_nor_said(hass: HomeAssistant, hass_storage, hass_ws_client,
                                                                   caplog):
    await _start(hass, hass_storage)
    client = await hass_ws_client(hass)
    store = hass.data["vigie_alarm_config"]
    openai = "openai: {strong: [m], api_key: sk-typed-1}\n"
    for edit, where in (
            ({"changes": {"openai": {}, "openai.strong": ["m"], "openai.api_key": "sk-typed-1"}}, "openai.api_key"),
            ({"yaml": VIGIE_YAML + openai}, "openai.api_key"),
            ({"yaml": VIGIE_YAML + openai.replace(": sk", ":sk")}, "openai: unknown key(s) api_key:…"),  # one long key
            ({"yaml": VIGIE_YAML.replace(": !secret alarm_code", ':"864209"')}, "access[0]: unknown key(s) code:…"),
            ({"yaml": VIGIE_YAML + openai.replace("1}", "1")}, ""),  # bad YAML: the line isn't quoted
            ({"yaml": VIGIE_YAML + openai.replace("sk", "!secret sk")}, "")):
        check = await _ws(client, type="vigie_alarm/config_check", **edit)
        save = await _ws(client, type="vigie_alarm/config_save", revision=1, **edit)
        assert not check["success"] and not save["success"] and check["error"] == save["error"], edit
        msg = save["error"]["message"]
        assert msg.startswith(where if " " in where else f"{where}: a secret" if where else "the YAML: not valid YAML"), msg
        assert "sk-typed-1" not in msg and "864209" not in msg
    log = _logged(caplog)
    assert store.revision == 1 and "sk-typed-1" not in log and "864209" not in log


async def test_a_code_typed_as_it_is_is_saved_and_never_said(hass: HomeAssistant, hass_storage, hass_ws_client, caplog):
    messages = []
    hass.services.async_register("shell_command", "snapshot", callback(lambda call: messages.append(call.data["message"])))
    entry = await _start(hass, hass_storage, VIGIE_YAML + "panel: {on_save: shell_command.snapshot}\n")
    client, store = await hass_ws_client(hass), hass.data["vigie_alarm_config"]
    alice = {"name": "Alice", "type": "resident", "code": "086420"}
    r = await _ws(client, type="vigie_alarm/config_save", revision=1, changes={"access": [alice]})
    await hass.async_block_till_done()
    assert r["success"] and store.doc["access"] == [alice] and "086420" not in str(messages) + _logged(caplog), r
    text = (await _ws(client, type="vigie_alarm/config"))["result"]["yaml"]
    assert document.load(text)["access"] == [alice]  # in quotes: still the same code
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert await _disarms_with(hass, "086420")


async def test_a_secret_already_saved_as_a_value_starts_and_never_leaves_the_store(
        hass: HomeAssistant, hass_storage, hass_ws_client, caplog, tmp_path):
    messages = []
    hass.services.async_register("shell_command", "snapshot", callback(lambda call: messages.append(call.data["message"])))
    await _start(hass, hass_storage, VIGIE_YAML.replace("!secret alarm_code", '"864209"')
                 + "openai: {strong: [m], api_key: sk-old-1}\npanel: {on_save: shell_command.snapshot}\n")
    vigie, store = hass.data["vigie_alarm"], hass.data["vigie_alarm_config"]  # started: the alarm runs
    assert vigie.cfg.access[0].code == "864209"
    client = await hass_ws_client(hass)

    async def save(**edit):
        r = await _ws(client, type="vigie_alarm/config_save", revision=store.revision, **edit)
        await hass.async_block_till_done()
        return r

    # another setting, from the form or the YAML; the codes in another order
    assert (await save(changes={"summary.every": 90}))["success"]
    text = (await _ws(client, type="vigie_alarm/config"))["result"]["yaml"]
    assert (await save(yaml=text.replace("every: 90", "every: 60")))["success"]
    bob = {"name": "Bob", "type": "resident", "code": "!secret guest_code"}
    assert (await save(changes={"access": [bob, {"name": "Alice", "type": "resident", "code": "864209"}]}))["success"]
    assert (await _ws(client, type="vigie_alarm/config_check", changes={"openai.api_key": "sk-new-1"}))["success"] is False

    # removed with its section, back, then replaced by a reference
    assert (await save(changes={"openai": None}))["success"]
    r = await save(restore=store.revision - 1)  # it would be written again
    assert not r["success"] and r["error"]["message"].startswith("openai.api_key: a secret")
    with (tmp_path / "secrets.yaml").open("a") as f:
        f.write("openai_key: sk-old-1\n")  # read at the save, without a restart
    assert (await save(changes={"openai": {}, "openai.strong": ["m"], "openai.api_key": "!secret openai_key"}))["success"]
    assert (await save(changes={"access": [bob, {"name": "Alice", "type": "resident", "code": "!secret alarm_code"}]}))["success"]
    assert not document.new_literal({}, store.doc)

    assert len(messages) == 6 and "summary.every 120 → 90" in messages[0] and "openai.api_key" in messages[3]
    said = str(messages) + str(vigie.sessions.system_events) + _logged(caplog)
    assert "summary.every 120 → 90" in str(vigie.sessions.system_events)
    assert "sk-old-1" not in said and "864209" not in said


# --------------------------------------------------------------------------- a configuration of an older release

# As 2.0.0 took it: a code without quotes in secrets.yaml (4321 typed, 4321 read), a garden turned on without its zone.
LAX_YAML = VIGIE_YAML + "garden: {}\n"


async def _disarms_with(hass, code) -> bool:
    from homeassistant.exceptions import HomeAssistantError
    await hass.services.async_call("alarm_control_panel", "alarm_arm_away", {"entity_id": "alarm_control_panel.vigie"}, blocking=True)
    assert hass.states.get("alarm_control_panel.vigie").state in ("arming", "armed_away")
    try:
        await hass.services.async_call("alarm_control_panel", "alarm_disarm", {"entity_id": "alarm_control_panel.vigie", "code": code}, blocking=True)
    except HomeAssistantError:
        return False
    return hass.states.get("alarm_control_panel.vigie").state == "disarmed"


def _note(hass) -> str:
    """The notification that lists the warnings ("": none)."""
    from homeassistant.components import persistent_notification
    note = hass.data.get(persistent_notification.DOMAIN, {}).get("vigie_alarm_config_warnings")
    return note["message"] if note else ""


async def test_the_warnings_notification_shows_then_goes_once_fixed(hass: HomeAssistant, hass_storage, hass_ws_client, tmp_path):
    (tmp_path / "secrets.yaml").write_text('alarm_code: "4321"\ngoogle_alarm_pin: 8642\n')
    await _start(hass, hass_storage, LAX_YAML.replace("access: [", GOOGLE) + "person_check: {stuck_reset_after: 60}\n")
    lines = [ln[2:].split(":")[0].split(" ")[0] for ln in _note(hass).splitlines() if ln.startswith("- ")]
    assert lines == ["person_check.stuck_reset_after", "access[0].code", "garden"] and "8642" not in _note(hass)
    client = await hass_ws_client(hass)
    r = await _ws(client, type="vigie_alarm/config_save", revision=1, changes={})  # the old forms alone: garden stays wrong
    assert not r["success"] and r["error"]["message"].startswith("access[0].code: put the code in quotes") and "garden" in _note(hass)
    (tmp_path / "secrets.yaml").write_text('alarm_code: "4321"\ngoogle_alarm_pin: "8642"\n')
    r = await _ws(client, type="vigie_alarm/config_save", revision=1, changes={"garden": None})
    assert r["success"] and _note(hass) == ""


async def test_a_start_without_warnings_removes_the_notification(hass: HomeAssistant, hass_storage, tmp_path):
    (tmp_path / "secrets.yaml").write_text('alarm_code: "4321"\ngoogle_alarm_pin: 8642\n')
    entry = await _start(hass, hass_storage, VIGIE_YAML.replace("access: [", GOOGLE))
    assert "access[0].code" in _note(hass)
    (tmp_path / "secrets.yaml").write_text('alarm_code: "4321"\ngoogle_alarm_pin: "8642"\n')
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert "vigie_alarm" in hass.data and _note(hass) == "" and hass.data["vigie_alarm_config"].status()["warnings"] == []


async def test_a_notification_that_fails_never_stops_the_start(hass: HomeAssistant, hass_storage, monkeypatch, caplog):
    from custom_components.vigie_alarm import config_store

    monkeypatch.setattr(config_store.persistent_notification, "async_create", lambda *a, **k: 1 / 0)
    await _start(hass, hass_storage, LAX_YAML)
    assert await _disarms_with(hass, "4321") and "couldn't be shown" in _logged(caplog)


async def test_what_2_0_0_accepted_starts_and_only_a_save_refuses_it(hass: HomeAssistant, hass_storage, hass_ws_client, tmp_path, caplog):
    (tmp_path / "secrets.yaml").write_text("alarm_code: 4321\n")
    await _start(hass, hass_storage, LAX_YAML)
    assert await _disarms_with(hass, "4321")
    log = _logged(caplog)
    assert log.count("vigie_alarm: configuration: access[0].code: the code is not in quotes") == 1 and "4321" not in log
    assert "vigie_alarm: configuration: garden: there but empty" in log
    client = await hass_ws_client(hass)
    res = (await _ws(client, type="vigie_alarm/config"))["result"]
    assert [w.split(":")[0] for w in res["status"]["warnings"]] == ["access[0].code", "garden"] and "4321" not in str(res)
    assert await hass.data["vigie_alarm_config"].async_saved_config()  # the Overview tab shows it too

    async def save(**edit):
        return await _ws(client, type="vigie_alarm/config_save", revision=1, **edit)

    # an unrelated change: refused, with the setting and what to do, each in turn
    r = await save(changes={"summary.every": 90})
    assert not r["success"] and r["error"]["message"].startswith("access[0].code: put the code in quotes")
    (tmp_path / "secrets.yaml").write_text('alarm_code: "8642"\n')
    r = await save(changes={"summary.every": 90})
    assert not r["success"] and r["error"]["message"] == "garden.zone: missing"
    (tmp_path / "secrets.yaml").write_text("alarm_code: 8642\n")
    r = await save(changes={"garden": None})  # one problem at a time isn't enough
    assert not r["success"] and "quotes" in r["error"]["message"]
    (tmp_path / "secrets.yaml").write_text('alarm_code: "8642"\n')
    r = await save(changes={"summary.every": 90, "garden": None})
    assert r["success"] and r["result"]["status"]["warnings"] == [], r
    assert r["result"]["status"]["pending"] == ["access", "garden", "summary.every"]  # it still runs with the code it read


@pytest.mark.parametrize("pin, code", [("google_alarm_pin: 8642\n", "8642"), ("", ""), ("google_alarm_pin:\n", ""), ('google_alarm_pin: "4321"\n', "")],
                         ids=["no quotes", "not in secrets.yaml", "empty", "the keypad's"])
async def test_a_wrong_google_pin_keeps_the_alarm(hass: HomeAssistant, hass_storage, hass_ws_client, tmp_path, caplog, pin, code):
    (tmp_path / "secrets.yaml").write_text('alarm_code: "4321"\n' + pin)
    await _start(hass, hass_storage, VIGIE_YAML.replace("access: [", GOOGLE))
    vigie = hass.data["vigie_alarm"]
    assert vigie.cfg.google.code == code and hass.states.get("alarm_control_panel.vigie_google")
    [warning] = hass.data["vigie_alarm_config"].warnings
    assert warning.startswith("access[0].code") and warning in _logged(caplog) and "8642" not in _logged(caplog)
    if not code:  # refused, and never counted as a wrong code: the keypad isn't locked
        for _ in range(6):
            with pytest.raises(Exception, match="Wrong code"):
                await hass.services.async_call("alarm_control_panel", "alarm_disarm", {"entity_id": "alarm_control_panel.vigie_google", "code": "4321"}, blocking=True)
    assert await _disarms_with(hass, "4321")
    r = await _ws(await hass_ws_client(hass), type="vigie_alarm/config_save", revision=1, changes={"summary.every": 90})
    assert not r["success"] and r["error"]["message"].startswith("access[0].code")


@pytest.mark.parametrize("key", ["entrée", "2"])
async def test_a_zone_key_2_0_0_accepted_keeps_the_alarm_and_its_camera(hass: HomeAssistant, hass_storage, hass_ws_client, key):
    text = VIGIE_YAML.replace("summary:", f"  {key}:\n    camera: {{image: camera.a, capture: false}}\n"
                              "    contacts: [{entity: binary_sensor.window, name: Window}]\nsummary:")
    await _start(hass, hass_storage, text)
    vigie = hass.data["vigie_alarm"]
    assert await _disarms_with(hass, "4321")
    assert (await _ws(await hass_ws_client(hass), type="vigie_alarm/state"))["success"]
    # its privacy is Vigie's own state, whatever Home Assistant makes of the switch's id
    assert vigie.private_rooms == {key} and vigie.cfg.privacy[0].logical


@pytest.mark.parametrize("release, store", [("1.0.0", "vigie"), ("2.0.0", "vigie"), ("2.0.0", "vigie_alarm"), ("2.0.0-cameras", "vigie_alarm")])  # 1.1.1's settings: 2.0.0's
async def test_the_store_of_each_release_starts_with_a_working_alarm(hass: HomeAssistant, hass_storage, tmp_path, release, store):
    """tests/vigie/releases: every form a release accepted, all at once, as its own Store under the domain it had."""
    (tmp_path / "secrets.yaml").write_text('unquoted_code: 012345\ngoogle_alarm_pin: "8642"\n')  # YAML reads 5349
    doc = document.load((Path(__file__).parent / "releases" / f"{release}.yaml").read_text())
    for zone in doc["zones"].values():
        if "camera" in zone:
            zone["camera"]["capture"] = False  # it never ends: the test would wait for it
    hass_storage[f"{store}.config"] = {"version": 1, "minor_version": 1, "key": f"{store}.config", "data": {
        "doc": doc, "revision": 4, "saved_at": 1.0, "source": "panel",
        "history": [{"revision": 3, "saved_at": 0.5, "source": "panel", "doc": doc}]}}
    hass_storage[f"{store}.journal"] = {"version": 1, "minor_version": 1, "key": f"{store}.journal", "data": {
        "sessions": [], "system_events": [{"kind": "action", "msg": "kept"}]}}
    await _start(hass, hass_storage, None)
    assert "vigie_alarm" in hass.data and "vigie.config" not in hass_storage
    assert not await _disarms_with(hass, "012345") and await _disarms_with(hass, "5349")  # the warning says so
    assert "access[0].code: the code is not in quotes" in _note(hass)
    assert "kept" in str(hass.data["vigie_alarm"].sessions.system_events)


async def test_a_store_from_before_keeps_its_picture_folder(hass: HomeAssistant, hass_storage, hass_ws_client):
    """Up to 2.5.0, the default folder was /media/cameras."""
    hass_storage["vigie_alarm.config"] = {"version": 1, "minor_version": 1, "key": "vigie_alarm.config", "data": {
        "doc": document.load(VIGIE_YAML), "revision": 2, "saved_at": 2.0, "source": "panel",
        "history": [{"revision": 1, "saved_at": 1.0, "source": "panel", "doc": document.load(VIGIE_YAML)}]}}
    await _start(hass, hass_storage, None)
    vigie, store = hass.data["vigie_alarm"], hass.data["vigie_alarm_config"]
    assert vigie.cfg.storage.root == "/media/cameras" == store.version(1)["storage"]["root"] and not store.warnings
    r = await _ws(await hass_ws_client(hass), type="vigie_alarm/config_save", revision=2, changes={"summary.every": 90})
    assert r["success"] and r["result"]["changed"] == ["summary.every"], r
    saved = hass_storage["vigie_alarm.config"]["data"]
    assert saved["defaults"] == 2 and saved["doc"]["storage"] == {"root": "/media/cameras"}
    # taken out by hand later: the new default, for good
    del saved["doc"]["storage"]
    saved["history"][0]["doc"].pop("storage")
    assert await store.async_load() and "storage" not in store.doc and "storage" not in store.version(2)


async def test_a_picture_folder_that_holds_other_files_is_not_saved(hass: HomeAssistant, hass_storage, hass_ws_client, monkeypatch):
    from custom_components.vigie_alarm import config_store

    asked, found = [], ["/media/family/2019/a.jpg"]
    monkeypatch.setattr(config_store, "foreign_file", lambda root, uploads: asked.append(root) or (found[0] if found else None))
    await _start(hass, hass_storage)
    client = await hass_ws_client(hass)
    r = await _ws(client, type="vigie_alarm/config_save", revision=1, changes={"summary.every": 90})
    assert r["success"] and not asked  # its folder isn't changed: not looked at
    r = await _ws(client, type="vigie_alarm/config_save", revision=2, changes={"storage.root": "/media/family"})
    assert not r["success"] and "storage.root: /media/family already holds files that aren't Vigie's (like 2019/a.jpg)" in r["error"]["message"]
    found.clear()
    r = await _ws(client, type="vigie_alarm/config_save", revision=2, changes={"storage.root": "/media/family"})
    assert r["success"] and asked == ["/media/family"] * 2, r


async def test_a_changed_picture_folder_takes_the_pictures_along(hass: HomeAssistant, hass_storage, hass_ws_client, monkeypatch, tmp_path):
    """Applied: Vigie's files and its journal's paths are in the new folder; a failure never keeps the alarm from starting."""
    from custom_components.vigie_alarm import config_store, journal

    old, new = tmp_path / "old", tmp_path / "new"
    monkeypatch.setattr(config_store, "foreign_file", lambda *_a: None)
    pic, mine = old / "living_20261210_120000_door_1.jpg", old / "door" / "a.mp4"
    for p in (pic, mine):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    await _start(hass, hass_storage, VIGIE_YAML)
    vigie = hass.data["vigie_alarm"]
    vigie.sessions.system_events.append({"kind": "action", "msg": "x", "t": 1.0, "images": [str(pic), str(mine)]})
    vigie._journal_root = str(old)  # /media can't be written here: as if it had been the folder

    def follow(data, was, _now):
        return follow_real(data, was, str(new))

    follow_real = journal.follow_root
    monkeypatch.setattr(journal, "follow_root", follow)
    entry = hass.config_entries.async_entries("vigie_alarm")[0]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    vigie = hass.data["vigie_alarm"]
    images = next(e["images"] for e in vigie.sessions.system_events if e.get("images"))
    kept = new / "events" / "2026-12-10" / pic.name
    assert images == [str(kept), str(mine)] and kept.exists() and mine.exists()
    assert f"pictures moved from {old} to" in str(vigie.sessions.system_events)
    await vigie.async_flush()
    saved = hass_storage["vigie_alarm.journal"]["data"]
    assert saved["root"] == vigie.cfg.storage.root and saved["layout"] == 2

    vigie._journal_root = str(old)
    monkeypatch.setattr(journal, "follow_root", lambda *_a: 1 / 0)
    vigie._saves_stopped = False
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    vigie = hass.data["vigie_alarm"]
    assert vigie._journal_root == str(old) and "tried again at the next start" in str(vigie.sessions.system_events)
