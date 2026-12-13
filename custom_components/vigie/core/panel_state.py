"""The panel's answers built from plain data, without Home Assistant: vigie/state (`panel_state`) and vigie/config
(`config_result`). panel.py gives them Home Assistant's entity states and Vigie's running parts; the UI demo
(tools/vigie_ui) gives them its generated week's, so it shows what Vigie would.

An entity's state, as `state_of(entity)` gives it: {entity, state, since, name}, {entity, state: "missing"} when
Home Assistant doesn't have it, None for no entity.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

from . import document
from .samples import sample_kinds
from .schema import leaves, nodes, schema_json
from .service_options import message_speakers
from .sessions import SessionManager, is_recording, recent_incidents

StateOf = Callable[[Optional[str]], Optional[dict]]
BROWSE_HISTORY = 3000  # events sent for a camera whose past the panel is browsing (◀ ▶)
_MISSING = object()


def history_window(events, doors, areas, count: int, cutoff: float, until: Optional[float] = None) -> list[dict]:
    """The last `count` camera events, door events and area events (core/area.py) together (◀ ▶ from
    the live image: the same kinds before the timeline's start as on it), plus every one between `cutoff`
    and `until` (the timeline; `until` None: up to now)."""
    both = sorted([*events, *doors, *areas], key=lambda e: e.get("t", 0))  # stable: a recording stays after the events that followed it
    hi = float("inf") if until is None else until
    first = max(0, len(both) - count) if count > 0 else len(both)
    return [e for i, e in enumerate(both) if i >= first or cutoff <= e.get("t", 0) <= hi]


def zone_sensors(cfg: Any, state_of: StateOf, zone: str) -> list[dict]:
    """A zone's presence sensors for its card: {entity, kind, check, name, state…}; their pulses come from the
    recorder (the page asks history for its window)."""
    return [{"kind": s.kind, "check": s.check, **(state_of(s.entity) or {})} for s in cfg.zones[zone].sensors]


def check_state(cfg: Any, state_of: StateOf, zone: str) -> Optional[dict]:
    """The state of the zone's sensors that start its camera's check: one that is on, else the first; None
    without any (the page: "detecting", and what the camera watches)."""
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


def panel_state(cfg: Any, state_of: StateOf, area_of: Callable[[str], Any], sessions: SessionManager, run: dict,
                msg: dict, now: float) -> dict:
    """vigie/state's answer. `msg`: the request (history, browse, hours, since, until, session_id). `run`: Vigie's
    running parts:
    - engine (its snapshot), sounds_on, camera_loud, house_privacy, quiet {mode, until}, drill, summary, alarm
      ({state, since, delay, bypassed_sensors, changed_by} or None), person (the household), last_check, capture,
      llm_stats, uploads, storage, drive (bool), wa_stats (None: WhatsApp off);
    - per camera: images {room: request stats}, presence (the rooms with a presence entity), captures
      {room: bands}, timelines {room: (camera events, door events, area events)}."""
    hours = msg.get("hours") or cfg.panel.timeline_hours
    cutoff = msg["since"] if msg.get("since") is not None else now - hours * 3600
    count, browse = msg.get("history", 25), msg.get("browse") or ()
    privacy = {c.key: c for c in cfg.privacy}

    def timeline(room: str) -> list[dict]:
        events, doors, areas = run["timelines"].get(room, ((), (), ()))
        return history_window(events, doors, areas, max(count, BROWSE_HISTORY if room in browse else 0), cutoff,
                              msg.get("until"))

    cameras = []
    for room, cam in cfg.cameras.items():
        priv = privacy.get(room)
        cameras.append({
            "room": room,
            "image": cam.image,
            "hd": cam.hd, "night": cam.night, "capture": cam.capture, "check": cam.check,
            "images": run["images"].get(room, {}),  # request stats, backoff, latest image; `captured`: live images pushed, never asked
            "ping": state_of(cam.ping),
            "person": check_state(cfg, state_of, room),
            "sensors": zone_sensors(cfg, state_of, room),
            "presence": state_of(f"binary_sensor.vigie_presence_{room}") if room in run["presence"] else None,
            "history": timeline(room),
            "privacy": None if priv is None else (state_of(priv.switch) or {}),
            "garden": room == cfg.garden.zone,
            "captures": run["captures"].get(room, []),  # the stretches of capture images on disk: bands on the timeline
            "sirens": zone_sirens(cfg, state_of, room),
        })
    # the zones without a camera: a card with their doors, sirens and timeline (doors, area events), no picture
    zones = [{"room": key, "sirens": zone_sirens(cfg, state_of, key), "sensors": zone_sensors(cfg, state_of, key),
              "history": timeline(key)}
             for key, z in cfg.zones.items() if z.camera is None]
    contacts = [{**(state_of(e) or {}), "label": label, "main": e in cfg.main_doors, "area": area_of(e)}
                for e, label in [*cfg.main_doors.items(), *cfg.other_contacts.items()]]
    wa = run.get("wa_stats")
    return {
        "engine": run["engine"],
        "sounds_on": run["sounds_on"],
        "camera_loud": run["camera_loud"],
        "house_privacy": run["house_privacy"],
        "quiet": run["quiet"],
        "drill": run["drill"],
        "summary": run["summary"],
        "recent": recent_incidents(sessions.active, now),  # the orange glow: incidents of the last 5 min
        "alarm": run["alarm"],
        "person": run["person"],  # header
        "internet": state_of(cfg.tamper.internet_ping),
        "cameras": cameras,
        "zones": zones,
        # every zone, in the configuration's order (the cards'): its heading, and its sounds for the Tests tab
        "zone_info": [{"key": k, "name": z.name, "icon": z.icon, "outdoors": k == cfg.garden.zone, "chimes": list(z.sirens),
                       "say": bool(cfg.speakers_of(k)), "alarm": bool(z.sound_speakers)}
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
            "messages": {k: cfg.message(k, label=next(iter(cfg.main_doors.values()), cfg.t("journal.door_fallback"))) for k in cfg.messages},
            "speakers": message_speakers(cfg),
            "notifications": sample_kinds(cfg.language),
        },
        "config": {
            "timeline_hours": cfg.panel.timeline_hours,
            "llm": cfg.llm, "drive": bool(cfg.drive.folder), "garden": bool(cfg.garden.zone),
            # the Monitoring tab's Engine card: the settings it names when a stage is idle (no rule, only values)
            "engine": {
                "entry": cfg.alarm.entry, "lock": cfg.person_check.lock,
                "garden": {"level2_after": cfg.garden.level2_after, "alarm_after": cfg.garden.alarm_after,
                           "end_after": cfg.garden.end_after, "check_every": cfg.garden.check_every},
                "sustain": cfg.triggered.sustain, "night_sirens_for": cfg.night.sirens_for,
                "capture": {"cameras": len(cfg.capture.rooms), "every": cfg.capture.every,
                            "backfill": cfg.drive.backfill},
            },
        },
    }


def config_result(doc: dict, running: bool, status: dict) -> dict:
    """vigie/config's answer for the configuration document `doc`: the schema, each setting's form value, the
    optional sections present, the settings turned off, the YAML; `status`: the store's (revision, history…)."""
    values = {}
    for n in leaves():
        v = document.get(doc, n.path, _MISSING)
        if v is not _MISSING:
            values[n.path] = document.form_value(n, v)
    present = [n.path for n in nodes() if n.optional and isinstance(document.get(doc, n.path), dict)]
    off = [n.path for n in nodes() if n.nullable and document.get(doc, n.path, _MISSING) is None]
    return {"schema": schema_json(), "values": values, "present": present, "off": off, "yaml": document.render(doc),
            "running": running, "status": status}
