"""The Setup view of the Vigie tools panel: the configuration as the house it describes, and what each part of it
does in each alarm mode, with the problems that can be seen before anything happens.

`setup_view(cfg, states, runtime)` is pure: the HA layer passes the live state of every entity it names
(`entities(cfg)`) and Vigie's own flags. The page only turns the codes below into words (www/js/setup.js;
test_setup checks it has a label for each).

What a contact or a sensor does is not restated here: a throwaway Engine is put in each mode and sent the
event, and its answer is read (`_ask_engine`). The sirens use the engine's own `cfg.sirens_for` and
`cfg.entry_sirens`. So a change to the engine's rules shows here by itself.

Modes (MODES): "away" (armed away or vacation), "countdown" (an away entry countdown running), "night",
"home".

Effect codes (EFFECTS):
- contacts: "countdown" (starts the entry countdown), "alarm" (the alarm at once), "none" (nothing new);
- sensors, from the engine's PersonCheck: "check" (the vision model looks; "check_garden" in the garden zone),
  "believed" (trusted without the model: detect / trusted), "record" (pictures and a notification),
  "pictures" (pictures only), "trace" (no check: a mark on the timeline);
- sirens: "rings", "silent" (the night alarm leaves this zone out), "chime" (during the countdown), "none".

Nothing secret leaves here: codes by name only, no API key, chat id or Drive id."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from .commands import PersonCheck
from .const import ARMED_AWAY, ARMED_HOME, ARMED_NIGHT, FULL_NIGHT, PENDING, PRESENCE_PREFIX, T_EXIT, TRIGGERED
from .config import BUILTIN_HAZARDS, HAZARD_SITUATIONS
from .engine import Engine
from .offline import sensor_rule
from .sensor_health import CODES, health_entities, problems

__all__ = ["setup_view", "entities", "ISSUE_LEVELS", "MODES", "EFFECTS", "ISSUES"]

MODES = ("away", "countdown", "night", "home")
EFFECTS = ("countdown", "alarm", "none", "check", "check_garden", "believed", "record", "pictures", "trace",
           "rings", "silent", "chime")
ISSUES = ("missing", "unavailable", "unavailable_private", "unavailable_since_start", "open", "no_ping", "no_check",
          "zone_silent", "no_main_door", "no_sirens", "night_silent", "no_residents", "duress_residents_only", "no_internet_ping",
          "quiet_visit", "frigate_no_frigate", "frigate_not_frigate",
          "frigate_which_frigate", "frigate_no_url", "frigate_other_url", "clips_kept", "hazard_untold", "hazard_unused", "ping_failing", "siren_untested", *CODES)

ISSUE_LEVELS = ("error", "warn", "info")
_BAD = ("unavailable",)  # "unknown" is normal for some (a TTS entity, an event sensor after a restart)
_HOME = ("home", "on")
BOOT_GRACE = 600  # s: a presence sensor unavailable since this soon after Vigie started may wait for its first event


def entities(cfg: Any) -> list[str]:
    """Every entity the Setup view shows a state for, in no particular order (no duplicates)."""
    out: list[str] = []
    for z in cfg.zones.values():
        cam = z.camera
        if cam is not None:
            priv = next((p.switch for p in cfg.privacy if p.key == z.key), None)
            out += [e for e in (cam.image, cam.fallback, cam.hd, cam.ping, cam.signal, cam.led, cam.privacy_switch, priv) if e]
        out += list(z.contacts) + [s.entity for s in z.sensors] + [d.entity for d in z.detectors] + [cfg.sirens[k].entity for k in z.sirens]
        out += list(z.sound_speakers) + [s.entity for s in z.speakers]
    out += list(cfg.resident_entities) + list(cfg.visitor_devices)
    out += [e for e in (cfg.tts.entity, cfg.blinds, *(p for p in cfg.internet.pings if p.startswith("binary_sensor.")), cfg.internet.status,
                        cfg.garden.light, cfg.garden.spots) if e]
    out += [x.entity for h in cfg.hazards.values() for x in h.shut_off]
    return list(dict.fromkeys(out))


def _st(states: Mapping[str, Mapping[str, Any]], entity: Optional[str]) -> Optional[dict]:
    if not entity:
        return None
    st = states.get(entity)
    return {"entity": entity, **st} if st is not None else {"entity": entity, "state": "missing"}


def _engine_in(cfg: Any, mode: str) -> Engine:
    """A throwaway Engine armed away (and in its entry countdown for "countdown"), armed night or home."""
    eng = Engine(cfg, clock=lambda: 1e9)
    arm = {"night": ARMED_NIGHT, "home": ARMED_HOME}.get(mode, ARMED_AWAY)
    eng.arm(arm)
    eng.timer_fired(T_EXIT)
    if mode == "countdown":
        eng._tripped(PRESENCE_PREFIX + cfg.entry.zone)  # someone inside: every house has this way in
    return eng


_CHECK_EFFECT = {"llm": "check", "detect": "believed", "trusted": "believed", "record": "record",
                 "evidence": "pictures"}


def _ask_engine(cfg: Any) -> dict[str, dict[str, str]]:
    """entity -> {mode: effect code}, for every contact and zone sensor: what the engine answers when it opens
    (a contact) or detects (a sensor with `check`) in each mode."""
    out: dict[str, dict[str, str]] = {}
    for mode in MODES:
        for e in [*cfg.main_doors, *cfg.other_contacts]:
            eng = _engine_in(cfg, mode)
            before = eng.state
            eng.contact_changed(e, "off", "on")
            out.setdefault(e, {})[mode] = ("alarm" if eng.state == TRIGGERED else
                                          "countdown" if eng.state == PENDING and before != PENDING else "none")
        for key, z in cfg.zones.items():
            for s in z.sensors:
                code = "trace"
                if s.check and key in cfg.cameras:
                    cmds = _engine_in(cfg, mode).person_detected(key, s.kind, s.check, s.entity)
                    pc = next((c for c in cmds if isinstance(c, PersonCheck)), None)
                    code = _CHECK_EFFECT.get(pc.mode, "pictures") if pc else "trace"
                    if code == "check" and key == cfg.garden.zone:
                        code = "check_garden"
                out.setdefault(s.entity, {})[mode] = code
    return out


# the Overview's mode -> the hazards' situation (core/hazards.py); an away countdown: still away
mode_of = {"away": "away", "countdown": "away", "night": "night", "home": "home"}


def _warn_words(hazard: Any, modes: Mapping[str, str]) -> dict[str, dict]:
    """mode -> when the voice and the sirens start (s; None: never)."""
    return {m: {"voice": w.voice.after if w.voice else None, "sirens": w.sirens.after if w.sirens else None}
            for m, s in modes.items() for w in (hazard.warn(s),)}


def _offline(cfg: Any, s: Any) -> Optional[dict]:
    """What a sensor's detections do while the internet is down (core/offline.py); None: as when it is up."""
    if s.check != "ai" or not cfg.offline.enabled or not cfg.internet.pings:
        return None
    mode, rule, joint = sensor_rule(cfg, s.entity)
    return {"mode": mode, "detections": rule.detections, "within": rule.within, "on_for": rule.on_for,
            "joint": joint and cfg.offline.joint.enabled, "garden": s.zone == cfg.garden.zone}


