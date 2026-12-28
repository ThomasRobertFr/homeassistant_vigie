"""The panel's pushed live images: `LiveHub`, the listeners of `vigie_alarm/live/subscribe`."""

import vigie_core as E


def test_notify_reaches_every_listener_until_removed():
    hub, got_a, got_b = E.LiveHub(), [], []
    remove_a = hub.add(lambda *a: got_a.append(a))
    hub.add(lambda *a: got_b.append(a))
    hub.notify("living", "hd", 12.5)
    assert got_a == got_b == [("living", "hd", 12.5)]
    remove_a()
    remove_a()  # twice: nothing (the websocket may unsubscribe and close)
    hub.notify("kitchen", "direct", 13.0)
    assert got_a == [("living", "hd", 12.5)] and got_b[-1] == ("kitchen", "direct", 13.0)
    assert len(hub) == 1


def test_a_failing_listener_does_not_stop_the_others(caplog):
    hub, got = E.LiveHub(), []

    def broken(*_):
        raise RuntimeError("closed")

    hub.add(broken)
    hub.add(lambda *a: got.append(a))
    hub.notify("living", "direct", 1.0)
    assert got == [("living", "direct", 1.0)]
    assert "live image listener failed" in caplog.text


def test_a_listener_removed_during_notify_is_skipped():
    hub, got = E.LiveHub(), []
    removers = []
    removers.append(hub.add(lambda *a: removers[1]()))  # the first one removes the second
    removers.append(hub.add(lambda *a: got.append(a)))
    hub.notify("living", "direct", 1.0)
    assert got == [] and len(hub) == 1


# ---- camera.live: the entity whose live video the panel plays

def _cam(**camera):
    import yaml
    raw = yaml.safe_load("""
access: [{name: Alice, type: resident, code: "1234"}]
language: en
notify: {targets: [notify.mobile_app_phone]}
tts: {entity: tts.test}
entry: {zone: living}
zones:
  living: {contacts: [{entity: binary_sensor.door, name: Door, main: true}], sirens: [switch.siren_1_alarm],
           speakers: [{entity: media_player.living, volume: 0.5}], camera: {image: camera.living}}
gemini: {api_key: KEY, strong: [gemini-4-carbon]}
""")
    raw["zones"]["living"]["camera"].update(camera)
    return E.parse_config(raw).cameras["living"]


def test_live_is_the_captures_unless_set():
    cam = _cam()
    assert cam.live == "captures" and E.live_stream(cam.live, cam.image, cam.hd) is None


def test_live_names_the_entity_it_plays():
    cam = _cam(hd="camera.living_hd", live="image")
    assert E.live_stream(cam.live, cam.image, cam.hd) == "camera.living"
    cam = _cam(hd="camera.living_hd", live="hd")
    assert E.live_stream(cam.live, cam.image, cam.hd) == "camera.living_hd"


def test_live_hd_without_an_hd_entity_is_the_captures_not_an_error():
    cam = _cam(live="hd")  # display only: never a reason to refuse the configuration (no alarm)
    assert E.live_stream(cam.live, cam.image, cam.hd) is None


def test_live_refuses_an_unknown_value():
    import pytest
    from vigie_core.config import ConfigError
    for value in ("video", True, 3):
        with pytest.raises(ConfigError):
            _cam(live=value)
