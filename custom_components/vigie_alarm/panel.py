"""The Vigie panels: admin-only sidebar pages in an iframe, both www/panel.html (assembled with its
style and scripts, www/panel.css and www/js/*.js, by core/page.py).

"Vigie" is the main page (cameras, journal, situation); "Vigie tools" opens the
same page with `?view=tools` (tabs: setup, settings, monitoring, tests).

The page borrows the frontend's websocket connection
(`window.parent.hassConnection`): it calls `vigie_alarm/state`, Frigate's `frigate/recordings/get` (footage.js), `vigie_alarm/image` (a live image of a camera the capture doesn't take), Home Assistant's own `camera/…`
commands (the live video of a camera with `camera.live`, stream.js) and services,
subscribes to `vigie_alarm/live/subscribe` (each new live image, pushed) and listens to `vigie_alarm_event` bus events. The page is served with `no-store`: editing it only
needs a page reload.

Websocket commands (all admin-only; answered `not_running` while Vigie isn't, but `vigie_alarm/setup` when it can read
the saved configuration):
- `vigie_alarm/state`: everything the page shows. `hours` widens the camera histories to the timeline's
  window; `since` / `until`, a chosen period instead. Its sessions carry their incident spans
  (`core.incident_spans`: alarms, the garden watch, visits).
- `vigie_alarm/live/subscribe`, `vigie_alarm/image` (a camera's live image through Vigie's queue, served from memory
  by `/api/vigie_alarm/image/…` with signed URLs), `vigie_alarm/capture_images` (one camera's capture around a
  moment, for its timeline), `vigie_alarm/frigate_still` (the frame of a camera's Frigate footage at a second,
  fetched from Frigate by `/api/vigie_alarm/frigate/…` with signed URLs; frigate.py), `vigie_alarm/frigate_vod` (the
  HLS playlist of a camera's footage over a span, for the player; hls.js is served beside the page, HLS_URL,
  and so are the dashboard cards, for the page's keypad, CARDS_BESIDE_URL).
- `vigie_alarm/camera_health`: the cameras' health in bins (health.py, core/cam_metrics.py), for the Monitoring tab's
  Camera health card and the camera timelines' health line.
- `vigie_alarm/llm_calls` (the call log, on demand), `vigie_alarm/events` (the last public events, on demand), `vigie_alarm/set_flag`, `vigie_alarm/set_quiet` (the
  Settings tab's modes; both answer Vigie's own flags). The configuration editor's commands
  are config_panel.py's.
- `vigie_alarm/setup`: the Overview tab (core/setup.py): the configuration's zones and roles with each entity's live
  state, what each part does per mode, and the problems seen now (the saved configuration's while a change
  waits for a restart, or when Vigie isn't running). Never a code, key or chat id. Its zone editor saves
  through vigie_alarm/config_save.

The page follows HA's current theme (same-origin iframe: `applyTheme()` reads the frontend's colours and
font) and embeds its icons, so it works without internet.
"""

from __future__ import annotations

import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import probatio as vol  # HA's voluptuous (it installs probatio under that name too)
from aiohttp import web
from homeassistant.components import frontend, websocket_api
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.components.http.decorators import require_admin
from homeassistant.core import HomeAssistant, callback

from .const import CARDS_BESIDE_URL, DATA_CONFIG, DOMAIN, HLS_URL, PAGE_URL, PANEL_URL, TOOLS_PANEL_URL
from .core.config import MAX_TIMELINE_HOURS
from .core.frigate import still_path, vod_path
from .core.const import VIGIE_ALARM
from .core.page import assemble_page
from .core.panel_state import panel_state
from .core.setup import entities as setup_entities, setup_view
from .core.visit import QUIET_MODES, QUIET_OFF
from .util import contact_area

WWW_DIR = Path(__file__).parent / "www"


class PanelPage(HomeAssistantView):
    """The page itself. No data in it (that comes over the websocket), so no auth."""

    url = PAGE_URL
    name = "vigie_alarm:panel"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        hass = request.app["hass"]
        html = await hass.async_add_executor_job(assemble_page, WWW_DIR)
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})


class LiveImage(HomeAssistantView):
    """A camera's latest image in Vigie's memory (`vigie_alarm/image` signs its URL). `stamp` only makes
    each image's URL unique (browser caching); the image served is that kind's latest. Admins only, as the command: a
    signed URL is its signer's request, so the panel's `<img>` pass without a token."""

    url = "/api/vigie_alarm/image/{room}/{kind}/{stamp}"
    name = "api:vigie:image"
    requires_auth = True

    @require_admin
    async def get(self, request: web.Request, room: str, kind: str, stamp: str) -> web.Response:
        vigie = request.app["hass"].data.get(DOMAIN)
        img = vigie.panel_image_bytes(room, kind) if vigie is not None and kind in ("direct", "hd") else None
        if img is None:
            return web.Response(status=404)
        return web.Response(body=img, content_type="image/jpeg",
                            headers={"Cache-Control": "private, max-age=600"})


