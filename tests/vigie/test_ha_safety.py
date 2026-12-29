"""What must hold when something around Vigie fails, inside a real Home Assistant (skipped without
pytest-homeassistant-custom-component, see docs/development.md): the sirens, the notifications, the arming, a visit over a restart."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import io
import json
import os
import tarfile
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import callback  # noqa: E402
from homeassistant.exceptions import HomeAssistantError  # noqa: E402
from homeassistant.helpers.dispatcher import async_dispatcher_connect  # noqa: E402
from homeassistant.util import dt as dt_util  # noqa: E402
from pytest_homeassistant_custom_component.common import async_fire_time_changed  # noqa: E402
from test_config_store import VIGIE_YAML, _custom, _start  # noqa: E402,F401

from custom_components.vigie_alarm.const import SIGNAL_UPDATE  # noqa: E402
from custom_components.vigie_alarm.core import Chime, GardenSiren, SirensOff, TestMode  # noqa: E402
from custom_components.vigie_alarm.core.clients import ApiError  # noqa: E402

HOUSE = VIGIE_YAML.replace("type: resident", "type: resident, presence: person.a").replace("[notify.mobile_app_phone]", "[notify.gone, notify.mobile_app_phone]").replace(
    "summary:", """  yard:
    night: false
    sirens: [media_player.yard]
    camera: {image: camera.yard, capture: false}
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
    v.use_test_mode(TestMode(False))
    yield v, calls, fail, hang
    if "vigie_alarm" in hass.data:
        hass.data["vigie_alarm"].stop()


async def _go_off(v):
    await v.alarm_request("arm", "armed_away", by="Alice")
    await v.handle(v.engine.timer_fired("alarm_exit"))
    await v.alarm_request("trigger", reason="test")
    assert v.engine.state == "triggered"


async def test_the_panel_follows_the_uploads(hass, house, caplog):
    """The panel's counters after an upload: refreshed once per 2 s, in the event loop (a refresh from a thread raises)."""
    v, *_ = house
    seen = []
    async_dispatcher_connect(hass, SIGNAL_UPDATE, callback(lambda: seen.append(v.uploads["ok"])))
    v._upload_done("a.jpg", 10, None)
    v._upload_done("b.jpg", 10, None)
    assert not seen
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=3))
    await hass.async_block_till_done()
    assert seen == [2] and v._upload_refresh is None
    assert "from a thread" not in caplog.text


class FakeDrive:
    """Drive in memory: `files` {folder: {name: names in the archive, or None}}, `error` what every request gets."""

    folder = "root"

    def __init__(self):
        self.files, self.error, self.asked = {}, None, 0

    async def _request(self):
        await asyncio.sleep(0)
        if self.error:
            raise self.error

    async def ping(self):
        await self._request()

    async def subfolder(self, name):
        await self._request()
        return name

    async def list_names(self, parent):
        await self._request()
        return set(self.files.get(parent, ()))

    async def find(self, name, parent, folder=False):
        await self._request()

    async def update(self, file_id, content, mime):
        await self._request()

    async def upload(self, name, src, mime, parent):
        self.asked += 1
        await self._request()
        held = None
        if name.endswith(".gz"):
            with tarfile.open(fileobj=io.BytesIO(src) if isinstance(src, bytes) else None,
                              name=None if isinstance(src, bytes) else src) as tar:
                held = sorted(tar.getnames())
        assert name not in self.files.setdefault(parent, {}), "sent twice"
        self.files[parent][name] = held
        return name

    def forget(self, name):
        pass


CUT = ApiError(0, "network: no route", "network")
INCIDENT = "incident_20261224_200000"


@pytest.fixture
async def drive(house, monkeypatch, tmp_path):
    """The house with a Drive, no pause between its tries. `picture(n)`: a new file on disk."""
    from custom_components.vigie_alarm import cloud, resend

    v, *_ = house
    v.drive = FakeDrive()
    told = []

    async def notify(title, message, data=None, kind="", fields=None, targets=None):
        told.append((kind, message))

    monkeypatch.setattr(v, "_notify", notify)
    monkeypatch.setattr(cloud, "UPLOAD_PAUSES", (0, 0, 0, 0))
    monkeypatch.setattr(resend, "resend_pause", lambda *_: 0.02)
    monkeypatch.setattr(type(v.cfg.storage), "tmp", str(tmp_path / "tmp"), raising=False)

    def picture(n, ext="jpg"):
        p = tmp_path / f"living_{n:03}.{ext}"
        p.write_bytes(b"x")
        return str(p)

    yield v, v.drive, told, picture


async def _until(cond):
    async with asyncio.timeout(5):
        while not cond():
            await asyncio.sleep(0.01)


def _in_drive(files):
    """The names a downloaded folder holds once its archives are extracted, each once."""
    names = [n for name, held in files.items() for n in (held or [name])]
    assert len(names) == len(set(names)), names
    return set(names)


async def test_what_an_outage_holds_back_is_sent_once_drive_answers(hass, drive):
    v, d, told, picture = drive
    v._send_to_incident([picture(0)], INCIDENT)
    await _until(lambda: d.files.get(INCIDENT))
    d.error = CUT
    for n in range(1, 9):
        v._send_to_incident([picture(n)], INCIDENT, quiet=True)
    v._send_to_incident([picture(9, "mp4")], INCIDENT)
    await _until(lambda: len(v._held.get(INCIDENT, ())) == 9)
    asked = d.asked
    v._send_to_incident([picture(10)], INCIDENT)  # Drive is known to be out of reach: held without a try
    await _until(lambda: len(v._held[INCIDENT]) == 10)
    assert d.asked == asked and v._uplink.down
    assert [k for k, _ in told] == ["drive_failed"] and v.uploads["failed"] == 0  # told once; nothing is lost
    d.error = None
    await _until(lambda: not v._held and v._resending.done())
    assert _in_drive(d.files[INCIDENT]) == {f"living_{n:03}.jpg" for n in (*range(9), 10)} | {"living_009.mp4"}
    assert sum(n.startswith("late_") for n in d.files[INCIDENT]) <= 2  # one per 5 min of pictures
    assert told[1:] == [("drive_back", "10 waiting file(s) sent.")]
    v._send_to_incident([picture(11)], INCIDENT)  # live again, as it is
    await _until(lambda: "living_011.jpg" in d.files[INCIDENT])


async def test_an_outage_from_the_start_keeps_the_backfill_and_the_report(hass, drive, monkeypatch):
    v, d, _, picture = drive
    d.error = CUT
    now = time.time()
    past = [picture(n) for n in range(5)]
    monkeypatch.setattr(v, "_recent_items", lambda _since: [(now, p) for p in reversed(past)])
    await v.upload_recent(INCIDENT, 1800)
    assert not await v.incident_report(INCIDENT)
    v._hold_report(INCIDENT)
    assert set(v._held[INCIDENT]) == set(past)
    d.error = None
    await _until(lambda: v._resending.done())
    assert _in_drive(d.files[INCIDENT]) == {f"living_{n:03}.jpg" for n in range(5)} | {"incident.html"}


async def test_drive_lost_again_while_sending_what_was_held(hass, drive):
    v, d, _, picture = drive
    d.error = CUT
    v._send_to_incident([picture(n) for n in range(4)], INCIDENT)
    await _until(lambda: len(v._held.get(INCIDENT, ())) == 4)
    ping, answers = d.ping, []

    async def ping_only():  # it answers the small request, never the archive
        answers.append(1)

    d.ping = ping_only
    await _until(lambda: len(answers) > 2)
    assert len(v._held[INCIDENT]) == 4
    d.ping, d.error = ping, None
    await _until(lambda: not v._held and v._resending.done())
    assert _in_drive(d.files[INCIDENT]) == {f"living_{n:03}.jpg" for n in range(4)}


