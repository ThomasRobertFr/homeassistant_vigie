"""Camera commands and privacy's steps: tries with the capture held off after a failure (core/camcommand.py),
opening a shutter already open, the preset move (core/privacy.py)."""

import asyncio
import contextlib

import vigie_core as E  # conftest loads custom_components/vigie_alarm/core as this package


def test_open_steps():
    assert E.open_steps("off", True) == (False, False)  # already open: straight to the preset
    assert E.open_steps("off", False) == (False, False)  # nothing to do
    assert E.open_steps("on", True) == (True, True)  # open it, let the shutter open, then move
    assert E.open_steps("on", False) == (True, False)
    assert E.open_steps("unavailable", True) == (True, True)  # not known to be open: opened
    assert E.open_steps(None, True) == (True, True)
    assert E.open_steps("on", True, shutter=False) == (True, False)  # kept private by Vigie: no shutter to wait for


def _cam_cfg(privacy):
    """A one-zone configuration whose camera has this `privacy` (the key left out for `...`)."""
    cam = {"image": "camera.lounge"}
    if privacy is not ...:
        cam["privacy"] = privacy
    return E.parse_config({"access": [{"name": "Alice", "type": "resident", "code": "1234"}], "language": "en",
                           "notify": {"targets": ["notify.mobile_app_phone"]}, "tts": {"entity": "tts.x"},
                           "entry": {"zone": "lounge"}, "gemini": {"api_key": "K", "strong": ["m"]},
                           "zones": {"lounge": {"camera": cam, "sirens": ["switch.lounge_siren_alarm"], "speakers": [{"entity": "media_player.lounge", "volume": 0.5}],
                                                "contacts": [{"entity": "binary_sensor.door", "name": "Door", "main": True}]}}})


def test_privacy_without_a_shutter_is_vigies():
    for raw in (..., True, {}, {"preset_select": "select.lounge_preset", "private_preset": "Wall"}):
        cfg = _cam_cfg(raw)
        (p,) = cfg.privacy
        assert p.logical and p.switch == E.logical_switch("lounge") == "switch.vigie_lounge_privacy"
        assert cfg.cameras["lounge"].privacy_switch is None  # no shutter's switch to read
    assert _cam_cfg({"preset_select": "select.lounge_preset"}).privacy[0].preset_select == "select.lounge_preset"


def test_privacy_shutters_and_auto():
    cfg = _cam_cfg({"switch": "switch.lounge_privacy"})  # a shutter, driven
    assert not cfg.privacy[0].logical and cfg.privacy[0].auto
    assert cfg.cameras["lounge"].privacy_switch == "switch.lounge_privacy"
    cfg = _cam_cfg({"switch": "switch.lounge_privacy", "auto": False})  # a shutter Vigie doesn't move on its own
    assert not cfg.privacy[0].auto and cfg.cameras["lounge"].privacy_switch == "switch.lounge_privacy"
    assert not _cam_cfg({"auto": False}).privacy[0].auto  # kept private by hand, without a shutter


def test_watch_during_defaults_and_values():
    assert _cam_cfg(...).privacy[0].watch_during == ("home_and_night", "away", "vacation", "visit")
    cfg = _cam_cfg({"watch_during": ["vacation", "away"]})
    assert cfg.privacy[0].watch_during == ("away", "vacation")  # in the usual order
    try:
        _cam_cfg({"watch_during": ["home"]})
        raise AssertionError("an unknown situation accepted")
    except E.ConfigError as err:
        assert "watch_during" in str(err)


def test_watch_during_default_without_night_where_someone_sleeps():
    raw = {"access": [{"name": "Alice", "type": "resident", "code": "1234"}], "language": "en",
           "notify": {"targets": ["notify.mobile_app_phone"]}, "tts": {"entity": "tts.x"},
           "entry": {"zone": "lounge"}, "gemini": {"api_key": "K", "strong": ["m"]},
           "zones": {"lounge": {"camera": {"image": "camera.lounge"}, "sirens": ["switch.lounge_siren_alarm"],
                                "speakers": [{"entity": "media_player.lounge", "volume": 0.5}],
                                "contacts": [{"entity": "binary_sensor.door", "name": "Door", "main": True}]},
                     "bedroom": {"night": "off", "camera": {"image": "camera.bedroom"}}}}
    priv = {p.key: p for p in E.parse_config(raw).privacy}
    assert "home_and_night" in priv["lounge"].watch_during and "home_and_night" not in priv["bedroom"].watch_during