class FrigateStill(HomeAssistantView):
    """The frame a camera's Frigate footage has at second `t`: `<t>.jpg`, or `<t>-<height>.jpg` scaled down by Frigate
    (`vigie_alarm/frigate_still` signs its URL; in the path, since a signed URL keeps no query). Frigate's integration
    doesn't proxy this endpoint: Vigie fetches it (frigate.py). Admins only, as LiveImage."""

    url = r"/api/vigie_alarm/frigate/{room}/{t:\d+}-{h:\d+}.jpg"
    extra_urls = [r"/api/vigie_alarm/frigate/{room}/{t:\d+}.jpg"]
    name = "api:vigie:frigate_still"
    requires_auth = True

    @require_admin
    async def get(self, request: web.Request, room: str, t: str, h: str = "") -> web.Response:
        vigie = request.app["hass"].data.get(DOMAIN)
        ref = vigie.frigate_ref(room) if vigie is not None else None
        if vigie is None or ref is None or not t.isdigit() or (h and not h.isdigit()):
            return web.Response(status=404)
        img = await vigie.frigate_get(ref, still_path(ref.camera, int(t), int(h) if h else None))
        if img is None:
            return web.Response(status=404)
        return web.Response(body=img, content_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


class HlsScript(HomeAssistantView):
    """hls.js (www/vendor/, its licence beside it), for the footage player: loaded by the page only when a video plays,
    from beside the page (no auth: a public library)."""

    url = HLS_URL
    name = "vigie:hls"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        body = await request.app["hass"].async_add_executor_job((WWW_DIR / "vendor" / "hls.light.min.js").read_bytes)
        return web.Response(body=body, content_type="text/javascript", headers={"Cache-Control": "public, max-age=86400"})


class CardsScript(HomeAssistantView):
    """The dashboard cards' script (cards/), beside the page: the page's keypad is theirs (www/js/alarm.js). No data in it."""

    url = CARDS_BESIDE_URL
    name = "vigie:cards"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        path = Path(__file__).parent / "cards" / "vigie-alarm-cards.js"
        body = await request.app["hass"].async_add_executor_job(path.read_bytes)
        return web.Response(body=body, content_type="text/javascript", headers={"Cache-Control": "no-cache"})


def async_setup_panel(hass: HomeAssistant) -> None:
    hass.http.register_view(PanelPage())
    hass.http.register_view(HlsScript())
    hass.http.register_view(CardsScript())
    hass.http.register_view(LiveImage())
    hass.http.register_view(FrigateStill())
    frontend.async_register_built_in_panel(
        hass,
        component_name="iframe",
        sidebar_title="Vigie",
        sidebar_icon="mdi:shield-home-outline",
        frontend_url_path=PANEL_URL,
        config={"url": PAGE_URL},
        require_admin=True,
        update=True,
    )
    frontend.async_register_built_in_panel(
        hass,
        component_name="iframe",
        sidebar_title="Vigie tools",
        sidebar_icon="mdi:shield-search",
        frontend_url_path=TOOLS_PANEL_URL,
        config={"url": f"{PAGE_URL}?view=tools"},
        require_admin=True,
        update=True,
    )
    websocket_api.async_register_command(hass, ws_state)
    websocket_api.async_register_command(hass, ws_llm_calls)
    websocket_api.async_register_command(hass, ws_events)
    websocket_api.async_register_command(hass, ws_capture_images)
    websocket_api.async_register_command(hass, ws_camera_health)
    websocket_api.async_register_command(hass, ws_image)
    websocket_api.async_register_command(hass, ws_frigate_still)
    websocket_api.async_register_command(hass, ws_frigate_vod)
    websocket_api.async_register_command(hass, ws_live_subscribe)
    websocket_api.async_register_command(hass, ws_set_flag)
    websocket_api.async_register_command(hass, ws_set_quiet)
    websocket_api.async_register_command(hass, ws_setup)


NOT_RUNNING = "Vigie isn't running: the alarm is off. Vigie tools › Settings says why if its configuration was refused"


def _running(hass: HomeAssistant, connection, msg: dict[str, Any]) -> Any:
    """Vigie, or None when it isn't running (a refused configuration, a start going on): the command is then answered
    `not_running`, which the page shows as the alarm being off."""
    vigie = hass.data.get(DOMAIN)
    if vigie is None:
        connection.send_error(msg["id"], "not_running", NOT_RUNNING)
    return vigie


def _state(hass: HomeAssistant, entity: str | None) -> dict | None:
    if not entity:
        return None
    st = hass.states.get(entity)
    if st is None:
        return {"entity": entity, "state": "missing"}
    return {"entity": entity, "state": st.state, "since": st.last_changed.timestamp(),
            "name": st.attributes.get("friendly_name", entity)}


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/state",
                                  vol.Optional("history", default=25): int,
                                  vol.Optional("browse", default=[]): [str],  # cameras whose past is browsed
                                  vol.Optional("hours"): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=MAX_TIMELINE_HOURS)),
                                  # the panel's period mode: every event since this time (overrides `hours`);
                                  # bounded by what is kept (retention.keep: 45 days)
                                  vol.Optional("since"): vol.Coerce(float),
                                  vol.Optional("until"): vol.Coerce(float),  # and up to this time (absent: now)
                                  vol.Optional("session_id"): vol.Any(None, str)})