@pytest.fixture
def frigate(drive, tmp_path, monkeypatch):
    """The yard recorded by Frigate: `record(t)` a file of it started at `t`."""
    from custom_components.vigie_alarm import frigate as mod
    from custom_components.vigie_alarm.core.config import FrigateCam

    v, *_ = drive
    rec = tmp_path / "recordings"
    object.__setattr__(v.cfg.cameras["yard"], "frigate", FrigateCam(key="yard", camera="yard", files=str(rec)))
    object.__setattr__(v.cfg.storage, "root", str(tmp_path / "cameras"))
    monkeypatch.setattr(v, "frigate_ref", lambda _room: SimpleNamespace(camera="yard"))
    monkeypatch.setattr(mod, "SEGMENTS_LOOK", 0.02)
    monkeypatch.setattr(mod, "SEGMENTS_SETTLE", 0.1)

    def record(t):
        d = datetime.fromtimestamp(t, timezone.utc)
        p = rec / f"{d:%Y-%m-%d}" / f"{d:%H}" / "yard" / f"{d:%M.%S}.mp4"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"video")
        os.utime(p, (time.time() - 10,) * 2)

    return record


def _incident_at(t):
    return time.strftime("incident_%Y%m%d_%H%M%S", time.localtime(t))


async def test_frigates_files_go_to_drive_during_the_incident_and_before_it(hass, drive, frigate, monkeypatch):
    v, d, _, picture = drive
    now, record = time.time(), frigate
    for ago in (1700, 900, 40):  # filed before the alarm; the last one both ways would send twice (FakeDrive refuses)
        record(now - ago)
    incident = _incident_at(now)
    inc = {"folder": incident, "rooms": {"yard"}, "test": False, "started": now}
    running = [inc]
    monkeypatch.setattr(v, "incident_captures", lambda: [x for x in running if x])
    monkeypatch.setattr(v, "_recent_items", lambda _since: [(now - 5, picture(1))])
    monkeypatch.setattr(v, "frigate_get", None)  # its files are there: no clip is asked
    live = hass.async_create_task(v._footage_live(inc))
    await v.upload_recent(incident, 1800)
    folder = d.files[incident]
    assert len([n for n in _in_drive(folder) if n.endswith("_seg.mp4")]) == 3
    assert any(n.startswith("backfill_footage_") for n in folder)
    before = len(folder)
    record(now + 1)
    await _until(lambda: len(folder) == before + 1)  # as it is, playable in Drive
    running[0] = None
    record(now)  # filed after the end
    await live
    await _until(lambda: len(folder) == before + 2)
    assert len(_in_drive(folder)) == 6


async def test_no_empty_archive_when_the_live_uploads_take_its_files_first(hass, drive, frigate, monkeypatch):
    v, d, _, picture = drive
    now = time.time()
    frigate(now - 900)
    frigate(now - 40)
    segments = v.recent_segments

    send, taken = v._send_archive, []

    async def send_archive(name, paths, folder):  # the live look takes the last file while the pictures' archive goes
        if not taken:
            taken.append((await segments(folder, 1800))[-1][1])
            v._send_to_incident(taken, folder, quiet=True)
        return await send(name, paths, folder)

    monkeypatch.setattr(v, "_send_archive", send_archive)
    monkeypatch.setattr(v, "_recent_items", lambda _since: [(now - 5, picture(1)), (now - 40, picture(2))])
    await v.upload_recent(INCIDENT, 1800)
    folder = d.files[INCIDENT]
    await _until(lambda: os.path.basename(taken[0]) in folder)
    assert all(held != [] for held in folder.values()), folder
    assert len(_in_drive(folder)) == 4


async def test_frigates_files_of_an_outage_come_in_an_archive(hass, drive, frigate, monkeypatch):
    v, d, *_ = drive
    now = time.time()
    d.error = CUT
    incident = _incident_at(now)
    inc = {"folder": incident, "rooms": {"yard"}, "test": False, "started": now}
    monkeypatch.setattr(v, "incident_captures", lambda: [])
    for ago in range(6):
        frigate(now - 10 - ago)
    await v._footage_live(inc)
    await _until(lambda: len(v._held.get(incident, ())) == 6)
    d.error = None
    await _until(lambda: not v._held and v._resending.done())
    assert len(_in_drive(d.files[incident])) == 6 and all(n.startswith("late_") for n in d.files[incident])


@pytest.mark.parametrize("with_drive", [True, False])
async def test_frigates_files_of_a_restart_are_kept_with_or_without_drive(hass, drive, frigate, monkeypatch, with_drive):
    v, d, *_ = drive
    now = time.time()
    incident = _incident_at(now - 300)
    if not with_drive:
        v.drive = None
    for ago in (400, 340, 200, 100):  # too early, the minute before, then while Home Assistant was stopped
        frigate(now - ago)
    monkeypatch.setattr(v, "incident_captures", lambda: [])
    monkeypatch.setattr(v, "frigate_get", None)
    await v._footage_live({"folder": incident, "rooms": {"yard"}, "test": False, "started": now})  # its capture started again
    kept = os.listdir(f"{v.cfg.storage.root}/footage/{incident}")
    assert len(kept) == 3 and all(n.endswith("_seg.mp4") for n in kept)
    if with_drive:
        await _until(lambda: _in_drive(d.files.get(incident, {})) == set(kept))
    else:
        assert not d.files


async def test_clips_only_for_a_camera_whose_files_cannot_be_read(hass, drive, frigate, monkeypatch):
    v, *_ = drive
    now, asked = time.time(), []
    v.cfg.cameras["far"] = copy.copy(v.cfg.cameras["yard"])
    object.__setattr__(v.cfg.cameras["far"], "frigate", dataclasses.replace(v.cfg.cameras["yard"].frigate, files="/not/here"))
    frigate(now - 100)
    monkeypatch.setattr(v, "incident_captures", lambda: [])

    async def clips(folder, start, end, rooms):
        asked.append((folder, round(now - start), rooms))

    monkeypatch.setattr(v, "copy_footage", clips)
    incident = _incident_at(now - 120)
    await v._footage_live({"folder": incident, "rooms": {"yard", "far"}, "test": False, "started": now})
    assert asked == [(incident, asked[0][1], ["far"])] and 119 <= asked[0][1] <= 121


async def test_a_refused_picture_is_not_kept(hass, drive):
    v, d, told, picture = drive
    d.error = ApiError(403, "storage quota exceeded")
    v._send_to_incident([picture(n) for n in range(4)], INCIDENT)
    await _until(lambda: told)
    assert [k for k, _ in told] == ["drive_failed"] and v.uploads["failed"] == 4
    assert not v._held and not v._uplink.down and not v._incident_files[INCIDENT] and v._resending is None


async def test_a_purged_picture_is_no_longer_waited_for(hass, drive):
    v, d, _, picture = drive
    d.error = CUT
    paths = [picture(n) for n in range(4)]
    v._send_to_incident(paths, INCIDENT)
    await _until(lambda: len(v._held.get(INCIDENT, ())) == 4)
    for p in paths:
        os.remove(p)
    d.error = None
    await _until(lambda: not v._held and v._resending.done())
    assert INCIDENT not in d.files


