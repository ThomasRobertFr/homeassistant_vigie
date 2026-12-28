"""The configuration's layout for the settings editor: every key of the configuration, in its sections, with
its help, its kind and its default.

It follows the configuration's own layout, not Config's: a section of fields read from a dataclass
(config.py's `_opt` declarations) is taken from that dataclass, so its keys, defaults, bounds and help can't
drift from what the parser reads; the keys a parser reads by hand (zones, sounds, the vision model…) are
declared here. tests/vigie/test_settings.py checks both against the parser.

A node's `kind` says how the panel edits it: int, float, decimal, text, longtext, bool, choice, entity, time,
area (a form field), duration (its number shown and typed with its unit, "20 min"; default, lo and hi too), yaml (a YAML text box), section (its children). `widget` names a dedicated editor the panel may
offer instead of the YAML box (list; later mapping, zones, messages…); the panel falls back on the kind.

A list's `item` says what one of its items is: a field's node (a list of texts, entities, numbers…) or a section
(a list of records, e.g. access: one field per key). The panel then edits it item by item. So does a keyed
collection (widget "keyed": zones), a mapping of a key to an item; and so does a dictionary (widget "dict":
messages…), a mapping of a key (info.keys: how it is picked, a choice, an entity or a text) to a value (`item`).
messages and notifications also carry info.editor: the panel draws its own table of every kind (their catalogue
in info.keys: groups, kinds) over the same values. A record's info may carry:
- short: the key a record holding only it is written as (sirens: `switch.x_alarm` for {entity: switch.x_alarm});
- show: how a choice shows a value written another way (sensors' check: YAML's false shows as off);
- auto: what an unset bool does (its default isn't true or false), beside on and off in the form;
- types: the `type`s of its record this field is for (access): the panel hides it for the others;
- secret: the journal never says it, nor do the diagnostics;
- reference: a save takes the value as a `!secret` reference only (core/document.py's new_literal): the keys that can cost money;
- suggest: for an entity, what fits the role, first in the panel's lists ("binary_sensor[door,window]": that
  device class; "switch.*_alarm": that suffix; "siren": the domain); off: the words of its `false` choice, when it has one."""

from __future__ import annotations

from dataclasses import MISSING, dataclass, field, fields, replace
from typing import Any, Optional

from . import config as C
from . import durations
from .clients import OPENAI_URL
from .const import ARMED_STATES
from .lang import DEFAULT_MESSAGES
from .messages import LEVELS, NOTIFY, NOTIFY_GROUPS, SPOKEN, SPOKEN_GROUPS
from .prompts import LANGUAGES

__all__ = ["Node", "SCHEMA", "node_at", "entry_of", "nodes", "leaves", "schema_json"]


@dataclass(frozen=True)
class Node:
    key: str  # its key in its mapping
    path: str  # from the top: "alarm.entry"
    kind: str  # see the module's docstring
    help: str = ""
    default: Any = None  # shown when unset (JSON-able; None: none)
    unit: str = ""
    info: dict = field(default_factory=dict)  # lo, hi, gt; choices; domain; secret
    required: bool = False
    optional: bool = False  # a section whose absence turns its feature off
    nullable: bool = False  # a section set to null is off (absent: its defaults)
    widget: str = ""
    attr: str = ""  # the Config dataclass field it sets, when not the key
    children: tuple = ()
    item: Optional["Node"] = None  # a list's item (see the module's docstring)

    def to_json(self) -> dict:
        out: dict[str, Any] = {"key": self.key, "path": self.path, "kind": self.kind}
        for k in ("help", "default", "unit", "info", "widget"):
            v = getattr(self, k)
            if v not in (None, "", {}):
                out[k] = v
        if self.required:
            out["required"] = True
        if self.optional:
            out["optional"] = True
        if self.nullable:
            out["nullable"] = True
        if self.children:
            out["children"] = [c.to_json() for c in self.children]
        if self.item is not None:
            out["item"] = self.item.to_json()
        return out


