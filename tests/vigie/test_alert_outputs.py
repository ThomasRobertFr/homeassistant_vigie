"""Engine tests: the camera LEDs, and the config beside them.

Run from the repo root:
    uv run --no-project --with pytest --with pyyaml pytest -p no:cacheprovider tests/vigie -q
"""

import pytest
import copy

import yaml

import vigie_core as E  # noqa: E402 - loaded by conftest.py

from test_engine import MAIN, WINDOW, arm, disarm, entry_over, pending, restart, trigger, trigger_over

RAW = yaml.safe_load(f"""
access: [{{name: Alice, type: resident, code: "1234"}}]
language: en
notify:
  targets: [notify.mobile_app_phone]
tts: {{entity: tts.test}}
entry: {{zone: living}}
zones:
  living:
    camera: {{image: camera.living_direct, led: switch.living_led, capture: false}}
    contacts: [{{entity: {MAIN}, name: Front door, main: true}}]
    sirens: [switch.siren_1_alarm, media_player.living_cam]
    speakers: [{{entity: media_player.living, volume: 0.6}}]
  bedroom:
    night: "off"
    camera: {{image: camera.bedroom_direct, led: switch.bedroom_led, capture: false}}
    sirens: [switch.siren_2_alarm, media_player.bedroom_cam]
    speakers: [{{entity: media_player.bedroom, volume: 0.4}}]
  kitchen:
    contacts: [{{entity: {WINDOW}, name: Kitchen window}}]
  garden:
    camera: {{image: camera.garden_direct, privacy: {{switch: switch.garden_privacy, auto: false}}, capture: false}}
gemini: {{api_key: KEY, strong: [gemini-4-carbon]}}
night: {{zone: bedroom}}
""")


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def clk():
    return Clock()


@pytest.fixture
def eng(clk):
    e = E.Engine(E.parse_config(RAW), clock=clk)
    e.restore_alarm(None)
    return e


def opened(eng, entity=MAIN):
    return eng.contact_changed(entity, "off", "on")


def kinds(cmds):
    return [type(c).__name__ for c in cmds]


# ----------------------------------------------------------------------- config

def test_config_new_sections():
    cfg = E.parse_config(RAW)
    assert cfg.retention == E.Retention()  # the defaults
    assert cfg.drive.backfill == 1800 and cfg.drive.cleanup is False
    assert cfg.cameras["garden"].privacy_switch == "switch.garden_privacy"
    assert cfg.leds_for() == [("living", "switch.living_led"), ("bedroom", "switch.bedroom_led")]  # night or not


def test_privacy_drives_the_shutter_or_only_reads_it():
    raw = copy.deepcopy(RAW)
    raw["zones"]["living"]["camera"]["privacy"] = {"switch": "switch.living_privacy"}
    cfg = E.parse_config(raw)
    assert cfg.cameras["living"].privacy_switch == "switch.living_privacy"
    priv = {c.key: c for c in cfg.privacy}
    assert priv["living"].auto  # driven
    assert not priv["garden"].auto and cfg.cameras["garden"].privacy_switch == "switch.garden_privacy"  # auto: false
    raw["zones"]["living"]["camera"] = {"image": "camera.living", "privacy_switch": "switch.living_privacy"}
    with pytest.raises(E.ConfigError, match="unknown key.* privacy_switch"):
        E.parse_config(raw)


def test_zone_name_and_icon():
    raw = copy.deepcopy(RAW)
    assert (E.parse_config(raw).zones["living"].name, E.parse_config(raw).zones["living"].icon) == ("Living", "")  # defaults
    raw["zones"]["living"].update({"name": " Living room ", "icon": "mdi:sofa"})
    z = E.parse_config(raw).zones["living"]
    assert (z.name, z.icon) == ("Living room", "sofa")