@callback
def ws_state(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    if (vigie := _running(hass, connection, msg)) is None:
        return
    cfg = vigie.cfg
    alarm = hass.states.get(VIGIE_ALARM)
    run = {
        "engine": vigie.engine.snapshot(),
        "sounds_on": vigie.sounds_on,
        "camera_loud": vigie.sirens.loud,
        "house_privacy": vigie.house_privacy,
        "private_rooms": set(vigie.private_rooms),
        "quiet": {"mode": vigie.quiet.mode, "until": vigie.quiet.until},
        "drill": vigie.drill_state(),
        "hazards": vigie.hazards.now(),
        "summary": vigie.last_summary,
        "alarm": None if alarm is None else {
            "state": alarm.state, "since": alarm.last_changed.timestamp(),
            "delay": alarm.attributes.get("delay"),
            "bypassed_sensors": alarm.attributes.get("bypassed_sensors"),
            "changed_by": alarm.attributes.get("changed_by"),
        },
        "person": vigie.household_state(),
        "last_check": vigie.last_check,
        "capture": vigie.capture_state(),
        "llm_stats": vigie.llm_stats,
        "uploads": vigie.uploads,
        "storage": vigie.storage_stats,
        "drive": vigie.drive is not None,
        "wa_stats": vigie.wa_stats,
        "siren_tests": vigie.siren_tests,
        "images": {room: vigie.camera_summary(room) for room in cfg.cameras},
        "presence": set(vigie.presence),
        "captures": {room: vigie.captures_of(room) for room in cfg.cameras},
        "frigate": vigie.frigate_refs(),
        "footage_failing": vigie.footage_failing(),
        "pings": vigie.camera_pings(),
        "timelines": {room: (vigie.history.get(room, ()), vigie.door_events.get(room, ()), vigie.area_events.get(room, ()))
                      for room in {*cfg.cameras, *cfg.zones}},
    }
    connection.send_result(msg["id"], panel_state(cfg, lambda e: _state(hass, e), lambda e: contact_area(hass, cfg, e),
                                                  vigie.sessions, run, msg, time.time()))


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/llm_calls",
                                  vol.Optional("ids"): [str],
                                  vol.Optional("limit", default=60): int})
@callback
def ws_llm_calls(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """The Gemini call log (newest last): all, or the calls of one timeline event (`ids`), with
    their prompts. Separate from vigie_alarm/state, which the panel polls every 3 s."""
    if (vigie := _running(hass, connection, msg)) is None:
        return
    calls = list(vigie.llm_calls)
    if "ids" in msg:
        wanted = set(msg["ids"])
        calls = [c for c in calls if c.get("id") in wanted]
    else:
        calls = calls[-msg["limit"]:]
    prompts = {c["prompt"]: vigie.prompts.get(c["prompt"], "") for c in calls if c.get("prompt")}
    connection.send_result(msg["id"], {"calls": calls, "prompts": prompts})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/events", vol.Optional("limit", default=100): int})
@callback
def ws_events(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """The last public events (bus.py, core/events.py), newest last, each stamped `t`."""
    if (vigie := _running(hass, connection, msg)) is None:
        return
    recent = list(vigie.events_feed.recent)
    connection.send_result(msg["id"], {"events": recent[-msg["limit"]:]})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/capture_images",
                                  vol.Required("room"): str,
                                  vol.Required("at"): vol.Coerce(float)})