async def test_the_daily_test_failing_leaves_drive_looked_for(hass, drive):
    v, d, *_ = drive
    d.error = CUT
    assert not await v._upload_one(__file__, "tests")
    assert v._uplink.down and not v._held
    d.error = None
    await _until(lambda: v._resending.done())
    assert not v._uplink.down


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

    monkeypatch.setattr(v, "_visit_told", broken)
    assert await v.set_quiet("visit", time.time(), source="Bob")
    assert v.engine.state == "armed_away" and "switch.turn_off" in calls


async def test_a_hung_garden_speaker_does_not_hold_the_sirens(hass, house):
    v, calls, _, hang = house
    hang.add("media_player.play_media")
    garden = asyncio.create_task(v.handle([GardenSiren(5)]))
    await asyncio.sleep(0.05)
    assert v.sirens._lock.locked()
    async with asyncio.timeout(10):
        await _go_off(v)
        await garden
    assert "switch.turn_on" in calls
    assert "media_player.yard" in v.sirens._timers or v.sirens.is_sounding("media_player.yard")  # stopped all the same


@pytest.mark.parametrize("how", ["fail", "hang"])
async def test_the_alarm_sounds_without_its_settings_a_chime_does_not(hass, house, how):
    v, calls, fail, hang = house
    {"fail": fail, "hang": hang}[how].update({"number.set_value", "select.select_option"})
    await v.sirens.chime("living")
    assert "switch.turn_on" not in calls
    await _go_off(v)
    assert "switch.turn_on" in calls


async def test_the_privacy_action_still_takes_what_2_0_0_did(hass, house):
    v, *_ = house
    await hass.services.async_call("vigie_alarm", "privacy", {"on": True, "away": True, "rooms": ["yard"]}, blocking=True)
    await hass.async_block_till_done()
    assert v.private_rooms == {"yard"}


async def test_house_privacy_off_a_camera_closed_by_hand_stays_so_until_the_arming(hass, house):
    v, *_ = house
    v.set_house_privacy(False)
    await hass.async_block_till_done()
    assert not v.private_rooms  # turned off: every camera opens
    v.set_logical_privacy("yard", True)
    await v.alarm_request("arm", "armed_away", by="Alice")
    await hass.async_block_till_done()
    assert not v.private_rooms
    v.set_logical_privacy("yard", True)
    await v.alarm_request("disarm", by="Alice")
    await hass.async_block_till_done()
    assert v.private_rooms == {"yard"}
    v.apply_privacy(unknown=False)  # as a minute after a restart
    await hass.async_block_till_done()
    assert v.private_rooms == {"yard"}


async def test_an_image_asked_before_privacy_is_not_kept(hass, house, monkeypatch):
    v, *_ = house
    v.set_logical_privacy("yard", False)
    asked, answer = asyncio.Event(), asyncio.Event()

    async def image():
        asked.set()
        await answer.wait()
        return b"frame"

    monkeypatch.setattr(v, "_camera_entity", lambda entity: SimpleNamespace(async_camera_image=image))
    fetch = asyncio.create_task(v._fetch("yard", "direct"))
    await asked.wait()
    v.set_logical_privacy("yard", True)
    answer.set()
    assert await fetch is None
    assert not v._cam("yard").mem and not v._cam("yard").fails["direct"]


async def test_frigate_follows_the_privacy_of_the_moment(hass, house, monkeypatch):
    """A try that fails, the camera opened meanwhile: the next try goes by its privacy then. Without a shutter, it is
    Vigie's own state, whatever its switch is called."""
    from custom_components.vigie_alarm import frigate

    v, *_ = house
    monkeypatch.setattr(frigate, "PRIVACY_RETRY", 0)
    monkeypatch.setattr(v, "_frigate_recordings_entity", lambda room: "switch.yard_recordings")
    v._frigate_privacy_rooms, v._frigate_privacy_failed = {"yard": "switch.renamed"}, {}
    v._frigate_privacy_locks = {"yard": asyncio.Lock()}
    hass.states.async_set("switch.yard_recordings", "on")
    acts, broken = [], [True]

    async def record(call):
        acts.append(call.service)
        if broken.pop() if broken else False:
            v.private_rooms.discard("yard")
            raise HomeAssistantError("Frigate is away")
        hass.states.async_set("switch.yard_recordings", call.service.removeprefix("turn_"))

    for name in ("turn_on", "turn_off"):
        hass.services.async_register("switch", name, record)
    v.set_logical_privacy("yard", False)
    await hass.async_block_till_done()
    acts.clear()
    v.set_logical_privacy("yard", True)
    await hass.async_block_till_done()
    assert acts == ["turn_off"] and hass.states.get("switch.yard_recordings").state == "on"
    v.set_logical_privacy("yard", True)
    await hass.async_block_till_done()
    assert acts == ["turn_off", "turn_off"] and hass.states.get("switch.yard_recordings").state == "off"


async def test_frigate_is_found_from_its_entities_and_asked_by_vigie_itself(hass, house, monkeypatch):
    """Nothing is read from Frigate's integration but its entities; Frigate is asked at the configuration's address."""
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.helpers import entity_registry as er
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.vigie_alarm.core.config import FrigateCam, FrigateServer

    v, *_ = house
    entry = MockConfigEntry(domain="frigate", state=ConfigEntryState.LOADED)
    entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create("camera", "frigate", f"{entry.entry_id}:camera:yard_cam", suggested_object_id="yard",
                                           config_entry=entry)
    object.__setattr__(v.cfg.cameras["yard"], "frigate", FrigateCam("yard"))
    assert v.frigate_ref("yard") is None and v.frigate_issues() == {"yard": "no_frigate"}  # its camera says nothing yet
    hass.states.async_set("camera.yard", "recording", {"client_id": "nvr", "camera_name": "yard_cam"})
    ref = v.frigate_ref("yard")
    assert ref is not None and ref.as_dict() == {"instance": "nvr", "camera": "yard_cam"}
    hass.states.async_set("camera.yard", "unavailable")  # down, without attributes: still known
    assert v.frigate_ref("yard") == ref

    asked = []

    class Api:
        async def get(self, path, timeout):
            asked.append(path)
            if len(asked) > 1:
                raise ApiError(0, "Frigate: no answer")
            return b"frame"

    assert v.frigate_issues() == {"yard": "no_url"} and await v.frigate_get(ref, "a") is None
    assert await v._footage_read("yard") == {} and not v.footage_failing()  # nobody to ask: no failure
    monkeypatch.setattr(v, "frigate_api", Api())
    object.__setattr__(v.cfg, "frigate", FrigateServer("http://nvr:5000"))
    assert v.frigate_issues() == {} and await v.frigate_get(ref, "b") == b"frame" and await v.frigate_get(ref, "c") is None
    object.__setattr__(v.cfg, "frigate", FrigateServer("http://nvr:5000", instance="barn"))
    assert v.frigate_issues() == {"yard": "other_url"} and await v.frigate_get(ref, "d") is None and asked == ["b", "c"]


async def test_footage_that_cannot_be_written_does_not_lose_the_rest(hass, house, monkeypatch):
    from custom_components.vigie_alarm import frigate

    v, *_ = house
    sent, tries = [], []

    def write(path, data, t):
        tries.append(path)
        if len(tries) == 1:
            raise OSError("disk full")

    async def clip(*a, **k):
        return b"clip"

    async def ensure(paths, folder):
        sent.extend(paths)

    cam = SimpleNamespace(frigate=SimpleNamespace(before=0, max=1800))
    monkeypatch.setattr(v, "cfg", SimpleNamespace(cameras={"yard": cam, "living": cam}, storage=SimpleNamespace(root="/nowhere")))
    monkeypatch.setattr(frigate, "SETTLE", 0)
    monkeypatch.setattr(frigate, "_write", write)
    monkeypatch.setattr(v, "frigate_ref", lambda room: SimpleNamespace(camera=room))
    monkeypatch.setattr(v, "frigate_asked", lambda _ref: object())
    monkeypatch.setattr(v, "frigate_get", clip)
    monkeypatch.setattr(v, "_ensure_in_folder", ensure)
    monkeypatch.setattr(v, "drive", object())
    now = time.time()
    await v.copy_footage("incident_20261224_120000", now - 60, now, ["yard", "living"])
    assert len(tries) == 2 and sent == [tries[1]]


