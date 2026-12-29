"""The panel's answers built from plain data, without Home Assistant: vigie_alarm/state (`panel_state`) and vigie_alarm/config
(`config_result`). panel.py gives them Home Assistant's entity states and Vigie's running parts; the UI demo
(tools/vigie_ui) gives them its generated week's, so it shows what Vigie would.

An entity's state, as `state_of(entity)` gives it: {entity, state, since, name}, {entity, state: "missing"} when
Home Assistant doesn't have it, None for no entity.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from . import document
from .config import guessed_entry_zone
from .doors import contact_kind
from .live import live_stream
from .samples import sample_kinds
from .schema import leaves, nodes, schema_json
from .service_options import message_speakers
from .sessions import SessionManager, is_footage, is_recording, recent_incidents

StateOf = Callable[[Optional[str]], Optional[dict]]
BROWSE_HISTORY = 3000  # events sent for a camera whose past the panel is browsing (◀ ▶)
_MISSING = object()


def history_window(events, doors, areas, count: int, cutoff: float, until: Optional[float] = None) -> list[dict]:
    """The last `count` camera events, door events and area events (core/area.py) together (◀ ▶ from
    the live image: the same kinds before the timeline's start as on it), plus every one between `cutoff`
    and `until` (the timeline; `until` None: up to now), or whose clip still runs at `cutoff`."""
    both = sorted([*events, *doors, *areas], key=lambda e: e.get("t", 0))  # stable: a recording stays after the events that followed it
    hi = float("inf") if until is None else until
    first = max(0, len(both) - count) if count > 0 else len(both)
    return [e for i, e in enumerate(both)
            if i >= first or e.get("t", 0) <= hi and cutoff <= max(e.get("t", 0), (e.get("clip") or [0, 0])[1])]


def footage_clips(events, cutoff: float, until: Optional[float] = None) -> list[dict]:
    """The clips kept as footage only (`recordings.events: false`) that run between `cutoff` and `until`: {clip, video}."""
    hi = float("inf") if until is None else until
    return [{"clip": e["clip"], "video": e["video"]} for e in events
            if is_footage(e) and e.get("clip") and e.get("video") and e["clip"][0] <= hi and e["clip"][1] >= cutoff]


def zone_sensors(cfg: Any, state_of: StateOf, zone: str) -> list[dict]:
    """A zone's presence sensors for its card: {entity, kind, check, name, state…}; their pulses come from the
    recorder (the page asks history for its window)."""
    return [{"kind": s.kind, "check": s.check, **(state_of(s.entity) or {})} for s in cfg.zones[zone].sensors]


def zone_detectors(cfg: Any, state_of: StateOf, zone: str) -> list[dict]:
    """A zone's smoke, leak… detectors for its card: {hazard, name (as configured), entity, state, since}."""
    return [{**(state_of(d.entity) or {}), "hazard": d.hazard, "name": d.name} for d in cfg.zones[zone].detectors]


def check_state(cfg: Any, state_of: StateOf, zone: str) -> Optional[dict]:
    """The state of the zone's sensors that start its camera's check: one that is on, else the first; None
    without any (the page: what the camera watches)."""
    states = [state_of(s.entity) for s in cfg.zones[zone].sensors if s.check]
    return next((x for x in states if x and x.get("state") == "on"), states[0] if states else None)


def zone_sirens(cfg: Any, state_of: StateOf, zone: str) -> list[dict]:
    """A zone's sirens for its card: {key (None for a speaker), kind, entity, state, since…}, in file order
    (the ones with an entity of their own first, then the speakers playing the alarm sound)."""
    z = cfg.zones[zone]
    return [*({"key": k, "kind": cfg.sirens[k].kind, **(state_of(cfg.sirens[k].entity) or {})} for k in z.sirens),
            *({"key": None, "kind": "speaker", **(state_of(e) or {})} for e in z.sound_speakers)]


def session_detail(sessions: SessionManager, sid: Optional[str]) -> Optional[dict]:
    """The journal's open session: its events (the cameras' own recordings are session events for the incident
    report only: the journal and its band keep them on the camera's timeline), or the system journal's."""
    if sid == "system":
        return {"id": "system", "events": list(sessions.system_events)}
    if sid and (sess := sessions.get_session(sid)) is not None:
        return {"id": sess["id"], "events": [e for e in sess.get("events", ()) if not is_recording(e)]}
    return None


def privacy_state(priv: Any, state_of: StateOf, private_rooms: Any) -> dict:
    """A camera's privacy for the panel: its switch's state ("on": private). A camera Vigie keeps private itself
    (`logical`): Vigie's own state, known even before its switch entity is there."""
    st = dict(state_of(priv.switch) or {})
    if priv.logical:
        st.update(entity=priv.switch, state="on" if priv.key in private_rooms else "off")
    return st


def panel_state(cfg: Any, state_of: StateOf, area_of: Callable[[str], Any], sessions: SessionManager, run: dict,
                msg: dict, now: float) -> dict:
    """vigie_alarm/state's answer. `msg`: the request (history, browse, hours, since, until, session_id). `run`: Vigie's
    running parts:
    - engine (its snapshot), test_mode {on, noise}, house_privacy, private_rooms (the cameras Vigie keeps private
      itself that are private now), quiet {mode, until}, drill, hazards, summary, alarm
      ({state, since, delay, bypassed_sensors, changed_by} or None), person (the household), last_check, capture,
      llm_stats, uploads, storage, drive (bool), wa_stats (None: WhatsApp off), siren_tests (by siren entity);
    - per camera: images {room: its requests now}, presence (the rooms with a presence entity), captures
      {room: bands}, timelines {room: (camera events, door events, area events)}, frigate {room: {instance, camera}}
      (the cameras whose Frigate footage is found; absent: none), footage_failing {room: since when Frigate hasn't
      answered for its footage}; frigates: the rooms whose still images are Frigate's;
    - internet {address: {state, since}}: Vigie's own pings of `internet`'s addresses."""
    hours = msg.get("hours") or cfg.panel.timeline_hours
    cutoff = msg["since"] if msg.get("since") is not None else now - hours * 3600
    count, browse = msg.get("history", 25), msg.get("browse") or ()
    privacy = {c.key: c for c in cfg.privacy}

    def timeline(room: str) -> list[dict]:
        events, doors, areas = run["timelines"].get(room, ((), (), ()))
        return history_window([e for e in events if not is_footage(e)], doors, areas, max(count, BROWSE_HISTORY if room in browse else 0), cutoff,
                              msg.get("until"))

    def link(ping: Optional[str]) -> Optional[dict]:
        """What an internet ping says: a binary_sensor's state, or Vigie's own ping of the address."""
        if not ping:
            return None
        return state_of(ping) if ping.startswith("binary_sensor.") else run.get("internet", {}).get(ping)

    def detecting(room: str) -> bool:
        """A smoke, leak… detector of the zone is on now."""
        return any((state_of(d.entity) or {}).get("state") == "on" for d in cfg.zones[room].detectors)

    cameras = []
    for room, cam in cfg.cameras.items():
        priv = privacy.get(room)
        cameras.append({
            "room": room,
            "image": cam.image,
            "hd": cam.hd, "night": cam.night, "capture": cam.capture, "alarm": cam.alarm,
            # camera.live: the entity whose live video its live view plays (www/js/stream.js), None: Vigie's images
            # (its `image` failing: its video may be frozen too)
            "live": None if (live := cam.live or ("image" if room in run.get("frigates", ()) else "captures")) == "image" and run["images"].get(room, {}).get("failing") else live_stream(live, cam.image, cam.hd),
            "frigate": run.get("frigate", {}).get(room),  # {instance, camera}: its Frigate footage (core/frigate.py)
            "recorded": cam.frigate is not None,  # Frigate should record it, found or not
            "clips": cam.recordings is not None,  # it uploads its own clips: its recording events' `clip` say when, and `footage`
            "footage": footage_clips(run["timelines"].get(room, ((),))[0], cutoff, msg.get("until")),  # its clips that are no event
            "footage_failing": run.get("footage_failing", {}).get(room),  # since when Frigate hasn't answered (None: it does)
            # what the panel needs to tell a slow camera from one not answering (live.js)
            "timing": {"every": run["images"].get(room, {}).get("every") or cfg.capture_pace(room)[0], "direct": cam.direct_timeout, "hd": cam.hd_timeout, "separate": room in run.get("frigates", ()) if cam.separate_queues is None else cam.separate_queues},
            "images": run["images"].get(room, {}),  # requests now (failures in a row, backoff, last error), latest image; `captured`: live images pushed, never asked
            # up or down, since when: its `ping` entity's, else Vigie's own (None: not pinged, or not known yet)
            "ping": state_of(cam.ping) if cam.ping else ping if (ping := run.get("pings", {}).get(room, {})).get("state") else None,
            "pinged": room in run.get("pings", {}),  # by Vigie: its times are measured
            "signal": state_of(cam.signal),
            "person": check_state(cfg, state_of, room),
            "sensors": zone_sensors(cfg, state_of, room),
            "presence": state_of(f"binary_sensor.vigie_presence_{room}") if room in run["presence"] else None,
            "history": timeline(room),
            "privacy": None if priv is None else privacy_state(priv, state_of, run["private_rooms"]),
            "garden": room == cfg.garden.zone,
            "captures": run["captures"].get(room, []),  # the stretches of capture images on disk: bands on the timeline
            "sirens": zone_sirens(cfg, state_of, room),
            "detecting": detecting(room), "detectors": zone_detectors(cfg, state_of, room),
        })
    # the zones without a camera: a card with their doors, sirens and timeline (doors, area events), no picture
    zones = [{"room": key, "sirens": zone_sirens(cfg, state_of, key), "sensors": zone_sensors(cfg, state_of, key),
              "history": timeline(key), "detecting": detecting(key), "detectors": zone_detectors(cfg, state_of, key)}
             for key, z in cfg.zones.items() if z.camera is None]
    contacts = [{**(state_of(e) or {}), "label": label, "kind": contact_kind(label), "main": e in cfg.main_doors, "area": area_of(e)}
                for e, label in [*cfg.main_doors.items(), *cfg.other_contacts.items()]]
    wa = run.get("wa_stats")
    return {
        "engine": run["engine"],
        "test_mode": run["test_mode"],
        "house_privacy": run["house_privacy"],
        "quiet": run["quiet"],
        "drill": run["drill"],
        "hazards": run["hazards"],  # the fires, leaks… on now (core/hazards.py now)
        "summary": run["summary"],
        "recent": recent_incidents(sessions.active, now),  # the orange glow: incidents of the last 5 min
        "alarm": run["alarm"],
        "person": run["person"],  # header
        "internet": link(cfg.internet.main),
        "online": link(cfg.internet.other),  # by any link, with a second one
        "internet_status": state_of(cfg.internet.status) if cfg.internet.status else None,  # its text, shown as it is
        "cameras": cameras,
        "zones": zones,
        # every zone, in the configuration's order (the cards'): its heading, and its sounds for the Tests tab
        "zone_info": [{"key": k, "name": z.name, "icon": z.icon, "outdoors": k == cfg.garden.zone, "hide_empty": z.hide_empty, "chimes": list(z.sirens),
                       "say": cfg.speaker_key(k) == k and bool(cfg.speakers_of(k)), "alarm": bool(z.sound_speakers)}
                      for k, z in cfg.zones.items()],
        "contacts": contacts,
        "sirens": {k: state_of(s.entity) or {} for k, s in cfg.sirens.items()},
        "last_check": run["last_check"],
        "capture": run["capture"],
        "sessions": sessions.summaries(),
        "system_count": len(sessions.system_events),
        "session_detail": session_detail(sessions, msg.get("session_id")),
        "llm_stats": run["llm_stats"],
        "uploads": run["uploads"],
        "storage": run["storage"],
        "drive": run["drive"],
        "whatsapp": None if not cfg.whatsapp.enabled else {
            **(wa or {}), "test": bool(cfg.whatsapp.test_chat), "visitor": len(cfg.whatsapp.visitor_chats),
            "alert": len(cfg.whatsapp.alert_chats)},
        "tests": {  # what the Tests tab offers
            "messages": cfg.sample_messages(),
            "speakers": message_speakers(cfg),
            "notifications": sample_kinds(cfg.language),
            # each siren's full alarm: its last test {t, result, ok: its last success}
            "sirens": {k: run.get("siren_tests", {}).get(s.entity) for k, s in cfg.sirens.items()},
        },
        "config": {
            "timeline_hours": cfg.panel.timeline_hours,
            "llm": cfg.llm, "drive": bool(cfg.drive.folder), "garden": bool(cfg.garden.zone),
            # the Monitoring tab's Engine card: the settings it names when a stage is idle (no rule, only values)
            "engine": {
                "entry": cfg.alarm.entry, "lock": cfg.person_check.lock,
                "garden": {"level2_after": cfg.garden.level2_after, "alarm_after": cfg.garden.alarm_after,
                           "end_after": cfg.garden.end_after, "check_every": cfg.garden.check_every},
                "sustain": cfg.triggered.sustain, "home_sirens_for": cfg.home_and_night.sirens_for,
                "capture": {"cameras": len(cfg.capture.rooms), "every": cfg.capture.every,
                            "backfill": cfg.drive.backfill},
            },
        },
    }


def config_result(doc: dict, running: bool, status: dict) -> dict:
    """vigie_alarm/config's answer for the configuration document `doc`: the schema, each setting's form value, the
    optional sections present, the settings turned off, what Vigie takes by itself for an unset one (auto), the YAML;
    `status`: the store's (revision, history…)."""
    values = {}
    for n in leaves():
        v = document.get(doc, n.path, _MISSING)
        if v is not _MISSING:
            values[n.path] = document.form_value(n, v)
    present = [n.path for n in nodes() if n.optional and isinstance(document.get(doc, n.path), dict)]
    off = [n.path for n in nodes() if n.nullable and document.get(doc, n.path, _MISSING) is None]
    entry = guessed_entry_zone(doc.get("zones"))
    auto = {"entry.zone": entry} if entry else {}
    return {"schema": schema_json(), "values": values, "present": present, "off": off, "auto": auto, "yaml": document.render(doc),
            "running": running, "status": status}
