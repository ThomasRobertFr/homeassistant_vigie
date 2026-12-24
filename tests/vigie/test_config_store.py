"""The configuration editor inside a real Home Assistant: the Store, the panel's
commands (config_store.py, config_panel.py) and a refused configuration.

They need pytest-homeassistant-custom-component, and are skipped without it:
    (see docs/development.md, "Tests" for the command)
"""

from __future__ import annotations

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

from homeassistant.core import HomeAssistant  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402
from vigie_core import document  # noqa: E402 - loaded by conftest.py

VIGIE_YAML = """\
alarm: {codes: [{name: Alice, code: !secret alarm_code}]}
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
    (tmp_path / "secrets.yaml").write_text('alarm_code: "4321"\n')
    yield


async def _start(hass: HomeAssistant, hass_storage, text=VIGIE_YAML):
    """Start Vigie on a Store holding `text` (None: no Store, a first start)."""
    if text is not None:
        hass_storage["vigie_alarm.config"] = {"version": 1, "minor_version": 1, "key": "vigie_alarm.config", "data": {
            "doc": document.load(text), "revision": 1, "saved_at": 1.0, "source": "panel", "history": []}}
    hass.services.async_register("logbook", "log", lambda call: None)  # the journal's entries
    entry = MockConfigEntry(domain="vigie_alarm", title="Vigie", data={})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _ws(client, **msg):
    await client.send_json_auto_id(msg)
    return await client.receive_json()


async def test_edit_live_and_restart(hass: HomeAssistant, hass_storage, hass_ws_client):
    await _start(hass, hass_storage)
    vigie, store = hass.data["vigie_alarm"], hass.data["vigie_alarm_config"]
    assert store.revision == 1
    assert store.doc["alarm"]["codes"][0]["code"] == {"!secret": "alarm_code"}  # a reference, never the value
    assert vigie.cfg.alarm.codes[0].code == "4321"
    client = await hass_ws_client(hass)

    r = await _ws(client, type="vigie_alarm/setup")
    assert r["success"] and r["result"]["saved"] is None  # nothing waits for a restart: the running configuration
    r = await _ws(client, type="vigie_alarm/config")
    assert r["success"], r
    res = r["result"]
    assert res["running"] and res["values"]["summary.every"] == 120
    assert "code: !secret alarm_code" in res["yaml"] and "4321" not in str(res)

    # a live setting: applied at once
    r = await _ws(client, type="vigie_alarm/config_save", revision=1, changes={"summary.every": 90})
    assert r["success"], r
    assert r["result"]["applied"] == ["summary.every"] and r["result"]["restart"] == []
    assert vigie.cfg.summary.every == 90 and vigie.engine.cfg.summary.every == 90
    assert store.revision == 2 and store.status()["pending_restart"] == []

    # an editor still on revision 1: refused
    r = await _ws(client, type="vigie_alarm/config_save", revision=1, changes={"summary.every": 60})
    assert not r["success"] and r["error"]["code"] == "stale"

    # a value Vigie refuses: nothing saved
    r = await _ws(client, type="vigie_alarm/config_save", revision=2, changes={"alarm.entry": 9999})
    assert not r["success"] and r["error"]["code"] == "invalid" and "alarm.entry" in r["error"]["message"]
    assert store.revision == 2

    # the whole YAML, with a change that waits for a restart
    text = r2 = (await _ws(client, type="vigie_alarm/config"))["result"]["yaml"]
    assert "\n# triggered:\n" in text  # absent: commented out, with its defaults
    text += "triggered:\n  strong_sustain: 900\n"
    r = await _ws(client, type="vigie_alarm/config_check", yaml=text)
    assert r["success"] and r["result"]["restart"] == ["triggered.strong_sustain"], r
    r = await _ws(client, type="vigie_alarm/config_save", revision=2, yaml=text)
    assert r["success"], r
    assert r["result"]["restart"] == ["triggered.strong_sustain"]
    assert vigie.cfg.triggered.strong_sustain == 600  # at the next restart
    assert r["result"]["status"]["pending_restart"] == ["triggered.strong_sustain"]
    assert store.doc["triggered"] == {"strong_sustain": 900} and r2

    # back to an older version
    r = await _ws(client, type="vigie_alarm/config_save", revision=3, restore=1)
    assert r["success"], r
    assert store.revision == 4 and store.doc["summary"]["every"] == 120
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
    r = await _ws(client, type="vigie_alarm/config_save", revision=6, changes={"google_assistant": {}})
    assert r["success"], r
    assert store.doc["google_assistant"] == {} and "google_assistant" in r["result"]["present"]
    r = await _ws(client, type="vigie_alarm/config_save", revision=7, changes={"google_assistant": None})
    assert r["success"] and "google_assistant" not in store.doc

    # a list of records, as the form sends it: the secret stays a reference, empty keys are left out
    assert r["result"]["values"]["alarm.codes"] == [{"name": "Alice", "code": "!secret alarm_code"}]
    codes = [{"name": "Alice", "code": "!secret alarm_code", "google": None, "visitor": None},
             {"name": "Guest", "code": "5678", "google": None, "visitor": "true"}]
    r = await _ws(client, type="vigie_alarm/config_save", revision=8, changes={"alarm.codes": codes})
    assert r["success"], r
    assert store.doc["alarm"]["codes"] == [{"name": "Alice", "code": {"!secret": "alarm_code"}},
                                           {"name": "Guest", "code": "5678", "visitor": True}]
    r = await _ws(client, type="vigie_alarm/config_save", revision=9, changes={"alarm.codes": codes[1:]})
    assert not r["success"] and "resident" in r["error"]["message"]  # no resident's code left: refused

    # the zones, as the Setup tab's editor sends them: unchanged, then a zone added
    r = await _ws(client, type="vigie_alarm/config")
    zones = r["result"]["values"]["zones"]
    assert zones["living"]["contacts"] == [{"entity": "binary_sensor.front_door", "name": "Front door", "main": True}]
    assert zones["living"]["sirens"] == [{"entity": "switch.siren_1_alarm", "~short": True}]
    r = await _ws(client, type="vigie_alarm/config_save", revision=9, changes={"zones": zones})
    assert r["success"] and r["result"]["status"]["revision"] == 9  # nothing changed: nothing saved
    setup = await _ws(client, type="vigie_alarm/setup")
    assert setup["success"] and setup["result"]["saved"] == 9  # the codes wait for a restart: the saved one
    kitchen = {"name": "Kitchen", "area": None, "contacts": [{"entity": "binary_sensor.kitchen_window",
                                                              "name": "Kitchen window", "main": None}],
               "sirens": [], "camera": None}
    r = await _ws(client, type="vigie_alarm/config_save", revision=9, changes={"zones": {**zones, "kitchen": kitchen}})
    assert r["success"], r
    assert store.doc["zones"]["kitchen"] == {"name": "Kitchen", "contacts": [{"entity": "binary_sensor.kitchen_window",
                                                                              "name": "Kitchen window"}]}
    assert store.doc["zones"]["living"]["sirens"] == ["switch.siren_1_alarm"]  # kept as written
    assert store.doc["zones"]["living"]["night"] is False  # shown as "off", given back unchanged: kept as written
    assert "zones" in r["result"]["status"]["pending_restart"]
    r = await _ws(client, type="vigie_alarm/config_save", revision=10, changes={"messages": {"intrusion": "Out!", "welcome": None}})
    assert r["success"] and store.doc["messages"] == {"intrusion": "Out!"}, r
    setup = await _ws(client, type="vigie_alarm/setup")  # the saved configuration's, until the restart
    assert setup["result"]["saved"] == 11 and [z["key"] for z in setup["result"]["zones"]] == ["living", "kitchen"]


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
    assert r["success"], r  # saved; Vigie starts with it at the next restart
    assert store.doc["entry"]["zone"] == "living"
    r = await _ws(client, type="vigie_alarm/setup")  # the Setup tab shows what it will start with
    assert r["success"] and r["result"]["saved"] == 2 and r["result"]["zones"][0]["key"] == "living"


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
    """ping.py: the address from the camera's integration, the signal, a camera lost, pings that can't be sent."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    from custom_components.vigie_alarm import ping as P

    def camera(domain: str, data: dict, cams: int) -> list[str]:
        conf = MockConfigEntry(domain=domain, data=data)
        conf.add_to_hass(hass)
        return [er.async_get(hass).async_get_or_create(
            "camera", domain, f"{domain}{i}", config_entry=conf, device_id=dr.async_get(hass).async_get_or_create(
                config_entry_id=conf.entry_id, identifiers={(domain, str(i))}).id).entity_id for i in range(cams)]

    [own] = camera("tapo", {"ip_address": "10.0.0.4"}, 1)
    recorder = camera("nvr", {"host": "10.0.0.9"}, 2)
    answers: dict = {"10.0.0.4": 12.0}
    asked = []

    def ping_all(hosts):
        asked.append(hosts)
        if answers.get("error"):
            raise OSError("Operation not permitted")
        return {h: answers.get(h) for h in hosts}

    monkeypatch.setattr(P, "ping_all", ping_all)
    hass.states.async_set("sensor.rssi", "-61")
    text = VIGIE_YAML.replace("    night: false\n", f"    night: false\n    camera: {{image: {recorder[0]}, hd: {own}, "
                              "signal: sensor.rssi, capture: false}\n")
    text = text.replace("summary:", f"  yard:\n    camera: {{image: {recorder[1]}, capture: false}}\nsummary:")
    entry = await _start(hass, hass_storage, text)
    await hass.async_block_till_done(wait_background_tasks=True)
    vigie = hass.data["vigie_alarm"]
    assert vigie.ping_hosts == {"living": "10.0.0.4"} and asked[0] == ["10.0.0.4"]  # not the recorder's address
    assert vigie.engine.watched == {"living"} and vigie.engine.cam_up == {"living": True}
    assert hass.states.get("binary_sensor.vigie_camera_living_unreachable").state == "off"
    assert hass.states.get("binary_sensor.vigie_camera_yard_unreachable") is None
    client = await hass_ws_client(hass)
    setup = (await _ws(client, type="vigie_alarm/setup"))["result"]
    notes = {(i["code"], i.get("zone")) for i in setup["issues"]}
    assert ("no_ping", "yard") in notes and ("no_ping", "living") not in notes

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


async def test_a_save_never_reports_what_it_did_not_write(hass: HomeAssistant, hass_storage, hass_ws_client):
    await _start(hass, hass_storage)
    client = await hass_ws_client(hass)
    store = hass.data["vigie_alarm_config"]

    async def save(text):
        return await _ws(client, type="vigie_alarm/config_save", revision=store.revision, yaml=text)

    res = await save(VIGIE_YAML.replace("every: 120", "every: 120, evry: 90"))
    assert not res["success"] and "evry" in res["error"]["message"] and store.revision == 1
    res = await save(VIGIE_YAML.replace("{targets: [notify.mobile_app_phone]}", "[notify.other]"))
    assert res["success"] and store.revision == 2 and store.doc["notify"] == ["notify.other"]
    res = await save(VIGIE_YAML.replace("{targets: [notify.mobile_app_phone]}", "[notify.other]"))
    assert res["success"] and res["result"]["changed"] == [] and store.revision == 2  # really nothing to save