def test_one_bad_address_does_not_stop_the_pings(monkeypatch):
    import icmplib
    from custom_components.vigie_alarm import ping

    asked = []
    monkeypatch.setattr(ping, "_socket_mode", lambda: False)
    monkeypatch.setattr(ping.socket, "getaddrinfo", lambda h, *a, **k: "cam..local".encode("idna") if ".." in h else [
        (ping.socket.AF_INET6, 0, 0, "", ("fe80::1", 0)), (ping.socket.AF_INET, 0, 0, "", ("10.0.0.2", 0))])
    monkeypatch.setattr(icmplib, "multiping", lambda addresses, **k: asked.extend(addresses) or [
        SimpleNamespace(address=x, avg_rtt=3.0, is_alive=True) for x in addresses])
    assert ping.ping_all(["cam..local", "cam.local"]) == {"cam..local": None, "cam.local": 3.0}
    assert asked == ["10.0.0.2"]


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


async def test_the_settings_wait_for_the_sirens_to_be_stopped(hass, house, monkeypatch):
    """Disarmed already, the sirens' stop still going: a reload would cut it."""
    v, *_ = house
    await _go_off(v)
    stopping, go = asyncio.Event(), asyncio.Event()

    async def off(*a, **k):
        stopping.set()
        await go.wait()

    monkeypatch.setattr(v.sirens, "off", off)
    task = hass.async_create_task(v.alarm_request("disarm", by="Alice"))
    async with asyncio.timeout(5):
        await stopping.wait()
    assert v.engine.state == "disarmed" and v.busy() == "finishing"
    go.set()
    await task
    await hass.async_block_till_done()
    assert v.busy() is None


async def test_a_speech_engine_that_fails_or_hangs_does_not_hold_the_next_messages(hass, house, monkeypatch):
    from custom_components.vigie_alarm import tts

    v, *_ = house
    asked = []

    async def audio(_hass, text):
        asked.append(text)
        if len(asked) == 1:
            raise HomeAssistantError("no internet")
        if len(asked) == 2:
            await asyncio.sleep(60)

    monkeypatch.setattr(tts, "PREPARE_CAP", 0.05)
    monkeypatch.setattr(tts, "generate_media_source_id", lambda _hass, text, **_: text)
    monkeypatch.setattr(tts, "async_get_media_source_audio", audio)
    await v._precache_tts()
    assert len(asked) == len(v._known_texts(v.cfg)) > 3


async def test_the_journal_names_the_garden_speaker_as_the_settings_do(hass, house, monkeypatch):
    from custom_components.vigie_alarm.core.const import GARDEN_SPEAKER

    v, *_ = house
    lines = []

    async def log(text, *a, **k):
        lines.append(text)

    monkeypatch.setattr(v, "_log", log)
    say = v.cfg.say("garden_warning", [GARDEN_SPEAKER])
    await v.handle(say)
    await hass.async_block_till_done()
    v.sirens._sounding["media_player.yard"] = object()  # it plays the alarm sound: the message is skipped
    await v.handle(say)
    await hass.async_block_till_done()
    assert any(x.startswith("🔊 garden:") for x in lines) and any("not said on garden " in x for x in lines), lines
    assert not any("@garden" in x for x in lines)


async def test_the_cameras_images_are_for_admins_only(hass, house, monkeypatch, hass_ws_client, hass_client,
                                                      hass_client_no_auth, hass_read_only_access_token):
    from homeassistant.components.http.auth import async_sign_path

    v, *_ = house

    async def image(*a):
        return "direct", 1700000000.0

    async def frame(*a):
        return b"frame"

    monkeypatch.setattr(v, "panel_image", image)
    monkeypatch.setattr(v, "panel_image_bytes", lambda room, kind: b"live")
    monkeypatch.setattr(v, "frigate_ref", lambda room: SimpleNamespace(camera="yard", instance="frigate"))
    monkeypatch.setattr(v, "frigate_api", object())
    monkeypatch.setattr(v, "frigate_get", frame)
    admin, ws = await hass_client(), await hass_ws_client(hass)
    guest, page = await hass_client(hass_read_only_access_token), await hass_client_no_auth()  # an <img>: no token
    guest_token = hass.auth.async_validate_access_token(hass_read_only_access_token).id
    for ask, body in (({"type": "vigie_alarm/image"}, b"live"), ({"type": "vigie_alarm/frigate_still", "t": 1700000000}, b"frame"),
                      ({"type": "vigie_alarm/frigate_still", "t": 1700000000, "height": 360}, b"frame")):
        await ws.send_json_auto_id({**ask, "room": "yard"})
        url = (await ws.receive_json())["result"]["url"]  # signed with the panel's connection
        path = url.split("?")[0]
        got = await page.get(url)
        assert got.status == 200 and await got.read() == body, path
        assert (await admin.get(path)).status == 200
        assert (await page.get(path)).status == 401
        assert (await guest.get(path)).status == 401, path
        signed = async_sign_path(hass, path, timedelta(minutes=1), refresh_token_id=guest_token)
        assert (await page.get(signed)).status == 401, path


async def test_a_refused_code_carries_its_key(hass, house, hass_ws_client):
    """What the dashboards' keypads get over the websocket: a key, whatever the language of the text."""
    from custom_components.vigie_alarm.alarm_control_panel import REFUSALS
    from homeassistant.helpers.translation import async_get_translations

    v, *_ = house
    from dataclasses import replace
    v.codes.codes += (replace(v.codes.codes[0], name="Guest", type="visitor", code="5678", stay=3600),)
    client = await hass_ws_client(hass)

    async def refused(service, **data):
        await client.send_json_auto_id({"type": "call_service", "domain": "alarm_control_panel", "service": service,
                                        "service_data": data, "target": {"entity_id": "alarm_control_panel.vigie"}})
        r = await client.receive_json()
        assert not r["success"] and r["error"]["translation_domain"] == "vigie_alarm", r
        key = r["error"]["translation_key"]
        assert r["error"]["message"] == f"Validation error: {REFUSALS[key]}"
        return key

    assert await refused("alarm_disarm", code="5678") == "not_armed"
    await _go_off(v)
    assert await refused("alarm_arm_night", code="5678") == "code_visitor"
    assert await refused("alarm_disarm") == "code_wrong"  # none typed
    assert [await refused("alarm_disarm", code="0000") for _ in range(6)] == ["code_wrong"] * 5 + ["code_locked"]
    assert v.engine.state == "triggered"
    texts = await async_get_translations(hass, "fr", "exceptions", ["vigie_alarm"])
    assert texts["component.vigie_alarm.exceptions.code_wrong.message"] == "Code incorrect"


# ---- the sirens, by kind: two Zigbee ones, one of Home Assistant's siren domain, a speaker
LOUD_HOUSE = VIGIE_YAML.replace("type: resident", "type: resident, presence: person.a").replace("night: false", "night: full").replace("summary:", """  kitchen: {night: false, sirens: [switch.siren_2_alarm, siren.hall]}
  yard:
    night: false
    sirens: [media_player.yard]
    camera: {image: camera.yard, capture: false}
garden: {zone: yard}
sounds: {alarm: {siren: {tone: 5}, speaker: {loud: /loud.mp3, quiet: /quiet.mp3}}}
summary:""")
YARD, HALL = "media_player.yard", "siren.hall"
ZIGBEE = ["switch.siren_1_alarm", "switch.siren_2_alarm"]


