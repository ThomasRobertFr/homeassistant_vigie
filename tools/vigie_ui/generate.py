"""The demo's data: the demo house (house/: Vigie's configuration, its entities, its cameras' pictures) and a week
of it simulated by Vigie's own engine (sim.py), turned into what the panel asks Vigie, built by Vigie's own code:
vigie_alarm/state (core/panel_state.py), vigie_alarm/config, vigie_alarm/setup (core/setup.py). One data set per moment: the end of
the week (""), and the moments the week's script kept ("alarm": the break-in's alarm going off).

    demos = generate()          # {moment: data}, what web/fake_ha.js answers from

Only what Home Assistant's running Vigie alone knows is made up here: request and storage counters, upload and
WhatsApp statistics.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import random
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

import sim
from story import VIGIE  # noqa: F401  (puts Vigie's core on sys.path)

from core import document  # noqa: E402
from core.cam_metrics import DUR_EDGES, PING_EDGES  # noqa: E402
from core.config import parse_config  # noqa: E402
from core.presence import household  # noqa: E402
from core.panel_state import config_result, panel_state, session_detail  # noqa: E402
from core.setup import entities as setup_entities, setup_view  # noqa: E402

HERE = Path(__file__).resolve().parent
HOUSE = HERE / "house"
END = datetime(2026, 12, 12, 21, 37, 49)  # the week's end, local time: a Saturday evening
CLIP_LENGTH = 40  # s: house/footage/<zone>/clip.mp4
SEED = 7  # the week's random choices: another seed, another week with the same script
MOMENTS = {"": "Calm", "alarm": "Alarm"}  # the demo page's picker: the end of the week, the break-in's alarm (18:10)
WA_CHATS = [{"kind": "alert", "id": "…0001@g.us", "name": "Neighbours", "members": 4},
            {"kind": "test", "id": "…0002@c.us", "name": "Thomas", "members": None}]
MEDIA_RE = re.compile(r"^/media/vigie_alarm/(?:capture/[^/]+/([a-z_]+)/|(?:events/[^/]+/)?([a-z_]+?)_\d{8}_)")  # its camera: a zone key


def fake_secret(key: str) -> Any:
    """The configuration's !secret values: made up (each chat its own: Vigie refuses one chat in two roles)."""
    if key.endswith("_chat"):
        return f"{int(hashlib.sha1(key.encode()).hexdigest()[:8], 16)}@g.us"
    if "pin" in key:
        return "4321"
    if "code" in key:
        return "1234"
    return "demo"


def load_house() -> tuple[dict, Any, dict]:
    """(the configuration document, the parsed configuration, entities.yaml)."""
    doc = document.current(document.load((HOUSE / "vigie.yaml").read_text()))  # as the Store loads it
    cfg = parse_config(document.resolve(doc, fake_secret))  # Vigie's own check: a refused configuration stops here
    return doc, cfg, yaml.safe_load((HOUSE / "entities.yaml").read_text())


def pictures() -> dict[str, dict[str, list[str]]]:
    """The cameras' pictures, by camera and hour of the day: {room: {"HH": ["/media/demo/<room>/<file>", …]}}."""
    out: dict[str, dict[str, list[str]]] = {}
    for f in sorted((HOUSE / "pictures").glob("*/*.jpg")):
        out.setdefault(f.parent.name, {}).setdefault(f.name[:2], []).append(f"/media/demo/{f.parent.name}/{f.name}")
    return out


GONE = object()  # a placeholder picture with no camera or time: dropped


def assign_pictures(o: Any, pool: dict, room: str | None = None, t: float | None = None) -> Any:
    """Every placeholder picture the week names (sim.py: /media/vigie_alarm/…) becomes one of its camera's pictures of
    that hour (the enclosing object's `t`, else the path's time), the same placeholder always the same picture."""
    if isinstance(o, str):
        m = MEDIA_RE.match(o)
        if not m:
            return o
        key = m.group(1) or m.group(2)
        r = key if key in pool else room
        st = re.search(r"(\d{8})_(\d{6})", o)
        when = t if t is not None else (datetime.strptime("".join(st.groups()), "%Y%m%d%H%M%S").timestamp() if st else None)
        if r not in pool or when is None:
            return GONE
        choices = pool[r][f"{datetime.fromtimestamp(when).hour:02d}"]
        return choices[int(hashlib.sha1(o.encode()).hexdigest(), 16) % len(choices)]
    if isinstance(o, dict):
        r = o.get("room") if o.get("room") in pool else room
        tt = o.get("t") if isinstance(o.get("t"), (int, float)) else t
        return {k: None if x is GONE else x for k, x in ((k, assign_pictures(v, pool, r, tt)) for k, v in o.items())}
    if isinstance(o, list):
        return [x for x in (assign_pictures(v, pool, room, t) for v in o) if x is not GONE]
    return o