@callback
def ws_capture_images(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """One camera's capture images around a moment (from the in-memory index, no disk access), by time:
    the panel browses them from a band on that camera's timeline, and asks again past either end."""
    if (vigie := _running(hass, connection, msg)) is None:
        return
    if msg["room"] not in vigie.cfg.cameras:
        connection.send_error(msg["id"], "unknown_camera", msg["room"])
        return
    connection.send_result(msg["id"], vigie.capture_images(msg["room"], msg["at"]))


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/camera_health",
                                  vol.Required("since"): vol.Coerce(float),
                                  vol.Required("until"): vol.Coerce(float),
                                  vol.Required("step"): vol.Coerce(int)})
@websocket_api.async_response
async def ws_camera_health(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """The cameras' health over [since, until) in bins of `step` s (a multiple of 60, at most MAX_BINS bins):
    core.cam_metrics.read_health's answer."""
    if (vigie := _running(hass, connection, msg)) is None:
        return
    try:
        res = await vigie.camera_health(msg["since"], msg["until"], msg["step"])
    except ValueError as err:
        connection.send_error(msg["id"], "invalid_format", str(err))
        return
    connection.send_result(msg["id"], res)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/image", vol.Required("room"): str,
                                  vol.Optional("want", default="sd"): vol.In(("sd", "hd"))})
@websocket_api.async_response
async def ws_image(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """A camera's live image for the panel, through Vigie's queue (`Vigie.panel_image`): {kind, t,
    url} (a signed URL of `LiveImage`), or None when there is none. Asked only for a camera the capture
    doesn't take and that isn't private (the others' images are pushed, or there are none). "sd": a card;
    "hd": the camera opened in the viewer (an HD frame, asked again as soon as the previous one is shown)."""
    if (vigie := _running(hass, connection, msg)) is None:
        return
    room = msg["room"]
    if room not in vigie.cfg.cameras:
        connection.send_error(msg["id"], "unknown_camera", f"no camera {room}")
        return
    got = await vigie.panel_image(room, msg["want"])
    if got is None:
        connection.send_result(msg["id"], None)
        return
    kind, t = got
    connection.send_result(msg["id"], {"kind": kind, "t": t, "url": _live_url(hass, connection, room, kind, t)})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/frigate_still", vol.Required("room"): str,
                                  vol.Required("t"): vol.Coerce(float), vol.Optional("height"): int})
@callback
def ws_frigate_still(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """The URL of a camera's Frigate frame at second `t` (`FrigateStill`, signed for 10 min), or None when the
    camera has no Frigate footage."""
    if (vigie := _running(hass, connection, msg)) is None:
        return
    room = msg["room"]
    if vigie.frigate_ref(room) is None:
        connection.send_result(msg["id"], None)
        return
    path = f"/api/vigie_alarm/frigate/{room}/{int(msg['t'])}" + (f"-{msg['height']}" if msg.get("height") else "") + ".jpg"
    connection.send_result(msg["id"], {"url": async_sign_path(hass, path, timedelta(minutes=10),
                                                              refresh_token_id=connection.refresh_token_id)})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/frigate_vod", vol.Required("room"): str,
                                  vol.Required("start"): vol.Coerce(float), vol.Required("end"): vol.Coerce(float)})
@callback
def ws_frigate_vod(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """The HLS playlist of a camera's Frigate footage from `start` to `end` (s): {url}, Frigate's integration's
    proxy (the page sends its own token with each request), or None when the camera has no Frigate footage."""
    if (vigie := _running(hass, connection, msg)) is None:
        return
    ref = vigie.frigate_ref(msg["room"])
    if ref is None or msg["end"] <= msg["start"]:
        connection.send_result(msg["id"], None)
        return
    connection.send_result(msg["id"], {"url": f"/api/frigate/{ref.instance}/{vod_path(ref.camera, msg['start'], msg['end'])}"})


def _live_url(hass: HomeAssistant, connection, room: str, kind: str, t: float) -> str:
    """A live image's URL (`LiveImage`), signed for 10 min with the panel's own token."""
    return async_sign_path(hass, f"/api/vigie_alarm/image/{room}/{kind}/{int(t * 1000)}", timedelta(minutes=10),
                           refresh_token_id=connection.refresh_token_id)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/live/subscribe"})
@callback
def ws_live_subscribe(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """Every new live image, pushed as it is kept (`Vigie.live`, from `_fetch_now`): {room, kind, t, url}.
    First, each camera's images in memory up to LIVE_MAX_AGE old. A camera the capture takes (vigie_alarm/state's
    `images.captured`) gets nothing else: the panel never asks for it, and dims it when its pushes stop."""
    if (vigie := _running(hass, connection, msg)) is None:
        return
    msg_id = msg["id"]

    @callback
    def _send(room: str, kind: str, t: float) -> None:
        connection.send_message(websocket_api.event_message(msg_id, {
            "room": room, "kind": kind, "t": t, "url": _live_url(hass, connection, room, kind, t)}))

    connection.subscriptions[msg_id] = vigie.live.add(_send)
    connection.send_result(msg_id)
    for room in vigie.cfg.cameras:
        for kind, t in vigie.live_newest(room):
            _send(room, kind, t)


def _settings_result(vigie) -> dict:
    return {"sounds_on": vigie.sounds_on, "camera_loud": vigie.sirens.loud,
            "quiet": {"mode": vigie.quiet.mode, "until": vigie.quiet.until}}


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/set_flag",
                                  vol.Required("flag"): vol.In(["sounds", "camera_loud"]),
                                  vol.Required("on"): bool})