class Devices:
    """The sirens' services: `calls` (service, entity, data); `broken`: services that "fail" or "hang"; `lines`: the logbook."""

    def __init__(self, hass):
        self.hass, self.calls, self.broken, self.lines = hass, [], {}, []
        for name in ("switch.turn_on", "switch.turn_off", "select.select_option", "number.set_value", "siren.turn_on",
                     "siren.turn_off", "media_player.volume_set", "media_player.play_media", "media_player.media_stop",
                     "tts.speak", "notify.mobile_app_phone"):
            hass.services.async_register(*name.split("."), self._run)
        hass.services.async_register("logbook", "log", callback(lambda call: self.lines.append(call.data["message"])))  # in the loop: written when the call returns

    async def _run(self, call):
        name, data = f"{call.domain}.{call.service}", dict(call.data)
        ids = data.pop("entity_id", [])
        self.calls += [(name, e, data) for e in ([ids] if isinstance(ids, str) else ids)]
        how = self.broken.get(name)
        if how == "fail":
            raise HomeAssistantError("refused")
        if how == "hang":
            await asyncio.sleep(60)

    def break_(self, how, *names):
        for name in names:
            if how == "missing":
                self.hass.services.async_remove(*name.split("."))
            else:
                self.broken[name] = how

    def of(self, *names):
        """The entities these services were called on."""
        return sorted(e for n, e, _ in self.calls if n in names)

    def played(self):
        return [d["media_content_id"] for n, e, d in self.calls if n == "media_player.play_media" and e == YARD]

    def said(self, text):
        return [x for x in self.lines if text in x]


@pytest.fixture
async def loud(hass, hass_storage, monkeypatch):
    """Vigie running with a siren of each kind, the sounds on."""
    from custom_components.vigie_alarm import sirens

    monkeypatch.setattr(sirens, "TARGET_CAP", 1.5)
    hass.states.async_set(DOOR, "off")
    for e in (*ZIGBEE, HALL, YARD):
        hass.states.async_set(e, "off")
    hass_storage["vigie_alarm.journal"] = {"version": 1, "minor_version": 1, "key": "vigie_alarm.journal",
                                           "data": {"sounds_on": True}}
    await _start(hass, hass_storage, LOUD_HOUSE)
    v = hass.data["vigie_alarm"]
    assert v.sounds_on
    yield v, Devices(hass)
    if "vigie_alarm" in hass.data:
        hass.data["vigie_alarm"].stop()


async def _later(hass, seconds):
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


async def test_each_siren_sounds_its_way_and_stops(hass, loud):
    v, dev = loud
    await _go_off(v)
    for n in (1, 2):  # the settings, then the alarm: never the alarm with the previous settings
        assert [c for c in dev.calls if f"siren_{n}_" in c[1]] == [
            ("number.set_value", f"number.siren_{n}_duration", {"value": 300}),
            ("select.select_option", f"select.siren_{n}_melody", {"option": "11"}),
            ("select.select_option", f"select.siren_{n}_volume", {"option": "high"}),
            ("switch.turn_on", f"switch.siren_{n}_alarm", {})]
    assert [c for c in dev.calls if c[1] == HALL] == [("siren.turn_on", HALL, {"tone": 5})]
    assert [c for c in dev.calls if c[1] == YARD] == [
        ("media_player.volume_set", YARD, {"volume_level": 1.0}),
        ("media_player.play_media", YARD, {"media_content_id": "/loud.mp3", "media_content_type": "music"})]
    dev.calls.clear()
    await v.alarm_request("disarm", by="Alice")
    assert dev.of("switch.turn_off") == ZIGBEE and dev.of("siren.turn_off") == [HALL]
    assert dev.of("media_player.media_stop") == [YARD]
    dev.calls.clear()
    await v.handle([SirensOff()])  # a speaker is only stopped when it plays: it may be playing something else
    assert dev.of("switch.turn_off") == ZIGBEE and dev.of("media_player.media_stop") == []


@pytest.mark.parametrize("how", ["fail", "hang", "missing"])
@pytest.mark.parametrize("broken", ["zigbee", "others"])
async def test_a_siren_that_fails_never_stops_the_others(hass, loud, how, broken):
    v, dev = loud
    zigbee, others = ("switch.turn_on", "switch.turn_off"), ("siren.turn_on", "siren.turn_off", "media_player.play_media",
                                                              "media_player.media_stop")
    dev.break_(how, *(zigbee if broken == "zigbee" else others))
    await _go_off(v)
    if broken == "zigbee":
        assert dev.of("siren.turn_on") == [HALL] and dev.of("media_player.play_media") == [YARD]
    else:
        assert dev.of("switch.turn_on") == ZIGBEE
    names = ["living", "kitchen"] if broken == "zigbee" else ["kitchen_2", YARD]
    assert [len(dev.said(f"⚠️ siren on {n} failed")) for n in names] == [1, 1], dev.lines
    await v.alarm_request("disarm", by="Alice")
    if broken == "zigbee":
        assert dev.of("siren.turn_off") == [HALL] and dev.of("media_player.media_stop") == [YARD]
    else:
        assert dev.of("switch.turn_off") == ZIGBEE
    assert [len(dev.said(f"⚠️ siren off {n} failed")) for n in names] == [1, 1], dev.lines
    assert v.engine.state == "disarmed"


async def test_a_siren_unavailable_is_journalled_as_not_sounded(hass, loud):
    v, dev = loud
    hass.states.async_set(ZIGBEE[0], "unavailable")
    await _go_off(v)
    assert len(dev.said(f"siren living: {ZIGBEE[0]} unavailable in HA, not sounded")) == 1
    assert ZIGBEE[1] in dev.of("switch.turn_on")
    await v.alarm_request("disarm", by="Alice")
    assert len(dev.said(f"siren living: {ZIGBEE[0]} unavailable in HA, not stopped")) == 1


async def test_at_night_only_the_night_zones_sirens(hass, loud):
    v, dev = loud
    await v.alarm_request("arm", "armed_night", by="Alice")
    await v.handle(v.engine.timer_fired("alarm_exit"))
    await v.alarm_request("trigger", reason="test")
    assert v.engine.state == "triggered" and v.engine.incident_home
    assert dev.of("switch.turn_on", "siren.turn_on", "media_player.play_media") == [ZIGBEE[0]]


async def test_home_mode_from_home_assistant(hass, loud):
    """alarm_arm_home: declared, no code from disarmed, a code back from away (as for the night), every zone's sirens."""
    v, dev = loud
    alarm = {"entity_id": "alarm_control_panel.vigie"}

    async def call(service):
        await hass.services.async_call("alarm_control_panel", service, alarm, blocking=True)
        await hass.async_block_till_done()
        return hass.states.get("alarm_control_panel.vigie")
    assert hass.states.get("alarm_control_panel.vigie").attributes["supported_features"] & 1  # ARM_HOME
    state = await call("alarm_arm_home")
    assert (state.state, state.attributes["arm_mode"]) == ("armed_home", "armed_home")
    await call("alarm_trigger")
    assert v.engine.state == "triggered" and v.engine.incident_home
    rang = dev.of("switch.turn_on", "siren.turn_on", "media_player.play_media")
    assert set(ZIGBEE) <= set(rang) and len(rang) > len(ZIGBEE)  # the zones silent at night too
    await v.alarm_request("disarm", by="Alice")
    await v.alarm_request("arm", "armed_away", by="Alice")
    await v.handle(v.engine.timer_fired("alarm_exit"))
    with pytest.raises(HomeAssistantError):
        await call("alarm_arm_home")
    assert v.engine.state == "armed_away"