@pytest.mark.parametrize("mutate,match", [
    (lambda r: r.update({"flash": {"light": "light.x"}}), "unknown key"),  # not a valid key
    (lambda r: r.update({"traces": {"every": 60}}), "unknown key"),  # not a valid key: the capture runs all the time
    (lambda r: r.update({"capture": {"armed": True}}), "unknown key"),
    (lambda r: r.update({"retention": {"full": 0}}), "retention.full"),
    (lambda r: r.update({"retention": {"full": 86400 * 10}}), "full <= thin_until <= keep"),
    (lambda r: r.update({"retention": {"recordings": 86400 * 90}}), "retention.recordings"),
    (lambda r: r.update({"retention": {"forever": 1}}), "unknown key"),
    (lambda r: r["zones"]["living"]["camera"].update({"led": "light.x"}), "not a switch"),
    (lambda r: r["zones"]["living"].update({"name": " "}), "living.name"),
    (lambda r: r["zones"]["living"].update({"icon": "Sofa!"}), "living.icon"),
])
def test_config_errors(mutate, match):
    raw = copy.deepcopy(RAW)
    mutate(raw)
    with pytest.raises(E.ConfigError, match=match):
        E.parse_config(raw)


def test_retention_and_drive_settings():
    raw = copy.deepcopy(RAW)
    raw["retention"] = {"full": 43200, "keep": 30 * 86400}
    raw.setdefault("drive", {}).update({"cleanup": True, "backfill": 600})
    cfg = E.parse_config(raw)
    assert (cfg.retention.full, cfg.retention.thin_until, cfg.retention.keep) == (43200, 86400, 30 * 86400)
    assert cfg.drive.cleanup is True and cfg.drive.backfill == 600


# ----------------------------------------------------------------------- camera LEDs

def leds(cmds):
    return [c for c in cmds if isinstance(c, E.CameraLeds)]


def test_leds_on_at_the_countdown_not_again_when_triggered(eng):
    arm(eng)
    assert leds(pending(eng, MAIN)) == [E.CameraLeds(True)]
    assert leds(entry_over(eng)) == []  # no off/on toggle
    assert eng.leds


def test_leds_on_when_triggered_without_a_countdown(eng):
    arm(eng)
    out = opened(eng, WINDOW)  # a window while away: at once
    assert eng.state == E.TRIGGERED
    assert leds(out) == [E.CameraLeds(True)]


def test_leds_at_night_too_and_off_with_it(eng):
    arm(eng, E.ARMED_NIGHT)
    assert leds(pending(eng, MAIN)) == [E.CameraLeds(True)]
    out = disarm(eng)
    assert leds(out) == [E.CameraLeds(False)]
    assert not eng.leds


def test_leds_off_when_a_visit_stops_the_countdown(eng):
    arm(eng)
    pending(eng, MAIN)
    out = eng.set_visitor(True)
    assert eng.state == E.ARMED_AWAY
    assert leds(out) == [E.CameraLeds(False)]


def test_leds_off_when_the_alarm_ends_back_to_armed(eng):
    trigger(eng)
    out = trigger_over(eng)
    assert leds(out) == [E.CameraLeds(False)]


def test_leds_off_at_disarm_once(eng):
    trigger(eng)
    out = disarm(eng)
    assert leds(out) == [E.CameraLeds(False)]
    assert leds(eng.arm(E.ARMED_AWAY)) == []


def test_leds_never_toggled_by_arming_or_a_quiet_disarm(eng):
    assert leds(arm(eng)) == []
    assert leds(disarm(eng)) == []


def test_leds_back_on_after_a_restart_while_triggered(clk):
    e = E.Engine(E.parse_config(RAW), clock=clk)
    out = restart(e, E.TRIGGERED)
    assert leds(out) == [E.CameraLeds(True)]
    e2 = E.Engine(E.parse_config(RAW), clock=clk)
    assert leds(restart(e2, E.PENDING)) == [E.CameraLeds(True)]


def test_no_led_camera_no_command(clk):
    raw = copy.deepcopy(RAW)
    for z in raw["zones"].values():
        (z.get("camera") or {}).pop("led", None)
    e = E.Engine(E.parse_config(raw), clock=clk)
    e.restore_alarm(None)
    arm(e)
    assert leds(pending(e, MAIN)) == []