def test_old_privacy_keys_are_converted():
    from vigie_core.messages import migrate

    raw = {"zones": {
        "a": {"camera": {"privacy": {"switch": "switch.a", "normal_when": "away"}}},
        "b": {"camera": {"privacy": {"switch": "switch.b", "drive": False}}},
        "c": {"camera": {"privacy": None}},
        "d": {"night": False, "camera": {"privacy": {"switch": "switch.d", "normal_when": "armed"}}},  # YAML off
        "e": {"camera": {"privacy": {"switch": "switch.e", "normal_when": "armed"}}}}}
    out, changed = migrate(raw)
    cams = {k: z["camera"]["privacy"] for k, z in out["zones"].items()}
    assert changed and cams["a"] == {"switch": "switch.a", "watch_during": ["away", "vacation", "visit"]}
    assert cams["b"] == {"switch": "switch.b", "auto": False}
    assert cams["c"] == {"watch_during": ["disarmed", "home_and_night", "away", "vacation", "visit"]}
    assert cams["d"]["watch_during"] == ["home_and_night", "away", "vacation", "visit"]  # watched at night
    assert cams["e"] == {"switch": "switch.e"}
    assert migrate(out) == (out, False)
    never = {"zones": {"a": {"camera": {"privacy": False}}}}  # null only: false was never a way to write it
    assert migrate(never) == (never, False)
    # beside the new keys, which win; null says nothing
    for priv, new in (({"drive": False, "auto": True}, {"auto": True}),
                      ({"drive": False, "auto": None}, {"auto": False}),
                      ({"normal_when": "away", "watch_during": ["night"]}, {"watch_during": ["home_and_night"]}),
                      ({"normal_when": "away", "watch_during": None}, {"watch_during": ["away", "vacation", "visit"]})):
        assert migrate({"zones": {"a": {"camera": {"privacy": priv}}}})[0]["zones"]["a"]["camera"]["privacy"] == new


def test_watch_situation_and_watches():
    ws = E.watch_situation
    assert ws(E.DISARMED, E.ARMED_AWAY, False) == "disarmed" and ws(None, None, False) == "disarmed"
    assert ws(E.ARMING, E.ARMED_NIGHT, False) == "home_and_night" and ws(E.ARMING, E.ARMED_AWAY, False) == "away"
    assert ws(E.ARMED_VACATION, E.ARMED_VACATION, False) == "vacation"
    assert ws(E.ARMED_HOME, E.ARMED_HOME, False) == ws(E.PENDING, E.ARMED_HOME, False) == "home_and_night"  # someone is home
    assert ws(E.PENDING, E.ARMED_NIGHT, False) == "home_and_night"  # the entry countdown: the armed mode
    assert ws(E.ARMED_AWAY, E.ARMED_AWAY, True) == "visit" and ws("armed_custom_bypass", E.ARMED_AWAY, False) == "visit"
    assert ws(E.TRIGGERED, E.ARMED_NIGHT, True) == "triggered"  # wins over a visit and the mode
    assert E.watches(("away",), "away", True) and not E.watches(("away",), "home_and_night", True)
    assert E.watches(("away",), "triggered", True)  # an alarm: always
    assert E.watches(("away",), "disarmed", False)  # house privacy off: every camera watches


class Cam:
    """A fake camera: `fails` tries refused, presets known after `refresh` if `known_after_refresh`."""

    def __init__(self, fails=0, known=True, known_after_refresh=True):
        self.fails, self.known, self.after = fails, known, known_after_refresh
        self.log = []  # what happened, in order
        self.held = False

    def options(self):
        return ["Normal", "Privacy"] if self.known else []

    async def refresh(self):
        self.log.append("refresh")
        self.known = self.after

    async def send(self):
        self.log.append(("send", self.held))
        if self.fails:
            self.fails -= 1
            raise RuntimeError("MOTOR_BUSY")

    async def sleep(self, s):
        self.log.append(("sleep", s))

    @contextlib.asynccontextmanager
    async def hold(self):
        self.held = True
        self.log.append("hold")
        try:
            yield
        finally:
            self.held = False
            self.log.append("release")

    def move(self, preset="Normal"):
        return asyncio.run(E.move_preset(preset, options=self.options, refresh=self.refresh, send=self.send,
                                         sleep=self.sleep, hold=self.hold))


def test_move_first_try_keeps_the_capture_going():
    cam = Cam()
    assert cam.move() is None
    assert cam.log == [("send", False)]  # no hold, no wait


def test_move_retried_with_the_capture_held_off():
    cam = Cam(fails=1)
    assert cam.move() is None
    assert cam.log == [("send", False), "hold", ("sleep", E.COMMAND_GAP), ("send", True), "release"]