# ---------------------------------------------------------------------- the entities
def registries(cfg: Any, ents: dict, week: sim.Week) -> dict:
    """Home Assistant's states and registries as the panel reads them, each entity as the week left it at its
    moment (doors and windows, camera pings, sirens, the residents, the motion sensors, the alarm)."""
    now, start = week.end, week.start
    iso = lambda t: datetime.fromtimestamp(t).astimezone().isoformat()  # noqa: E731
    over: dict[str, tuple[str, float]] = dict(week.contacts)
    over |= {cfg.cameras[r].ping: v for r, v in week.pings.items() if cfg.cameras[r].ping}
    on, since = week.sirens
    over |= {s.entity: ("on" if on else "off", since) for s in cfg.sirens.values() if s.entity}
    for e, rows in week.motion.items():
        if rows:
            over[e] = (rows[-1]["s"], rows[-1]["lu"])
    for e in cfg.resident_entities:
        over[e] = (week.engine.get("person") or "home", start)
    over["alarm_control_panel.vigie"] = (week.alarm["state"], week.alarm["since"])
    states = []
    for e, v in ents["entities"].items():
        state, t = over.get(e, (v.get("state", "unknown"), start))
        attrs = {"friendly_name": v["name"], **({"device_class": v["device_class"]} if v.get("device_class") else {})}
        states.append({"entity_id": e, "state": state, "attributes": attrs, "last_changed": iso(min(t, now)),
                       "last_updated": iso(min(t, now))})
    display = [{"ei": e, **({"ai": v["area"]} if v.get("area") else {}), **({"di": v["device"]} if v.get("device") else {})}
               for e, v in ents["entities"].items()]
    devices = [{"id": k, "name": d["name"], "name_by_user": d.get("name_by_user"), "area_id": d.get("area")}
               for k, d in ents["devices"].items()]
    return {"states": states, "entities_display": {"entities": display, "entity_categories": {}},
            "devices": devices, "areas": [{"area_id": k, "name": n} for k, n in ents["areas"].items()]}


# ---------------------------------------------------------------------- Vigie's running parts
def sensor_looks(cfg: Any, now: float) -> dict:
    """The contacts' batteries (core/sensor_health.py), one of them low; made up."""
    return {e: {"battery": 12 if i == 1 else 94 - 7 * i, "low": None, "case_open": False, "last_seen": now - 600 * (i + 1), "moved": now - 3600}
            for i, e in enumerate(cfg.contact_rooms)}


def siren_tests(cfg: Any, now: float) -> dict:
    return {s.entity: {"t": now - 9 * 86400, "result": "ok", "ok": now - 9 * 86400} for s in cfg.sirens.values()}