def _internet(cfg: Any, states: Mapping[str, Mapping[str, Any]], pinged: Mapping[str, dict]) -> Optional[dict]:
    """What says whether the main link works: a binary_sensor's state, or that of Vigie's own ping of an address."""
    main = cfg.internet.main
    if not main or main.startswith("binary_sensor."):
        return _st(states, main)
    return {"host": main, **(pinged.get(main) or {})}


def _zone(cfg: Any, key: str, states: Mapping[str, Mapping[str, Any]], asked: dict[str, dict[str, str]],
          pings: Mapping[str, dict]) -> dict:
    z = cfg.zones[key]
    roles = [r for r, zone in (("entry", cfg.entry.zone), ("night", cfg.night.zone), ("garden", cfg.garden.zone))
             if zone == key]
    cam = z.camera
    privacy = next((p for p in cfg.privacy if p.key == key), None)
    camera = None if cam is None else {
        **(_st(states, cam.image) or {}),
        "fallback": _st(states, cam.fallback), "hd": _st(states, cam.hd), "ping": _st(states, cam.ping or None), "pinged": pings.get(key), "ping_off": cam.ping is False,
        "signal": _st(states, cam.signal), "led": _st(states, cam.led),
        "privacy": _st(states, privacy.switch if privacy else cam.privacy_switch),
        "capture": cam.capture, "alarm": cam.alarm,
    }
    night_keys, night_speakers = cfg.sirens_for(FULL_NIGHT)  # the night alarm's sirens (the engine's own list)
    chimes = cfg.entry_sirens()
    sirens = [{**(_st(states, cfg.sirens[k].entity) or {}), "kind": cfg.sirens[k].kind,
               "effects": {"away": "rings", "countdown": "chime" if k in chimes else "none",
                           "night": "rings" if k in night_keys else "silent", "home": "rings"}} for k in z.sirens]
    sirens += [{**(_st(states, e) or {}), "kind": "speaker",
                "effects": {"away": "rings", "countdown": "none", "night": "rings" if e in night_speakers else "silent",
                            "home": "rings"}}
               for e in z.sound_speakers]
    return {
        "key": key, "name": z.name, "icon": z.icon, "area": z.area, "roles": roles, "night": z.night,
        "camera": camera,
        "contacts": [{**(_st(states, e) or {}), "label": cfg.label(e), "main": e in cfg.main_doors,
                      "effects": asked[e]} for e in z.contacts],
        "sensors": [{**(_st(states, s.entity) or {}), "kind": s.kind, "check": s.check, "event_only": s.event_only,
                     "effects": asked[s.entity], "offline": _offline(cfg, s)} for s in z.sensors],
        "detectors": [{**(_st(states, d.entity) or {}), "label": d.name, "hazard": cfg.hazards[d.hazard].name,
                       "warn": _warn_words(cfg.hazards[d.hazard], mode_of)} for d in z.detectors],
        "sirens": sirens,
        "speakers": [{**(_st(states, s.entity) or {}), "volume": s.volume} for s in z.speakers],
    }


