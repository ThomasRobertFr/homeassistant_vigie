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