def running(cfg: Any, week: sim.Week, lookup: dict, story: Any, pool: dict) -> dict:
    """What core/panel_state.py takes from the running Vigie: the week's, and plausible counters."""
    now, rooms = week.end, list(cfg.cameras)
    rng = random.Random(sim.stamp(now))
    cap = week.capture
    armed = week.alarm["state"] not in ("disarmed", None)
    stats = {r: {"direct": [rng.randint(380, 460), 0], "hd": [rng.randint(190, 230), 0], "skipped": rng.randint(0, 3),
                 "private": 0} for r in cfg.capture.rooms}
    capture = ({"folder": cap["folder"], "incident": cap["folder"].startswith("incident_"), "started": cap["started"],
                "test": False, "rooms": list(cfg.capture.rooms), "stats": stats} if cap else
               {"folder": None, "incident": False, "started": week.alarm["since"], "test": False,
                "rooms": list(cfg.capture.rooms), "stats": stats} if armed else None)

    def images(room: str) -> dict:  # its requests now (the health over time: fake_ha.js, from health() below)
        hh = f"{datetime.fromtimestamp(now).hour:02d}"
        down = any(b is None for _a, b in week.offline.get(room, ()))
        live = None if down else {"path": pool[room][hh][0], "t": now - rng.uniform(0, 2), "kind": "hd"}
        last = max((a for a, _b in week.offline.get(room, ())), default=None)
        return {"fails": {"direct": 6 if down else 0, "hd": 3 if down else 0},
                "backoff_until": {"direct": now + 40, "hd": now + 50} if down else {},
                "last_error": None if last is None else {"t": now - 8 if down else last + 30, "kind": "direct", "error": "timeout"},
                "live": live, "captured": True,
                "last": {"path": pool[room][hh][0], "t": last - 3} if down and last is not None else None}

    def bands(room: str) -> list[dict]:  # the capture's stretches on disk: none while the camera is unplugged
        out, t0 = [], week.start
        for a, b in week.offline.get(room, ()):
            out.append({"t0": t0, "t1": a, "n": 0, "hd": 0})
            t0 = b
        if t0 is not None:
            out.append({"t0": t0, "t1": None, "n": 0, "hd": 0})
        return out

    day = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    return {
        "engine": week.engine, "test_mode": {"on": False, "noise": "voice"}, "house_privacy": False, "private_rooms": set(),
        "quiet": {"mode": "off", "until": None}, "drill": None, "hazards": [], "summary": week.last_summary, "alarm": week.alarm,
        "person": {"state": household({e: lookup[e]["state"] for e in cfg.resident_entities if e in lookup}),
                   "residents": [{"entity": e, "state": lookup.get(e, {}).get("state")} for e in cfg.resident_entities],
                   "visitors": [], "visitor_wifi": False},
        "last_check": week.last_check, "capture": capture, "llm_stats": week.llm_stats,
        "uploads": {"day": day, "ok": rng.randint(90, 120), "failed": 0, "bytes": rng.randint(4, 7) * 10**8,
                    "last_ok": now - rng.uniform(300, 1500), "last_error": None},
        # Vigie pings its cameras (their `ping` entities say up or down)
        "pings": {r: {"host": f"192.168.1.{40 + i}", "state": week.pings.get(r, ("on", now))[0], "since": week.pings.get(r, ("on", now))[1]}
                  for i, r in enumerate(rooms)},
        "storage": {"by": {"capture_full": [361809, 47240151918], "capture_thinned": [13936, 2412849264],
                           "capture_old": [203, 27565571], "recordings": [2701, 36726692999], "metrics": [8, 6213775],
                           "other": [486, 38653423],
                           "temporary": [0, 0]},
                    "files": 379143, "bytes": 86452126950, "disk": [405084127232, 202323423232, 186264203264],
                    "took": 1.8, "journal": 3237661, "at": now - 1500,
                    "rules": dataclasses.asdict(cfg.retention)},
        "drive": bool(cfg.drive.folder),
        "wa_stats": {"day": day, "sent": 1, "failed": 0, "last_ok": now - 4000, "last_error": None, "last_in": now - 90000,
                     "ok": True, "status": "WORKING", "status_text": "WhatsApp connected", "checked": now - 120,
                     "chats": WA_CHATS},
        "siren_tests": siren_tests(cfg, now),
        "images": {r: images(r) for r in rooms},
        "presence": {r for r in rooms if f"binary_sensor.vigie_presence_{r}" in lookup},
        "captures": {r: bands(r) for r in rooms},
        "timelines": add_clips(cfg, week, story.timelines([*cfg.zones])),
        "frigate": {r: {"instance": "frigate", "camera": c.frigate.camera or r}
                    for r, c in cfg.cameras.items() if c.frigate is not None},  # fake_ha.js answers its footage
    }


def add_clips(cfg: Any, week: sim.Week, timelines: dict) -> dict:
    """The clips the cameras with `recordings` upload: one at a pulse of their own sensors, at most one per 15 min,
    all the same file (house/footage/<zone>/clip.mp4), each as the event recordings.py makes of it."""
    for room, cam in cfg.cameras.items():
        if cam.recordings is None:
            continue
        last, events = 0.0, timelines[room][0]
        kind = "recording" if cam.recordings_events else "footage"
        typed = {"detected": cam.recordings_events} if cam.recordings_events in ("person", "motion") else {}
        for t in sorted(r["lu"] for s in cfg.zones[room].sensors for r in week.motion.get(s.entity, ()) if r["s"] == "on"):
            if t - last < 900 or t + CLIP_LENGTH > week.end:
                continue
            last, at = t, round(t) - 5 + 0.25  # the camera keeps a few seconds before what it noticed
            shot = datetime.fromtimestamp(at + 5).strftime("%Y%m%d_%H%M%S")
            events.append({"t": at, "done": at + CLIP_LENGTH, "kind": "camera", "room": room, "mode": kind, "why": kind, **typed,
                           "status": "trace", "frames": [f"/media/vigie_alarm/{room}_{shot}.jpg"],
                           "video": f"/media/footage/{room}/clip.mp4", "clip": [at, at + CLIP_LENGTH]})
        events.sort(key=lambda e: e["t"])
    return timelines