@websocket_api.async_response
async def ws_set_flag(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """Sounds (the sirens really sound) and the camera alarm sound (loud or quiet): Vigie's own settings, kept in
    its Store."""
    if (vigie := _running(hass, connection, msg)) is None:
        return
    if msg["flag"] == "sounds":
        await vigie.switch_sounds(msg["on"])
    elif msg["flag"] == "camera_loud":
        if vigie.sirens.loud != msg["on"]:
            vigie.sirens.loud = msg["on"]  # from the next play (a refresh, the next alarm)
            vigie._save(1)
            await vigie._log(f"🔊 camera alarm sound: {'loud' if msg['on'] else 'quiet'} ({vigie.sirens.sound_url()})",
                             detail=False)
            vigie.refresh()
    connection.send_result(msg["id"], _settings_result(vigie))


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/set_quiet", vol.Required("mode"): vol.In(QUIET_MODES),
                                  vol.Optional("minutes"): vol.All(int, vol.Range(5, 1440))})
@websocket_api.async_response
async def ws_set_quiet(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """Off, the silent alarm or a visit; `minutes`: it ends by itself then (the panel's 1 / 2 / 3 h)."""
    if (vigie := _running(hass, connection, msg)) is None:
        return
    on = msg["mode"] != QUIET_OFF
    until = time.time() + msg["minutes"] * 60 if on and msg.get("minutes") else None
    if not await vigie.set_quiet(msg["mode"], until=until, source=vigie.cfg.t("journal.source_panel")):
        connection.send_error(msg["id"], "not_armed", "The alarm is disarmed, or was set off with people home: no visit")
        return
    connection.send_result(msg["id"], _settings_result(vigie))


def overview(hass: HomeAssistant, cfg: Any, vigie: Any) -> tuple[dict, dict]:
    """The Setup view of `cfg` (core/setup.py) and the entity states it was made from. `vigie`: the one running, or None."""
    states = {}
    for e in setup_entities(cfg):
        st = _state(hass, e)
        if st and st["state"] != "missing":
            states[e] = {k: v for k, v in st.items() if k != "entity"}
    runtime = {} if vigie is None else {"sounds_on": vigie.sounds_on, "quiet": vigie.quiet.mode,
                                        "loaded_at": vigie.loaded_at, "now": time.time(),
                                        "sensors": vigie.sensor_looks(), "siren_tests": vigie.siren_tests,
                                        "pings": vigie.camera_pings(), "ping_failing": vigie.ping_failing, "wa_chats": vigie.wa_stats.get("chats"),
                                        "frigate": vigie.frigate_issues(cfg)}
    return setup_view(cfg, states, runtime), states


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/setup"})
@websocket_api.async_response
async def ws_setup(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """The Setup view (core/setup.py): the configuration's zones and roles with every entity's live state, what each
    does per mode, and the problems seen now. While a saved change isn't applied, or when Vigie isn't
    running, the saved configuration's (`saved`: its revision), the one Vigie runs once it is applied."""
    vigie, store = hass.data.get(DOMAIN), hass.data.get(DATA_CONFIG)
    cfg, saved = (vigie.cfg if vigie is not None else None), None
    if store is not None and store.revision and (vigie is None or store.pending):
        parsed = await store.async_saved_config()
        if parsed is not None:
            cfg, saved = parsed, store.revision
    if cfg is None:
        connection.send_error(msg["id"], "not_running", "Vigie isn't running: the alarm is off. It refuses its saved "
                                                        "configuration: fix it in Settings")
        return
    view, _states = overview(hass, cfg, vigie)
    connection.send_result(msg["id"], {**view, "saved": saved})