def _jsonable(v: Any) -> Any:
    if isinstance(v, tuple):
        return [_jsonable(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    return None  # a value object: no default shown


def _leaf(f: Any, path: str) -> Node:
    md = f.metadata
    read = md["read"]
    kind = md["kind"] or (read.kind if isinstance(read, C._Read) else "yaml")
    info = dict(read.info) if isinstance(read, C._Read) else {}
    default = f.default if f.default is not MISSING else (
        f.default_factory() if f.default_factory is not MISSING else None)
    widget = ""
    if kind == "yaml":
        widget = "list" if isinstance(default, tuple) else "mapping" if isinstance(default, dict) else ""
    key = md["yaml"] or f.name
    return Node(key=key, path=f"{path}.{key}" if path else key, kind=kind, help=md["help"],
                default=_jsonable(default), unit=md["unit"], info=info,
                required=bool(md["required"]), widget=widget, attr=f.name if key != f.name else "")


def _fields(cls: Any, path: str, part: str = "", **override: Node) -> tuple:
    """The nodes of a dataclass's fields read from `part` of its mapping, in the dataclass's order; `override`:
    a node to use instead (by yaml key)."""
    out = []
    for f in fields(cls):
        if "read" not in f.metadata or f.metadata["part"] != part:
            continue
        key = f.metadata["yaml"] or f.name
        out.append(override.get(key) or _leaf(f, path))
    return tuple(out)


def _help(cls: Any, name: str) -> str:
    return next(f.metadata["help"] for f in fields(cls) if f.name == name)


def _section(path: str, help: str, children: tuple, *, optional: bool = False, required: bool = False,
             nullable: bool = False) -> Node:
    return Node(key=path.rsplit(".", 1)[-1], path=path, kind="section", help=help, children=children, optional=optional,
                required=required, nullable=nullable)


def _node(path: str, kind: str, help: str, **kw: Any) -> Node:
    return Node(key=path.rsplit(".", 1)[-1], path=path, kind=kind, help=help, **kw)


_SOUND_HELP = {  # the keys of config.py's _ZIGBEE_SOUND, _SPEAKER_SOUND, _SIREN_SOUND readers
    "melody": ("The melody's number on the Zigbee siren.", ""),
    "volume": ("The Zigbee siren's volume.", ""),
    "duration": ("How long the siren sounds by itself (Vigie switches it on again before the end).", "s"),
    "loud": ("The alarm sound file's URL (/local/… or http…), played while the camera alarm sound is loud.", ""),
    "quiet": ("The quieter file, played while the camera alarm sound is quiet (for tests).", ""),
    "length": ("The files' length.", "s"),
    "tone": ("siren.turn_on's tone (the values your siren lists).", ""),
    "volume_level": ("siren.turn_on's volume (0 to 1).", ""),
}


def _sound(path: str, help: str, readers: dict, defaults: Optional[dict], **kw: Any) -> Node:
    """A kind of siren's way to make a sound (sounds.<purpose>.<kind>): its keys from its reader dict."""
    children = []
    for key, read in readers.items():
        text, unit = _SOUND_HELP[key]
        kind = read.kind if isinstance(read, C._Read) else "yaml"
        info = dict(read.info) if isinstance(read, C._Read) else {}
        children.append(_node(f"{path}.{key}", kind, text, unit=unit, info=info,
                              default=_jsonable((defaults or {}).get(key))))
    return _section(path, help, tuple(children), **kw)


_SOUND_DEFAULTS = C.Sounds()
_SOUNDS = (
    _section("sounds.alarm", "The alarm, by kind of siren (each kind's sirens while the alarm goes off).", (
        _sound("sounds.alarm.zigbee", "Zigbee sirens (switch.<id>_alarm).", C._ZIGBEE_ALARM,
               _SOUND_DEFAULTS.alarm.zigbee),
        _sound("sounds.alarm.speaker", "Speakers playing the alarm sound (media_player.* among a zone's sirens).",
               C._SPEAKER_SOUND, _SOUND_DEFAULTS.alarm.speaker),
        _sound("sounds.alarm.siren", "Sirens of Home Assistant's siren domain (siren.*): siren.turn_on's data, each "
               "key optional.", C._SIREN_SOUND, _SOUND_DEFAULTS.alarm.siren),
    )),
    _section("sounds.chime", "The entry chime: the entry zone's sirens during an away countdown.", (
        _sound("sounds.chime.zigbee", "Zigbee sirens. Off (null): they don't chime.", C._ZIGBEE_SOUND,
               _SOUND_DEFAULTS.chime.zigbee, nullable=True),
        _sound("sounds.chime.siren", "Sirens of the siren domain. Absent: they don't chime.", C._SIREN_SOUND, None,
               optional=True),
    )),
)

_EXIT = tuple(_node(f"alarm.exit.{k}", "int", f"Exit delay when arming {k}.", default=d, unit="s",
                    info={"lo": 0, "hi": 600}) for k, d in (("away", 90), ("home", 0), ("night", 0), ("vacation", 90)))


def _vision(provider: str) -> Node:
    help = ("The vision model, through Google's Gemini API." if provider == "gemini" else
            "The vision model, through any OpenAI-compatible API (a local server included).")
    url = (_node("openai.url", "text", "The API's base URL (…/v1).", default=OPENAI_URL),) if provider == "openai" else ()
    return _section(provider, help + " One of gemini and openai at most; without one, sensors use check: trust or "
                    "record and there are no camera checks or summaries.", url + (
        _node(f"{provider}.api_key", "text", "The API key (!secret <key>).", required=provider == "gemini",
              info={"secret": True, "reference": True}),
        _node(f"{provider}.fast", "yaml", "The person check's first opinion: model names, tried in order.",
              widget="list"),
        _node(f"{provider}.strong", "yaml", "The alarm's camera checks, the garden watch, double checks and "
              "summaries: model names, tried in order.", widget="list", required=True),
    ), optional=True)


def _hint(nodes: tuple, key: str, **info: Any) -> tuple:
    """The nodes, `key`'s with more info (suggest…)."""
    return tuple(replace(n, info={**n.info, **info}) if n.key == key else n for n in nodes)


def _kind(nodes: tuple, **kinds: str) -> tuple:
    """The nodes, with the kind given for a key whose reader doesn't say it."""
    return tuple(replace(n, kind=kinds[n.key]) if n.key in kinds else n for n in nodes)


_Z = "zones.*"
_FRIGATE = "on when image is Frigate's"  # what camera.frozen and separate_queues are, unset
_CONTACT_CLASSES = "binary_sensor[door,window,opening,garage_door]"
_ZONE = Node(key="", path=_Z, kind="section", children=(
    *_hint(_kind(_fields(C.Zone, _Z), area="area", name="text", icon="text", night="choice"), "night",
           choices=["full", "silent", "off"], show={"false": "off", "true": "full"}),
    _section(f"{_Z}.camera", "Its camera, at most one.", (
        *_hint(_hint(_hint(_fields(C.Camera, f"{_Z}.camera"), "image", suggest=["camera"]), "frozen", auto=_FRIGATE),
               "separate_queues", auto=_FRIGATE),
        _section(f"{_Z}.camera.privacy", "Its privacy, while house privacy is on: it watches during `watch_during` and "
                 "is private the rest of the time (by default: private while disarmed, and at night where someone "
                 "sleeps). With its shutter's switch, Vigie closes the shutter; without one, Vigie keeps the camera "
                 "private itself (Vigie takes and shows no image, Frigate doesn't record it).",
                 _hint(_fields(C.PrivacyCam, f"{_Z}.camera.privacy"), "switch", suggest=["switch"])),
        _node(f"{_Z}.camera.recordings", "yaml", "The camera's own uploads, shown as traces: a folder, or {path, "
              "folders, time} (strftime patterns of its day sub-folders and file names). With `reindex: true`, "
              "Vigie rewrites each new clip with its index first, so it opens faster in the panel. `events`: true (the "
              "default) makes each upload an event, person or motion an event of that type, false footage only: it "
              "plays, without any event."),
        _section(f"{_Z}.camera.frigate", "Its continuous footage in a Frigate video recorder: the panel's footage "
                 "line and player, and a copy of each incident's footage. true or {} turns it on.",
                 _fields(C.FrigateCam, f"{_Z}.camera.frigate"), optional=True),
        _section(f"{_Z}.camera.timeouts", "For cameras slow to open a stream.",
                 _fields(C.Camera, f"{_Z}.camera.timeouts", part="timeouts")),
    ), optional=True),
    _node(f"{_Z}.contacts", "yaml", "Its doors and windows. A main door starts the entry countdown; the others alarm "
          "at once while away.", default=[], widget="list", item=Node(
              key="", path=f"{_Z}.contacts[]", kind="section",
              children=_hint(_fields(C.Contact, f"{_Z}.contacts[]"), "entity", suggest=[_CONTACT_CLASSES]))),
    _node(f"{_Z}.detectors", "yaml", "Its smoke, leak… detectors: they warn in every alarm state, disarmed included "
          "(hazards).", default=[], widget="list", item=Node(
              key="", path=f"{_Z}.detectors[]", kind="section", children=_hint(
                  _fields(C.Detector, f"{_Z}.detectors[]"), "entity",
                  suggest=["binary_sensor[smoke,moisture,gas,carbon_monoxide,heat,problem]"]))),
    _node(f"{_Z}.sensors", "yaml", "Its presence sensors: traces on the timeline; with check, they start the "
          "camera's person check while armed.", default=[], widget="list", item=Node(
              key="", path=f"{_Z}.sensors[]", kind="section", info={"short": "entity"}, children=(*_hint(
                  _fields(C.Sensor, f"{_Z}.sensors[]", check=_node(
                      f"{_Z}.sensors[].check", "choice", _help(C.Sensor, "check"), default="off",
                      info={"choices": ["ai", "trust", "record", "off"], "show": {"false": "off"}})),
                  "entity", suggest=["binary_sensor[motion,occupancy,presence]"]),
                  _section(f"{_Z}.sensors[].offline", "With check: ai, what it does while the internet is down and the "
                           "vision model can't look: its own rule instead of offline.rule, trust or record. Off: offline.rule "
                           "(a motion sensor: record).",
                           _fields(C.SensorOffline, f"{_Z}.sensors[].offline"), optional=True)))),
    _node(f"{_Z}.sirens", "yaml", "Its sirens: a Zigbee siren (switch.<id>_alarm), a siren.*, or a speaker "
          "(media_player.*) playing the alarm sound.", default=[], widget="list", item=Node(
              key="", path=f"{_Z}.sirens[]", kind="section", info={"short": "entity"}, children=(
                  _node(f"{_Z}.sirens[].entity", "entity", "The siren.", required=True,
                        info={"domain": ["switch", "siren", "media_player"], "suggest": ["switch.*_alarm", "siren"]}),
                  *(_node(f"{_Z}.sirens[].{k}", "entity", f"A Zigbee siren's {k} entity, when not "
                          f"{d}.<id>_{k} (name all three, or none).", info={"domain": d})
                    for k, d in (("duration", "number"), ("melody", "select"), ("volume", "select"))),
              ))),
    _node(f"{_Z}.speakers", "yaml", "Its speakers for the spoken messages.", default=[], widget="list", item=Node(
        key="", path=f"{_Z}.speakers[]", kind="section", info={"short": "entity"},
        children=_hint(_fields(C.Speaker, f"{_Z}.speakers[]"), "entity", suggest=["media_player"]))),
))
ZONE_KEYS = ("camera", "contacts", "detectors", "sensors", "sirens", "speakers")  # read by _zones by hand


_H = "hazards.*"


def _warn(key: str, help: str, on: str = "") -> Node:
    """hazards.<key>.warn_…: its steps are on while there; `on`: its switch's words."""
    path = f"{_H}.{key}"
    return replace(_section(path, help, (
        _section(f"{path}.voice", "The spoken message, on every speaker.", _fields(C.WarnVoice, f"{path}.voice"), optional=True),
        _section(f"{path}.sirens", "Every siren, the bedroom's too. With the voice, they alternate.",
                 _fields(C.WarnSirens, f"{path}.sirens"), optional=True),
    ), optional=True), info={"on": on, "warn": True})


_HAZARD = Node(key="", path=_H, kind="section", children=(
    *(f for f in _fields(C.Hazard, _H) if f.key == "name"),
    _warn("warn_default", "What sounds, in the situations without their own below. Off: the built-in one (fire: voice "
          "and sirens at once; leak: voice after 60 s, sirens after 600 s for 600 s).", "set here"),
    _warn("warn_home", "Someone home and awake, or a visit. Its own starts from nothing: only the steps turned on happen.", "its own"),
    _warn("warn_night", "Night mode. Its own starts from nothing.", "its own"),
    _warn("warn_away", "Nobody home. Its own starts from nothing.", "its own"),
    _node(f"{_H}.notify", "yaml", "Who is told, when. Empty: the phones, at once, always.", widget="list", default=[],
          item=Node(key="", path=f"{_H}.notify[]", kind="section", children=_fields(
              C.HazardNotify, f"{_H}.notify[]",
              to=_node(f"{_H}.notify[].to", "yaml", "phones (notify.targets), groups (whatsapp.alert_chats), a notify.* or "
                       "script.* action, a WhatsApp chat id.", widget="list", required=True,
                       item=Node(key="", path=f"{_H}.notify[].to[]", kind="text")),
              when=_node(f"{_H}.notify[].when", "yaml", "The situations it is for. Empty: all.", widget="list", default=[],
                         item=Node(key="", path=f"{_H}.notify[].when[]", kind="choice",
                                   info={"choices": list(C.HAZARD_SITUATIONS)}))))),
    _node(f"{_H}.shut_off", "yaml", "What Vigie shuts off at once, in every situation: the water mains, the gas… It never "
          "opens it again.", widget="list", default=[],
          item=Node(key="", path=f"{_H}.shut_off[]", kind="section", children=_fields(C.ShutOff, f"{_H}.shut_off[]"))),
    *(f for f in _fields(C.Hazard, _H) if f.key == "record_for"),
))


def _shape(n: Node) -> str:
    """How a key is written, when it isn't a plain value: {image, privacy: {…}}, [entity or {entity, kind: person | motion}]."""
    if n.item is not None:
        short = n.item.info.get("short")
        return f"[{short + ' or ' if short else ''}{_shape(n.item)}]"
    keys = [c.key + (f": {inner}" if (inner := _shape(c) or " | ".join(c.info.get("choices", ()))) else "") for c in n.children]
    return "{" + ", ".join(keys) + "}" if keys else ""


_ZONES_HELP = (  # the YAML's only words on a zone's keys: from _ZONE, so a new key is in it
    "The house, one zone per place: {key: {…}}. A zone's key names its presence sensor, its capture folder and its "
    "panel card: don't rename one lightly. In each zone, all optional:\n"
    + "\n".join(f"- {c.key}: " + (f"{shape}. " if (shape := _shape(c)) else "") + c.help for c in _ZONE.children))


def _item(path: str, kind: str, help: str = "", **kw: Any) -> Node:
    """A list's item: one field."""
    return Node(key="", path=f"{path}[]", kind=kind, help=help, **kw)


def _record(path: str, children: tuple) -> Node:
    """A list's item: a mapping, one field per key."""
    return Node(key="", path=f"{path}[]", kind="section", children=children)


_MODEL = "A model name."
_ITEMS: dict[str, Node] = {  # the lists edited item by item, by path
    "access": _record("access", tuple(
        replace(n, info={**n.info, "types": list(C.ACCESS_ONLY[n.key])}) if n.key in C.ACCESS_ONLY else n
        for n in _fields(C.Access, "access[]", presence=_node(
            "access[].presence", "yaml", _help(C.Access, "presence"), widget="list", default=[],
            item=_item("access[].presence", "entity", info={"domain": list(C.PRESENCE_DOMAINS)}))))),
    "notify.targets": _item("notify.targets", "text", "notify.mobile_app_<phone>, or a script.*"),
    "notify.without_panel": _item("notify.without_panel", "text", "One of notify.targets"),
    "triggered.check_backoff": _item("triggered.check_backoff", "decimal", unit="s", info={"lo": 5, "hi": 600}),
    "lights.exclude": _item("lights.exclude", "text", "light.<id>, or *<suffix>"),
    "lights.ignore_automations": _item("lights.ignore_automations", "entity", info={"domain": "automation"}),
    "tamper.camera_restarts": _item("tamper.camera_restarts", "text", "HH:MM-HH:MM"),
    "vacation.when": _item("vacation.when", "choice", info={"choices": list(ARMED_STATES)}),
    **{f"{p}.{k}": _item(f"{p}.{k}", "text", _MODEL) for p in ("gemini", "openai") for k in ("fast", "strong")},
    "duress.to": _item("duress.to", "text", "A notify.* or script.* action, a chat id (…@g.us, …@c.us), residents or groups"),
    "duress.again": _item("duress.again", "int", unit="s", info={"lo": 30, "hi": 86400}),
    "whatsapp.alert_chats": _item("whatsapp.alert_chats", "text", "A group id (…@g.us)"),
    "whatsapp.visitor_chats": _item("whatsapp.visitor_chats", "text", "A chat id (…@g.us or …@c.us)"),
}


def _timings(path: str, help: str) -> Node:
    """A timed kind's `before`: [seconds, or {before, text}] (a bare number: a record of `before` alone). Left
    empty in the form: unset, the default (none at all: `enabled: false`)."""
    return _node(path, "yaml", help, widget="list", default=[], item=Node(
        key="", path=f"{path}[]", kind="section", info={"short": "before"}, children=(
            _node(f"{path}[].before", "int", "This long before the end.", unit="s", info={"lo": 1, "hi": 86400},
                  required=True),
            _node(f"{path}[].text", "longtext", "Its own text (empty: the kind's)."))))


_MSG = "messages[]"
_MESSAGE = Node(key="", path=_MSG, kind="section", info={"short": "text"}, children=(
    _node(f"{_MSG}.enabled", "bool", "Said or not (empty: its default)."),
    _node(f"{_MSG}.text", "longtext", "What is said (empty: the default; the placeholders the kind lists)."),
    _node(f"{_MSG}.speakers", "yaml", "Zone keys whose speakers say it (garden: the garden warning's), instead of "
          "the default ones.", widget="list", default=[], item=_item(f"{_MSG}.speakers", "text", "A zone key, or garden")),
    _node(f"{_MSG}.volume", "float", "Its volume (empty: each speaker's).", info={"lo": 0, "hi": 1}),
    _timings(f"{_MSG}.before", "Timed kinds only: when to say it, before the end (empty: the default)."),
))
_NOT = "notifications[]"
_NOTIFICATION = Node(key="", path=_NOT, kind="section", children=(
    _node(f"{_NOT}.enabled", "bool", "Sent or not (empty: its default)."),
    _node(f"{_NOT}.title", "text", "Its title (empty: Vigie's; the placeholders the kind lists)."),
    _node(f"{_NOT}.message", "longtext", "Its text (empty: Vigie's)."),
    _node(f"{_NOT}.targets", "yaml", "Who gets it, instead of notify.targets.", widget="list", default=[],
          item=_item(f"{_NOT}.targets", "text", "notify.mobile_app_<phone>, or a script.*")),
    _node(f"{_NOT}.level", "choice", "Its level, instead of Vigie's.", info={"choices": list(LEVELS)}),
    _timings(f"{_NOT}.before", "Timed kinds only: when to send it, before the end (empty: the default)."),
))


def _kind_help(kinds: dict) -> dict:
    """The panel's words for each kind: what it is, off by default or not, its placeholders."""
    out = {}
    for k, kind in kinds.items():
        bits = [kind.help]
        if not kind.enabled:
            bits.append("Off by default.")
        if kind.placeholders:
            bits.append("Placeholders: " + ", ".join("{" + p + "}" for p in kind.placeholders) + ".")
        if kind.timed:
            bits.append(f"Timed (before): default {', '.join(map(durations.text, kind.before))}." if kind.before else "Timed (before).")
        out[k] = " ".join(bits)
    return out


def _kinds(kinds: dict, groups: tuple) -> dict:
    """The messages and notifications editor's catalogue (www/js/messages.js): each kind as data, by group."""
    def one(k: Any) -> dict:
        out = {"help": k.help, "enabled": k.enabled, "placeholders": list(k.placeholders),
               "timed": k.timed, "before": [durations.text(b) for b in k.before]}
        if hasattr(k, "to"):
            out.update(where=k.where, to=k.to)
        if hasattr(k, "level"):
            out["level"] = k.level
        return out
    return {"groups": [[title, list(keys)] for title, keys in groups], "kinds": {k: one(kinds[k]) for k in kinds}}


_DICTS: dict[str, tuple[dict, Node]] = {  # the dictionaries edited key by key: (how a key is picked, the value)
    "messages": ({"kind": "choice", "choices": list(SPOKEN), "help": _kind_help(SPOKEN),
                  "defaults": {lang: {k: d[k] for k in SPOKEN} for lang, d in DEFAULT_MESSAGES.items()},
                  **_kinds(SPOKEN, SPOKEN_GROUPS)}, _MESSAGE),
    "notifications": ({"kind": "choice", "choices": list(NOTIFY), "help": _kind_help(NOTIFY),
                       **_kinds(NOTIFY, NOTIFY_GROUPS)}, _NOTIFICATION),
    "tts.options": ({"kind": "text"}, _item("tts.options", "yaml", "A value (a text, a number…). In quotes, a number stays a text: \"1.10\".", widget="scalar")),
}


_OWN_EDITOR = ("messages", "notifications")  # dictionaries the panel edits as a table of every kind


def _with_items(nodes: tuple) -> tuple:
    """The nodes, each list of _ITEMS with its item, each dictionary of _DICTS with its keys and value."""
    def one(n: Node) -> Node:
        if n.path in _ITEMS:
            return replace(n, item=_ITEMS[n.path], widget="list")
        if n.path in _DICTS:
            keys, value = _DICTS[n.path]
            # messages and notifications: the panel's own editor (n.info["editor"]) on the same values
            return replace(n, item=value, widget="dict", info={**n.info, "keys": keys,
                                                               **({"editor": n.path} if n.path in _OWN_EDITOR else {})})
        return replace(n, children=_with_items(n.children)) if n.children else n
    return tuple(one(n) for n in nodes)


def _durations(n: Node) -> Node:
    """The node, and those in it, each number whose unit is a time as a duration."""
    kids, item = tuple(map(_durations, n.children)), _durations(n.item) if n.item is not None else None
    if n.unit in durations.PLAIN and n.kind in ("int", "float", "decimal"):
        info = {k: durations.text(v, n.unit) if k in ("lo", "hi", "gt") else v for k, v in n.info.items()}
        return replace(n, kind="duration", default=durations.text(n.default, n.unit), info=info)
    if item is not None and item.kind == "duration" and isinstance(n.default, list):  # a list of them: check_backoff
        return replace(n, item=item, default=[durations.text(x, n.unit) for x in n.default])
    return replace(n, children=kids, item=item)


SCHEMA: tuple[Node, ...] = tuple(map(_durations, _with_items((
    _section("alarm", "Vigie as the alarm: its delays.",
             _fields(C.AlarmCore, "alarm", exit=_section("alarm.exit", "Exit delay by armed mode.", _EXIT))),
    _node("access", "yaml", "Who can come in, at least one resident with a code. A resident's code disarms, and their presence arms "
          "(when the last one leaves) and disarms. A visitor's code or phone starts a visit. Google's PIN starts one by voice.",
          widget="list", required=True),
    _section("notify", "Phone notifications: each one goes to every target, with Android's and iOS's fields.",
             _fields(C.NotifyTargets, "notify"), required=True),
    _node("language", "choice", "The language of the notifications, WhatsApp, entity states, the journal, the "
          "spoken messages' defaults and the summaries.", default="en", info={"choices": list(LANGUAGES)}),
    _node("zones", "yaml", _ZONES_HELP, widget="keyed", item=_ZONE, required=True),
    _node("hazards", "yaml", "Smoke, leaks and dangers of your own: how people are warned, who is told, what is shut off, in "
          "every alarm state. fire and leak are built in (nothing to write if their defaults suit you); any other key is one "
          "of your own, with a name and a warn_default. Each zone's detectors say which hazard they are. In each:\n"
          + "\n".join(f"- {c.key}: " + (f"{shape}. " if (shape := _shape(c)) else "") + c.help for c in _HAZARD.children),
          widget="keyed", item=_HAZARD),
    _section("tts", "Spoken messages.", _fields(C.Tts, "tts"), required=True),
    _node("blinds", "entity", "A cover closed when the alarm goes off while away.", info={"domain": "cover"}),
    _section("sounds", "How each kind of siren makes the alarm and the entry chime.", _SOUNDS),
    _section("entry", "The entry countdown (main doors while away); its messages are in messages: welcome, entry_warning.", _fields(C.Entry, "entry")),
    _section("night", "Night mode (armed night).", _fields(C.Night, "night")),
    _section("home_and_night", "The alarm going off with people home: at night, in home mode, or set off while disarmed.",
             _fields(C.HomeAndNight, "home_and_night")),
    _section("arming", "Automatic arming and disarming, with the residents.", _fields(C.Arming, "arming")),
    _section("visits", "When a visit ends, and the visitor card.", _fields(C.Visits, "visits")),
    _section("duress", "A silent call for help: a duress code, or a hidden button (vigie_alarm.duress).",
             _fields(C.DuressCfg, "duress")),
    _section("triggered", "The alarm going off.", _fields(C.Triggered, "triggered")),
    _section("capture", "Images of every camera, all the time (the local evidence).", _fields(C.Capture, "capture")),
    _section("retention", "How long pictures and journal entries are kept (the purge runs every hour).",
             _fields(C.Retention, "retention")),
    _section("storage", "Where Vigie keeps its pictures.", _fields(C.Storage, "storage")),
    _section("garden", "The garden watch: someone in the garden while armed. Absent: no garden watch.",
             _fields(C.Garden, "garden") + (
                 _node("garden.warning_volume", "float", "The garden speakers' volume for the warning message.",
                       default=1.0, info={"lo": 0, "hi": 1}),), optional=True),
    _section("tamper", "Tampering alerts.", _fields(C.Tamper, "tamper")),
    _section("internet", "How Vigie knows that the internet works, to tell when the line is cut and to do without the vision model.",
             _fields(C.Internet, "internet")),
    _section("sensor_health", "Contacts, detectors, presence sensors and sirens to look at: a low battery, an open case, nothing "
             "heard for long (Overview, and at arming).", _fields(C.SensorHealth, "sensor_health")),
    _section("lights", "Lights during the alarm.", _fields(C.Lights, "lights")),
    _section("vacation", "Presence simulation while away (docs/modes.md).", (
        _node("vacation.when", "yaml", "The armed states it runs in (default: armed_vacation).", widget="list",
              default=["armed_vacation"]),
        _node("vacation.scenarios", "yaml", "The scenarios: [{name, …}] (docs/modes.md).", widget="list"),
    ), optional=True),
    _section("person_check", "The person check by the vision model.", _fields(C.PersonCheck, "person_check")),
    _section("offline", "Person detections while the internet is down and the vision model can't look (needs "
             "internet.ping): how many make a presence, which starts the countdown while away.",
             _fields(C.Offline, "offline") + (
                 _section("offline.rule", "The general rule, for each sensor with check: ai on its own. A sensor may have "
                          "its own (zones › sensors › offline).", _fields(C.OfflineRule, "offline.rule")),
                 _section("offline.joint", "The joint rule: the detections of every sensor together, but those that "
                          "only record and the garden's.", _fields(C.OfflineJoint, "offline.joint")))),
    _vision("gemini"),
    _vision("openai"),
    _section("prompts", "The vision model's prompts (str.format templates; a literal brace: {{ }}).",
             _fields(C.Prompts, "prompts")),
    _section("drive", "Off-site copies on Google Drive (docs/setup.md). Without credentials and folder: none.",
             _fields(C.Drive, "drive"), optional=True),
    _section("summary", "The incident summaries.", _fields(C.SummaryCfg, "summary")),
    _section("whatsapp", "Alert groups and visitor chats through a WAHA bridge (docs/whatsapp.md). Absent: off.",
             _fields(C.WhatsApp, "whatsapp"), optional=True),
    _section("panel", "The panel's display.", _fields(C.Panel, "panel")),
    _node("messages", "yaml", "Spoken messages that differ from the defaults: {kind: text}, or {kind: {enabled, "
          "text, speakers, volume, before}}. Vigie's own list of kinds, each with its placeholders (docs/configuration.md)."),
    _node("notifications", "yaml", "Phone notifications that differ from the defaults: {kind: {enabled, title, "
          "message, targets, level, before}} (docs/configuration.md)."),
))))


def _walk(nodes: tuple) -> list[Node]:
    out = []
    for n in nodes:
        out.append(n)
        out.extend(_walk(n.children))
    return out


_ALL = {n.path: n for n in _walk(SCHEMA)}


def node_at(path: str) -> Optional[Node]:
    """The node of a path; a keyed collection's entry (zones.living_room.camera.capture) is read through the
    collection's `item` layout (zones.*.camera.capture), whatever the key. None: not a setting."""
    node = _ALL.get(path)
    if node is not None:
        return node
    parts = path.split(".")
    for i in range(len(parts) - 1, 0, -1):
        base = _ALL.get(".".join(parts[:i]))
        if base is None or base.widget != "keyed" or base.item is None:
            continue
        node = base.item  # parts[i] is the entry's key
        for part in parts[i + 1:]:
            node = next((c for c in node.children if c.key == part), None)
            if node is None:
                return None
        return node
    return None


def entry_of(path: str) -> Optional[str]:
    """The path of the keyed collection's entry that `path` is inside (or is): zones.living_room; None for a
    path outside every keyed collection."""
    parts = path.split(".")
    for i in range(len(parts) - 1, 0, -1):
        base = _ALL.get(".".join(parts[:i]))
        if base is not None and base.widget == "keyed" and base.item is not None:
            return ".".join(parts[:i + 1])
    return None


def nodes() -> list[Node]:
    """Every node, sections included, each before its children."""
    return list(_ALL.values())


def leaves() -> list[Node]:
    """Every node with a value (not a section)."""
    return [n for n in _ALL.values() if n.kind != "section"]


def schema_json() -> list[dict]:
    return [n.to_json() for n in SCHEMA]