# ---------------------------------------------------------------------- one moment
def health(cfg: Any, week: sim.Week) -> dict:
    """What fake_ha.js makes vigie_alarm/camera_health's answers from: the capture's pace, each camera's usual durations,
    a night of Wi-Fi trouble on the garden camera (some requests time out), and the week's unplugged cameras
    (`offline`, apart: every request fails, the ping is down), and the stretches Frigate lost some of its footage in
    (`dropped`: [from, until, share of its 10-s segments])."""
    night = datetime.fromtimestamp(week.end - 2 * 86400).replace(hour=2, minute=10, second=0).timestamp()
    lost = datetime.fromtimestamp(week.end - 5 * 3600).replace(second=0).timestamp()
    rooms = {}
    for i, (room, cam) in enumerate(cfg.cameras.items()):
        rooms[room] = {"hd": bool(cam.hd), "capture": room in cfg.capture.rooms, "slow": i % 3 == 2, "ping": (9, 14, 32)[i % 3],
                       "signal": (-52, -60, -71)[i % 3] if cam.signal else None,
                       "dropped": [[lost, lost + 9 * 60, 1], [lost + 20 * 60, lost + 50 * 60, 0.1]]
                       if cam.frigate is not None else None,
                       "flaky": [[night, night + 45 * 60, 0.35]] if room == cfg.garden.zone else []}
    return {"start": week.start, "every": cfg.capture.every, "hd_every": cfg.capture.hd_every,
            "edges": list(DUR_EDGES), "ping_edges": list(PING_EDGES), "rooms": rooms}


def make(doc: dict, cfg: Any, ents: dict, week: sim.Week, pool: dict, label: str) -> dict:
    """The data of the week as it stands at `week.end`."""
    now, story = week.end, copy.deepcopy(week.story)
    reg = registries(cfg, ents, week)
    lookup = {s["entity_id"]: {"entity": s["entity_id"], "state": s["state"], "name": s["attributes"]["friendly_name"],
                               "since": datetime.fromisoformat(s["last_changed"]).timestamp()} for s in reg["states"]}
    state_of = lambda e: None if not e else lookup.get(e) or {"entity": e, "state": "missing"}  # noqa: E731
    mgr = story.manager(now)
    run = running(cfg, week, lookup, story, pool)
    # every event of every zone: fake_ha.js answers each request's window from them, as panel.py does
    state = panel_state(cfg, state_of, lambda e: cfg.contact_rooms.get(e), mgr, run,
                        {"since": 0, "history": 0}, now)
    setup_states = {e: {k: v for k, v in lookup[e].items() if k != "entity"} for e in setup_entities(cfg) if e in lookup}
    setup = setup_view(cfg, setup_states, {"quiet": "off", "loaded_at": now - 3 * 3600, "now": now,
                                           "sensors": sensor_looks(cfg, now), "siren_tests": siren_tests(cfg, now),
                                           "wa_chats": WA_CHATS})
    sessions = {s["id"]: session_detail(mgr, s["id"]) for s in story.sessions}
    sessions["system"] = session_detail(mgr, "system")
    sensors = {s.entity for z in cfg.zones.values() for s in z.sensors}
    demo = {
        "now": now, "since": week.start, "label": label,
        "config": config_result(doc, True, {"revision": 1, "saved_at": now - 5 * 86400, "source": "panel",
                                            "startup_error": "", "pending": [], "history": []}),
        "config_parts": {p: document.render_part(doc, p) for p in document.part_paths(doc)},  # each part as YAML
        "setup": {**setup, "saved": None},
        "state": state,
        "sessions": sessions,
        "llm_calls": {"calls": story.calls,
                      "prompts": {k: v for k, v in story.prompts.items() if any(c.get("prompt") == k for c in story.calls)}},
        "vigie_events": story.vigie_events,
        "history": {e: week.motion.get(e, []) for e in sorted(sensors)},
        "pool": pool,
        "offline": week.offline,  # camera -> [[from, until]]: no capture or live picture then
        "health": health(cfg, week),  # vigie_alarm/camera_health's answers are made from it (fake_ha.js)
        **reg,
    }
    return assign_pictures(demo, pool)


def generate() -> dict[str, dict]:
    """{moment: data}: the end of the week ("") and the moments its script kept."""
    doc, cfg, ents = load_house()
    end = END.timestamp()
    start = (END - timedelta(days=7)).replace(hour=20, minute=30, second=0).timestamp()
    week = sim.simulate(cfg, start, end, SEED)
    pool = pictures()
    return {name: make(doc, cfg, ents, week.moments[name] if name else week, pool, label)
            for name, label in MOMENTS.items()}