async def test_a_disarm_while_the_sirens_wait_their_turn(hass, loud):
    """The garden's sound holds them: disarmed meanwhile, they must not start after their stop."""
    v, dev = loud
    dev.break_("hang", "media_player.play_media")
    garden = asyncio.create_task(v.handle([GardenSiren(5)]))
    await asyncio.sleep(0.05)
    alarm = asyncio.create_task(_go_off(v))
    await asyncio.sleep(0.05)
    assert v.engine.sirens_on and not alarm.done()
    disarm = asyncio.create_task(v.alarm_request("disarm", by="Alice"))
    async with asyncio.timeout(10):
        await asyncio.gather(garden, disarm, alarm, return_exceptions=True)
    assert dev.of("switch.turn_on", "siren.turn_on") == [] and dev.of("switch.turn_off") == ZIGBEE
    assert dev.said("not started: no longer wanted") and "🚨 sirens (away)" not in dev.lines


async def test_sirens_muted_the_alarm_is_only_journalled(hass, loud):
    v, dev = loud
    v.use_test_mode(TestMode(True, "voice"))
    await v.handle([Chime("living"), GardenSiren(5)])
    assert dev.of("switch.turn_on") == [ZIGBEE[0]]  # the chime isn't an alarm: it still plays
    await _go_off(v)
    assert dev.of("switch.turn_on", "siren.turn_on", "media_player.play_media") == [ZIGBEE[0]]
    assert len(dev.said("🔇 muted, would have played: the sirens (all)")) == 1
    await v.alarm_request("disarm", by="Alice")  # stopped all the same: the sounds may have been on when they started
    assert dev.of("switch.turn_off") == ZIGBEE


async def test_a_chime_is_quiet_and_short(hass, loud):
    v, dev = loud
    await v.handle([Chime("living"), Chime("kitchen_2")])  # siren.*: no chime by default
    assert dev.calls == [("number.set_value", "number.siren_1_duration", {"value": 1}),
                         ("select.select_option", "select.siren_1_melody", {"option": "1"}),
                         ("select.select_option", "select.siren_1_volume", {"option": "low"}),
                         ("switch.turn_on", ZIGBEE[0], {})]


async def test_a_timed_sound_ends_by_itself_unless_the_alarm_took_over(hass, loud, monkeypatch):
    from custom_components.vigie_alarm import testing

    async def no_wait(_s):
        """The tests' pause between two sounds."""

    v, dev = loud
    monkeypatch.setattr(testing, "asyncio", SimpleNamespace(sleep=no_wait))
    await v.test_sounds(["alarm_yard", "chime_living"])
    assert dev.played() == ["/loud.mp3"] and dev.of("switch.turn_on") == [ZIGBEE[0]]
    await _later(hass, 7)
    assert dev.of("media_player.media_stop") == []
    await _later(hass, 11)
    assert dev.of("media_player.media_stop") == [YARD]
    dev.calls.clear()
    await v.handle([GardenSiren(5)])
    await _later(hass, 6)
    assert dev.played() == ["/loud.mp3"] and dev.of("media_player.media_stop") == [YARD]
    dev.calls.clear()
    await v.handle([GardenSiren(5)])
    await _go_off(v)
    await _later(hass, 6)
    assert dev.played() == ["/loud.mp3"] * 2 and dev.of("media_player.media_stop") == []


async def test_a_speaker_that_falls_silent_during_the_alarm_plays_again(hass, loud, monkeypatch):
    from custom_components.vigie_alarm import sirens

    async def falls_silent():
        for state in ("playing", "idle"):
            hass.states.async_set(YARD, state)
            await hass.async_block_till_done()

    v, dev = loud
    await falls_silent()  # nothing to play
    assert dev.played() == []
    await _go_off(v)
    await falls_silent()  # it just started: not in a loop
    assert dev.played() == ["/loud.mp3"]
    monkeypatch.setattr(sirens, "SOUND_RETRY", 0)
    await falls_silent()
    assert dev.played() == ["/loud.mp3"] * 2 and len(dev.said(f"alarm sound stopped by itself on {YARD}")) == 1
    await v.alarm_request("disarm", by="Alice")
    await falls_silent()
    assert dev.played() == ["/loud.mp3"] * 2


async def test_test_mode_from_the_panel_quietens_the_cameras_and_is_kept(hass, loud, hass_storage, hass_ws_client):
    v, dev = loud
    await v.handle([GardenSiren(5)])
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "vigie_alarm/set_test_mode", "on": True, "noise": "quiet"})
    r = await client.receive_json()
    assert r["success"] and r["result"]["test_mode"] == {"on": True, "noise": "quiet"}
    await v.handle([GardenSiren(5)])
    assert dev.played() == ["/loud.mp3", "/quiet.mp3"]
    await client.send_json_auto_id({"type": "vigie_alarm/state"})
    assert (await client.receive_json())["result"]["test_mode"] == {"on": True, "noise": "quiet"}
    await v.async_flush()
    data = hass_storage["vigie_alarm.journal"]["data"]
    assert data["test_mode"] == {"on": True, "noise": "quiet"} and data["sounds_on"] is True


@pytest.mark.parametrize("saved, test, played", [
    ({"sounds_on": True, "camera_loud": False}, {"on": False, "noise": "voice"}, ["/loud.mp3"]),  # 2.4.0's: off is always loud
    ({"sounds_on": False}, {"on": True, "noise": "voice"}, []),
    ({"sounds_on": True, "test_mode": {"on": True, "noise": "quiet"}}, {"on": True, "noise": "quiet"}, ["/quiet.mp3"]),
    ({}, {"on": True, "noise": "voice"}, []),  # a first installation
])
async def test_test_mode_after_a_restart(hass, hass_storage, saved, test, played):
    hass_storage["vigie_alarm.journal"] = {"version": 1, "minor_version": 1, "key": "vigie_alarm.journal", "data": saved}
    await _start(hass, hass_storage, LOUD_HOUSE)
    dev, v = Devices(hass), hass.data["vigie_alarm"]
    assert v.test_mode.dump() == test
    await v.handle([GardenSiren(5)])
    assert dev.played() == played
    v.stop()


async def test_test_mode_changed_during_the_alarm_applies_at_once(hass, loud):
    v, dev = loud
    await _go_off(v)
    dev.calls.clear()
    await v.set_test_mode(True, "voice")
    assert dev.of("switch.turn_off") == ZIGBEE and dev.of("media_player.media_stop") == [YARD]
    await v.set_test_mode(True, "quiet")
    assert dev.of("switch.turn_on") == ZIGBEE and dev.played() == ["/quiet.mp3"]
    await v.set_test_mode(False)
    assert dev.played() == ["/quiet.mp3", "/loud.mp3"] and v.engine.state == "triggered"


async def test_without_any_noise_nothing_is_heard(hass, loud):
    v, dev = loud
    v.use_test_mode(TestMode(True, "none"))
    await v.handle([Chime("living")])
    await _go_off(v)
    await v.set_quiet("visit", time.time(), source="Bob")  # its own message too
    await hass.async_block_till_done()
    assert dev.of("switch.turn_on", "siren.turn_on", "media_player.play_media", "tts.speak") == []
    assert dev.said("🔇 muted, would have played: the chime living")