def _issues(cfg: Any, zones: list[dict], house: dict, states: Mapping[str, Mapping[str, Any]],
            runtime: Mapping[str, Any]) -> list[dict]:
    out: list[dict] = []

    def add(level: str, code: str, **kw: Any) -> None:
        out.append({"level": level, "code": code, **kw})

    if runtime.get("quiet") == "visit":
        add("info", "quiet_visit")
    private = {x["entity"] for z in zones if z["camera"] and (z["camera"]["privacy"] or {}).get("state") == "on"
               for x in [z["camera"], *z["sensors"]]}  # a camera's shutter closed: its own entities may go away
    loaded = runtime.get("loaded_at")
    boot = {s["entity"] for z in zones for s in z["sensors"]  # event sensors (some cameras'): unavailable until their first event
            if loaded and s.get("state") in _BAD and (s.get("since") or 0) <= loaded + BOOT_GRACE}
    expected = {s["entity"] for z in zones for s in z["sensors"] if s["event_only"]}  # declared: unavailable is its off
    zone_of = {x["entity"]: z["key"] for z in zones
               for x in [*([z["camera"], *z["camera"].values()] if z["camera"] else []), *z["contacts"], *z["sensors"], *z["detectors"], *z["sirens"], *z["speakers"]]
               if isinstance(x, dict) and "entity" in x}
    for e in entities(cfg):
        state = (states.get(e) or {}).get("state", "missing")
        where = {"zone": zone_of[e]} if e in zone_of else {}
        if state == "missing":
            add("error", "missing", entity=e, **where)
        elif state in _BAD and e in expected:
            continue  # `event_only`: unavailable means nothing, it is its off
        elif state in _BAD:
            # since the start: still a warning (a dead sensor looks the same), with the first-detection hint
            level, code = (("info", "unavailable_private") if e in private else ("warn", "unavailable_since_start")
                           if e in boot else ("warn", "unavailable"))
            add(level, code, entity=e, **where)
    for z in zones:
        for c in z["contacts"]:
            if c.get("state") == "on":
                add("warn", "open", entity=c["entity"], zone=z["key"], label=c["label"])
        cam = z["camera"]
        if cam is not None and cam["ping"] is None and cam["pinged"] is None and not cam["ping_off"]:
            add("warn", "no_ping", zone=z["key"])
        if cam is not None and not any(s["check"] for s in z["sensors"]):
            add("info", "no_check", zone=z["key"])
        if not z["sirens"] and (z["contacts"] or any(s["check"] for s in z["sensors"])):
            add("info", "zone_silent", zone=z["key"])
    for room, c in cfg.cameras.items():
        if c.recordings and not c.recordings_chosen:  # copied, but nobody said who cleans the camera's folder up
            add("info", "clips_kept", zone=room, label=c.recordings)
    if runtime.get("ping_failing"):
        add("warn", "ping_failing")
    for room, why in (runtime.get("frigate") or {}).items():  # camera.frigate set, its Frigate camera not found
        add("warn", f"frigate_{why}", zone=room)
    used = {d.hazard for d in cfg.detectors().values()}
    for h in cfg.hazards.values():
        if h.key in used:
            for s in HAZARD_SITUATIONS:
                if not any(s in n.when for n in h.notify):
                    add("warn", "hazard_untold", label=h.name, situation=s)
        elif h.key not in BUILTIN_HAZARDS:
            add("info", "hazard_unused", label=h.name)
    labels = health_entities(cfg)
    for p in problems(cfg, runtime.get("sensors") or {}, runtime.get("now") or 0):
        e = p["entity"]
        add("info" if p["code"] == "still" else "warn", p["code"], entity=e, value=p["value"], label=labels.get(e, ""),
            **({"zone": zone_of[e]} if e in zone_of else {}))
    if (tests := runtime.get("siren_tests")) is not None:
        for s in cfg.sirens.values():
            if not (tests.get(s.entity) or {}).get("ok"):
                add("info", "siren_untested", entity=s.entity, zone=s.zone)
    if not cfg.main_doors:
        add("warn", "no_main_door")
    if not any(z["sirens"] for z in zones):
        add("warn", "no_sirens")
    elif not house["night"]["ringing"]:
        add("warn", "night_silent")
    if not cfg.resident_entities:
        add("info", "no_residents")
    if cfg.duress.to == ("residents",):  # with everyone home, nobody would be told
        add("warn", "duress_residents_only")
    if not cfg.internet.ping:
        add("info", "no_internet_ping")
    order = {lvl: i for i, lvl in enumerate(ISSUE_LEVELS)}
    return sorted(out, key=lambda i: order[i["level"]])