def test_move_gives_up_after_three_tries():
    cam = Cam(fails=5)
    why = cam.move()
    assert why is not None and "MOTOR_BUSY" in why
    assert [x for x in cam.log if isinstance(x, tuple) and x[0] == "send"] == [("send", False), ("send", True),
                                                                                ("send", True)]
    assert cam.log[-1] == "release"  # the capture gets the camera back


def test_unknown_preset_refreshes_then_moves():
    cam = Cam(known=False)  # e.g. the integration's last poll missed the presets
    assert cam.move() is None
    assert cam.log == ["refresh", ("send", False)]


def test_preset_still_unknown_is_a_failure_not_a_silent_success():
    cam = Cam(known=False, known_after_refresh=False)
    why = cam.move()
    assert why is not None and "unknown" in why
    assert not any(isinstance(x, tuple) and x[0] == "send" for x in cam.log)  # nothing sent


def test_preset_absent_from_the_list():
    assert "unknown" in (Cam().move("Garage") or "")


def test_a_cancelled_move_is_not_retried():
    async def run():
        cam = Cam()

        async def send():
            raise asyncio.CancelledError

        cam.send = send
        try:
            await E.move_preset("Normal", options=cam.options, refresh=cam.refresh, send=cam.send,
                                sleep=cam.sleep, hold=cam.hold)
        except asyncio.CancelledError:
            return cam.log
        raise AssertionError("not cancelled")

    assert asyncio.run(run()) == []  # a newer request for this camera wins at once


def test_a_command_tried_three_times_with_the_capture_held_off_after_a_failure():
    cam = Cam(fails=2)  # e.g. an LED switch: send_with_tries on its own
    why = asyncio.run(E.send_with_tries(cam.send, sleep=cam.sleep, hold=cam.hold))
    assert why is None
    assert cam.log == [("send", False), "hold", ("sleep", E.COMMAND_GAP), ("send", True),
                       ("sleep", E.COMMAND_GAP), ("send", True), "release"]
    assert E.COMMAND_TRIES == 3


def test_panel_privacy_state():
    from vigie_core.panel_state import privacy_state

    logical = _cam_cfg(...).privacy[0]
    missing = lambda e: None  # noqa: E731 - its switch entity isn't there yet (startup)
    assert privacy_state(logical, missing, {"lounge"}) == {"entity": "switch.vigie_lounge_privacy", "state": "on"}
    assert privacy_state(logical, missing, set())["state"] == "off"  # never taken for private when it isn't
    shutter = _cam_cfg({"switch": "switch.lounge_privacy"}).privacy[0]
    assert privacy_state(shutter, lambda e: {"entity": e, "state": "unavailable"}, {"lounge"})["state"] == "unavailable"


def test_privacy_plan():
    armed = ("night", "away", "vacation", "visit", "triggered")
    away_only = ("away", "vacation", "visit", "triggered")
    cams = [("living", armed, True), ("bedroom", away_only, True), ("garden", ("disarmed", *armed), False)]
    # arming night: the living room opens, the bedroom stays private, the garden (open) goes back to its preset
    assert E.privacy_plan(cams, "disarmed", "night", True) == ([], ["living", "garden"])
    # already as wanted, no arming: nothing to do
    assert E.privacy_plan([("living", armed, False), ("bedroom", away_only, True)], "night", "night", True) == ([], [])
    # the alarm goes off at night: the bedroom opens too
    assert E.privacy_plan([("living", armed, False), ("bedroom", away_only, True)], "night", "triggered", True) == (
        [], ["bedroom"])
    # disarm: private but the garden
    assert E.privacy_plan([("living", armed, False), ("garden", ("disarmed", *armed), False)], "away", "disarmed",
                          True) == (["living"], [])
    # house privacy off: every camera watches...
    shut = [("bedroom", away_only, True), ("garden", ("disarmed", *armed), True)]
    assert E.privacy_plan(shut, "disarmed", "night", False) == ([], ["bedroom", "garden"])
    assert E.privacy_plan(shut, "disarmed", "disarmed", False, switched=True) == ([], ["bedroom", "garden"])
    # ...but those closed by hand stay closed at a disarm, and at a restart while disarmed; armed, a restart opens them
    assert E.privacy_plan(shut, "away", "disarmed", False) == ([], [])
    assert E.privacy_plan(shut, "disarmed", "disarmed", False, unknown=False) == ([], [])
    assert E.privacy_plan(shut, "away", "away", False, unknown=False) == ([], ["bedroom", "garden"])
    # a state not known: set as wanted, or left alone at a restart
    assert E.privacy_plan([("living", armed, None)], "away", "disarmed", True) == (["living"], [])
    assert E.privacy_plan([("living", armed, None)], "disarmed", "disarmed", True, unknown=False) == ([], [])