async def test_the_test_mode_switch_keeps_the_noise(hass, loud):
    v, _ = loud
    switch = hass.data["entity_components"]["switch"].get_entity("switch.vigie_test_mode")
    v.use_test_mode(TestMode(False, "none"))
    for to in ("on", "off"):
        await getattr(switch, f"async_turn_{to}")()  # the service is the devices'
        await hass.async_block_till_done()
        state = hass.states.get("switch.vigie_test_mode")
        assert (state.state, state.attributes["noise"]) == (to, "none") and v.sounds_on == (to == "off")


async def test_the_entities_of_before_leave_the_registry(hass, hass_storage):
    from homeassistant.helpers import entity_registry as er

    reg = er.async_get(hass)
    old = [reg.async_get_or_create(domain, "vigie_alarm", unique_id).entity_id for domain, unique_id in (
        ("switch", "vigie_sounds"), ("switch", "vigie_silent_alarm"), ("binary_sensor", "vigie_silent_alarm"))]
    await _start(hass, hass_storage, LOUD_HOUSE)
    assert [reg.async_get(e) for e in old] == [None] * 3 and reg.async_get("switch.vigie_test_mode") is not None
    assert not hass.services.has_service("vigie_alarm", "silent") and not hass.services.has_service("vigie_alarm", "drill")
    hass.data["vigie_alarm"].stop()


async def test_its_a_visitor_stops_the_alarm(hass, house):
    v, calls, *_ = house
    await _go_off(v)
    calls.clear()
    hass.bus.async_fire("mobile_app_notification_action", {"action": "VIGIE_ITS_ME"})
    await hass.async_block_till_done()
    assert v.quiet.visit and v.engine.state == "armed_away" and "switch.turn_off" in calls


async def test_stopped_nothing_sounds_or_stops_later(hass, loud):
    v, dev = loud
    hass.states.async_set(YARD, "playing")
    await v.handle([GardenSiren(5)])
    v.stop()
    dev.calls.clear()
    hass.states.async_set(YARD, "idle")
    await _later(hass, 6)
    assert dev.calls == []


# ---- a visit over a restart, from what is written in the Store (an older one too)
VISITED = LOUD_HOUSE.replace("camera: {image: camera.yard, capture: false}", "camera: {image: camera.yard}")
HOUR = 3600


@pytest.fixture
async def restarted(hass, hass_storage, monkeypatch):
    """`await restarted(quiet, visit=…, alarm=…, wifi=…)`: Vigie started on that Store -> (Vigie, its sirens' services,
    the captures' folders)."""
    from custom_components.vigie_alarm.capture import CaptureMixin

    folders = []

    async def start_capture(_self, folder):
        folders.append(folder)

    async def nothing(*_a, **_k):
        """No camera to read."""

    monkeypatch.setattr(CaptureMixin, "start_capture", start_capture)
    for name in ("capture_sync", "stop_capture"):
        monkeypatch.setattr(CaptureMixin, name, nothing)
    hass.states.async_set(DOOR, "off")

    async def start(quiet, visit=None, alarm="armed_away", wifi=None):
        hass_storage["vigie_alarm.journal"] = {"version": 1, "minor_version": 1, "key": "vigie_alarm.journal", "data": {
            "sounds_on": True, "quiet": quiet, "visit": visit, "visitor_wifi": wifi,
            "alarm": {"state": alarm, "arm_mode": None if alarm == "disarmed" else alarm}}}
        await _start(hass, hass_storage, VISITED)
        dev = Devices(hass)  # after it: Home Assistant's own switch services come with Vigie's switches
        v = hass.data["vigie_alarm"]
        monkeypatch.setattr(v, "_door_event", lambda *_: None)
        return v, dev, folders

    yield start
    if "vigie_alarm" in hass.data:
        hass.data["vigie_alarm"].stop()


async def _door_opens(hass):
    for state in ("off", "on"):
        hass.states.async_set(DOOR, state)
        await hass.async_block_till_done()


async def test_an_interrupted_visit_goes_on(hass, restarted):
    now = time.time()
    quiet = {"mode": "visit", "until": now + HOUR, "chat": "", "asked": now + HOUR, "ceiling": now + 3 * HOUR, "source": "Bob"}
    visit = {"record": "visit_20270101_100000", "started": now - HOUR, "last": now - 600}
    v, _, folders = await restarted(quiet, visit, wifi={"owned": True, "blocked": False})
    e = v.engine
    assert v.quiet.visit and e.visitor and e.watch_situation() == "visit"
    assert (e.visit_started, e.visit_last) == (now - HOUR, now - 600)
    assert folders == [e.visit_record] == ["visit_20270101_100000"]  # the same record goes on
    assert v.visitor_watch.owned and "visit_end" in v._timers
    data = v._data_to_save()
    assert data["quiet"] == quiet and data["visit"] == visit  # written back as it was read
    state = hass.states.get("alarm_control_panel.vigie")
    assert state.state == "armed_custom_bypass" and state.attributes["visit"] is True
    await _door_opens(hass)
    assert e.state == "armed_away" and e.visit_last > now - 600  # no countdown: activity
    hass.states.async_set(DOOR, "off")
    await hass.async_block_till_done()
    await v.set_quiet("off", source="Bob")
    assert not v.quiet.visit and not e.visitor and v._data_to_save()["quiet"] is v._data_to_save()["visit"] is None
    await _door_opens(hass)
    assert e.state == "pending"  # the house is watched again


@pytest.mark.parametrize("quiet", [
    {"mode": "visit", "until": None},  # without an end
    {"mode": "visit", "until": None, "chat": "", "asked": None, "ceiling": None, "source": ""}])
async def test_a_visit_from_a_store_without_its_record_starts_one(hass, restarted, quiet):
    """Saved without an end: it gets one, as every visit has."""
    v, _, folders = await restarted(quiet)
    e = v.engine
    assert v.quiet.visit and e.visitor and "visit_end" in v._timers
    assert 0 < v.quiet.until - time.time() <= v.cfg.visits.idle < v.quiet.ceiling - time.time() <= 4 * HOUR
    assert folders == [e.visit_record] and folders[0].startswith("visit_")
    assert time.time() - e.visit_started < 60 and not v.visitor_watch.owned
    await _door_opens(hass)
    assert e.state == "armed_away"


async def test_a_visit_over_while_stopped_ends_and_the_house_is_watched(hass, restarted):
    now = time.time()
    v, _, _ = await restarted({"mode": "visit", "until": now - 60, "chat": "", "asked": now - HOUR, "ceiling": now - 60,
                                 "source": "Bob"}, {"record": "visit_x", "started": now - 4 * HOUR, "last": now - 2 * HOUR})
    assert v.quiet.visit and v.engine.visitor  # until its timer
    await _later(hass, 2)
    assert not v.quiet.visit and not v.engine.visitor and v.engine.state == "armed_away"
    await _door_opens(hass)
    assert v.engine.state == "pending"


async def test_a_visit_saved_with_the_house_disarmed_ends_at_the_start(hass, restarted):
    v, dev, folders = await restarted({"mode": "visit", "until": None}, alarm="disarmed")
    assert not v.quiet.visit and not v.engine.visitor and folders == []
    await _go_off(v)
    assert dev.of("switch.turn_on") == ZIGBEE


@pytest.mark.parametrize("quiet", [None, {"mode": "off"}, {"mode": "bogus", "until": 5}, {"mode": "silent", "until": None}, "visit", {"until": 5}])
async def test_an_unreadable_quiet_mode_is_off(hass, restarted, quiet):
    v, _, _ = await restarted(quiet, {"record": "visit_x", "started": 1.0, "last": 1.0}, wifi={"owned": True})
    assert not v.quiet.visit and not v.engine.visitor and not v.visitor_watch.owned
    await _door_opens(hass)
    assert v.engine.state == "pending"