def setup_view(cfg: Any, states: Mapping[str, Mapping[str, Any]], runtime: Optional[Mapping[str, Any]] = None) -> dict:
    """The Setup view. `states`: entity -> {state, name, since} for every entity of `entities(cfg)` that
    exists (absent: missing); `runtime`: {quiet (off, visit), loaded_at (Vigie's start, a
    timestamp), now, frigate ({zone: why} of the zones whose Frigate camera isn't found, or can't be asked, core/frigate.py), sensors
    ({entity: its health}, core/sensor_health.py), siren_tests ({entity: {t, result, ok}}, sirens.py)}."""
    runtime = runtime or {}
    looks = runtime.get("sensors") or {}
    asked = _ask_engine(cfg)
    zones = [_zone(cfg, k, states, asked, (runtime or {}).get("pings") or {}) for k in cfg.zones]
    for z in zones:
        for x in [*z["contacts"], *z["sensors"], *z["detectors"], *z["sirens"]]:
            x["health"] = looks.get(x.get("entity"))
    exit_ = {mode.removeprefix("armed_"): s for mode, s in cfg.alarm.exit.items()}
    house = {
        "residents": [{**(_st(states, e) or {}), "home": (states.get(e) or {}).get("state") in _HOME}
                      for e in cfg.resident_entities],
        "leave_after": cfg.arming.leave_after,
        "delays": {"exit": exit_, "entry": cfg.alarm.entry, "entry_home_and_night": cfg.alarm.entry_for(ARMED_NIGHT), "trigger_time": cfg.alarm.trigger_time,
                   "warnings": [w.before for w in (cfg.spoken("entry_warning").before if cfg.spoken("entry_warning").enabled else ()) if w.before < cfg.alarm.entry]},  # those said
        "night": {"at": cfg.night.at, "wake_at": cfg.night.wake_at, "zone": cfg.night.zone,
                  "sirens_for": cfg.home_and_night.sirens_for,  # the night alarm: once, these zones only, no sustain
                  "ringing": [z.key for z in cfg.zones.values()
                              if set(z.sirens) & set(cfg.sirens_for(FULL_NIGHT)[0])
                              or set(z.sound_speakers) & set(cfg.sirens_for(FULL_NIGHT)[1])]},
        "entry_zone": cfg.entry.zone,
        "garden": None if not cfg.garden.zone else {
            "zone": cfg.garden.zone, "light": _st(states, cfg.garden.light), "spots": _st(states, cfg.garden.spots),
            "level2_after": cfg.garden.level2_after, "alarm_after": cfg.garden.alarm_after},
        "codes": [{"name": c.name, "google": c.google, "visitor": c.visitor is not None} for c in cfg.access if c.code or c.google],
        "notify": len(cfg.notify.targets),
        "tts": _st(states, cfg.tts.entity),
        "blinds": _st(states, cfg.blinds),
        "internet": _internet(cfg, states, runtime.get("internet") or {}),
        "vision": None if not cfg.llm else {"provider": cfg.vision.provider, "fast": list(cfg.vision.fast),
                                            "strong": list(cfg.vision.strong)},
        "offline": None if not (cfg.offline.enabled and cfg.internet.pings and cfg.llm) else {
            "joint": None if not cfg.offline.joint.enabled else {
                "detections": cfg.offline.joint.detections, "within": cfg.offline.joint.within, "zones": cfg.offline.joint.zones}},
        "drive": bool(cfg.drive.folder),
        "whatsapp": None if not cfg.whatsapp.enabled else {
            "alert": len(cfg.whatsapp.alert_chats), "visitor": len(cfg.whatsapp.visitor_chats),
            "test": bool(cfg.whatsapp.test_chat),
            "chats": runtime.get("wa_chats")},  # as WhatsApp named them at the last connection check
        "visitors": {"devices": len(cfg.visitor_devices), "card": cfg.visits.card},
        "hazards": [{"key": h.key, "name": h.name, "detectors": sum(d.hazard == h.key for d in cfg.detectors().values()),
                     "shut_off": [_st(states, x.entity) for x in h.shut_off]} for h in cfg.hazards.values()],
        "vacation": [s.name for s in cfg.vacation.scenarios],
        "language": cfg.language,
    }
    return {"zones": zones, "house": house, "issues": _issues(cfg, zones, house, states, runtime)}