async def test_a_visit_starts_and_ends_in_both_the_engine_and_the_house(hass, restarted):
    """Whatever the change, `Vigie.quiet` and the engine agree, and what is written says so."""
    v, _, folders = await restarted(None)
    seen = []
    for mode, kw in (("visit", {"source": "Bob"}), ("visit", {"until": time.time() + HOUR}), ("off", {}), ("visit", {}),
                     ("off", {"exit_delay": True}), ("off", {})):
        assert await v.set_quiet(mode, **kw)
        saved = v._data_to_save()
        assert v.engine.visitor == v.quiet.visit == (saved["visit"] is not None) == (mode == "visit")
        assert (saved["quiet"] or {"mode": "off"})["mode"] == v.quiet.mode == mode
        seen.append(v.engine.state)
    assert seen == ["armed_away"] * 4 + ["arming"] * 2 and len(folders) == 2
    await v.alarm_request("disarm", by="Alice")
    assert not await v.set_quiet("visit", source="Bob") and not v.engine.visitor  # nothing to keep quiet


# ---------------------------------------------------------------------------- one detection by Frigate, one event
TAPO, OCC = "binary_sensor.yard_person", "binary_sensor.yard_person_occupancy"


@pytest.fixture
async def seen(hass, house, monkeypatch, tmp_path):
    """The house armed, its yard seen by the camera's own sensor and by Frigate's; the model says a cat."""
    from homeassistant.helpers import entity_registry as er

    from custom_components.vigie_alarm.core import Verdict

    v, *_ = house
    er.async_get(hass).async_get_or_create("binary_sensor", "frigate", "occ", suggested_object_id=OCC.split(".")[1])
    object.__setattr__(v.cfg.zones["yard"], "sensors", tuple(SimpleNamespace(entity=e, zone="yard", kind="person", check="llm", offline=None) for e in (TAPO, OCC)))
    object.__setattr__(v.cfg.storage, "root", str(tmp_path))
    object.__setattr__(v.cfg.person_check, "frames", 1)
    asked, items = [], []

    async def snap(room, kind, path, **_k):
        return True

    async def verdict(models, images, *a, **k):
        asked.append(list(images))
        return Verdict(False, 0.0, True, "A cat.", "fast")

    async def get(ref, path, timeout=10):
        return json.dumps(items).encode() if path.startswith("api/review") else b"webp"

    monkeypatch.setattr(v, "_snap", snap)
    monkeypatch.setattr(v, "_llm_verdict", verdict)
    monkeypatch.setattr(v, "frigate_ref", lambda _room: SimpleNamespace(camera="yard", instance="frigate"))
    monkeypatch.setattr(v, "frigate_api", object())
    monkeypatch.setattr(v, "frigate_get", get)
    v._frigate_polled = {}
    await v.alarm_request("arm", "armed_away", by="Alice")
    await v.handle(v.engine.timer_fired("alarm_exit"))

    async def detect(sensor):
        await v.handle(v.engine.person_detected("yard", sensor=sensor))
        await _until(lambda: not any(e.get("pending") for e in v.history["yard"]))

    def review(start, end):
        items.append({"id": f"r{len(items)}", "start_time": start, "end_time": end, "data": {"objects": ["person"]},
                      "thumb_path": f"/media/frigate/clips/review/thumb-yard-r{len(items)}.webp"})

    return v, detect, review, asked


async def _recheck(v):
    await v.handle(v.engine.timer_fired("person_recheck_yard"))
    await _until(lambda: not any(e.get("pending") for e in v.history["yard"]))


@pytest.mark.parametrize("review_first", [True, False])
@pytest.mark.parametrize("reloaded", [True, False])
async def test_a_detection_by_frigate_is_one_event(seen, review_first, reloaded):
    """The camera's own detection is checked, Frigate's a moment later waits for the lock: two events, not four."""
    v, detect, review, asked = seen
    await detect(TAPO)
    await detect(OCC)
    own, ev = v.history["yard"]
    assert (own["status"], ev["mode"], ev["status"]) == ("pet", "evidence", "trace")
    if reloaded:  # as after a restart: the journal holds a copy
        ev = v.history["yard"][1] = dict(ev)
    t, taken = ev["t"], ev["frames"][0]
    review(t - 0.3, t + 2)
    for step in ((v._poll_reviews(["yard"]), _recheck(v)) if review_first else (_recheck(v), v._poll_reviews(["yard"]))):
        await step
    assert [e["sensor"] for e in v.history["yard"]] == [TAPO, OCC] and v.history["yard"][1] is ev
    assert (ev["t"], ev["mode"], ev["why"], ev["status"], ev["frigate_label"]) == (t, "llm", "sensor_recheck", "pet", "person")
    assert ev["frames"][0] == taken and ev["frigate_thumb"] in ev["frames"] and len(ev["frames"]) == 2
    assert len(asked) == 2 and not any(p.endswith(".webp") for images in asked for p in images)  # Frigate's isn't checked
    kept = [e for e in v.sessions.active["events"] if e.get("kind") == "camera"]
    assert [(e["sensor"], e["status"], e.get("frigate_id")) for e in kept] == [(TAPO, "pet", None), (OCC, "pet", "r0")]
    assert v.sessions.active["counts"]["pet"] == 2 and v.sessions.active["counts"]["trace"] == 0
    await v._poll_reviews(["yard"])  # read again: known
    assert len(v.history["yard"]) == 2


async def test_a_detection_frigate_alone_knows_is_an_event_of_its_own(seen):
    v, detect, review, _ = seen
    await detect(TAPO)
    now = time.time()
    review(now - 1, now)
    await v._poll_reviews(["yard"])
    own, ev = v.history["yard"]
    assert "frigate_id" not in own and (ev["source"], ev["label"], ev["status"]) == ("frigate", "person", "trace")


async def test_a_review_waits_for_the_check_going_on(seen):
    v, detect, review, _ = seen
    await detect(OCC)
    ev = v.history["yard"][0]
    review(ev["t"], ev["t"] + 1)
    ev["pending"] = True
    await v._poll_reviews(["yard"])
    assert len(v.history["yard"]) == 1 and "frigate_id" not in ev
    ev["pending"] = False
    await v._poll_reviews(["yard"])
    assert len(v.history["yard"]) == 1 and ev["frigate_id"] == "r0" and ev["status"] == "pet"


async def test_the_alarms_notification_opens_its_session(hass, house):
    """A tap opens the panel on the journal's session; never for a phone listed in notify.without_panel."""
    from pytest_homeassistant_custom_component.common import async_mock_service

    v, *_ = house
    sent = {name: async_mock_service(hass, "notify", name) for name in ("gone", "mobile_app_phone")}
    object.__setattr__(v.cfg.notify, "without_panel", ("notify.gone",))
    await v.alarm_request("arm", "armed_away", by="Alice")
    await v.handle(v.engine.timer_fired("alarm_exit"))
    await v.alarm_request("trigger", reason="test")
    await hass.async_block_till_done()
    sid = v.sessions.active["id"]
    one = {n: next(c.data["data"] for c in calls if c.data["data"].get("tag") == "vigie_triggered") for n, calls in sent.items()}
    assert one["mobile_app_phone"]["url"].startswith(f"/vigie_alarm?session={sid}&t=")
    assert one["mobile_app_phone"]["clickAction"] == one["mobile_app_phone"]["url"]
    assert "url" not in one["gone"]
