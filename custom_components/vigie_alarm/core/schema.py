"""The configuration's layout for the settings editor: every key of the configuration, in its sections, with
its words, its kind and its default.

It follows the configuration's own layout, not Config's: a section of fields read from a dataclass
(config.py's `_opt` declarations) is taken from that dataclass, so its keys, defaults and bounds can't
drift from what the parser reads; the keys a parser reads by hand (zones, sounds, the vision model…) are
declared here. tests/vigie/test_settings.py checks both against the parser.

A node's `kind` says how the panel edits it: int, float, decimal, text, longtext, bool, choice, entity, time,
area (a form field), duration (its number shown and typed with its unit, "20 min"; default, lo and hi too),
yaml (a YAML text box), section (its children). `widget` names a dedicated editor the panel may
offer instead of the YAML box (list; later mapping, zones, messages…); the panel falls back on the kind.
Its words, for the form and for the YAML's comments, are in setting_names.py: `name`, `hint`, info.labels (its choices),
and `note`, what only the YAML must say (a shape, a short form). `advanced` says that it is rarely used (_ADVANCED): the form folds it, and nothing else knows.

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
from .setting_names import NOTIFY_NAMES, SPOKEN_NAMES, choices_of, hint_of, name_of, note_of

__all__ = ["Node", "SCHEMA", "choices_text", "node_at", "entry_of", "nodes", "leaves", "schema_json", "written"]


@dataclass(frozen=True)
class Node:
    key: str  # its key in its mapping
    path: str  # from the top: "alarm.entry"
    kind: str  # see the module's docstring
    name: str = ""  # its readable name, in English (setting_names.py); the panel translates it, and the hint, in fr.js
    hint: str = ""  # what is said under the name, when it needs it
    note: str = ""  # what the YAML's comment adds
    keys_help: str = ""  # a keyed collection's keys, in the YAML's comment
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
    advanced: bool = False  # rarely used: folded in the form while unset (_ADVANCED)

    @property
    def comment(self) -> str:
        """The YAML's comment: its name, its hint, its note and its keys."""
        return " ".join(filter(None, (self.name and f"{self.name}.", self.hint, self.note, self.keys_help)))

    def to_json(self) -> dict:
        out: dict[str, Any] = {"key": self.key, "path": self.path, "kind": self.kind}
        for k in ("name", "hint", "default", "unit", "info", "widget"):
            v = getattr(self, k)
            if v not in (None, "", {}):
                out[k] = v
        if self.required:
            out["required"] = True
        if self.optional:
            out["optional"] = True
        if self.nullable:
            out["nullable"] = True
        if self.advanced:
            out["advanced"] = True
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
    return Node(key=key, path=f"{path}.{key}" if path else key, kind=kind, default=_jsonable(default), unit=md["unit"], info=info,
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


def _section(path: str, children: tuple, *, optional: bool = False, required: bool = False, nullable: bool = False) -> Node:
    return Node(key=path.rsplit(".", 1)[-1], path=path, kind="section", children=children, optional=optional, required=required, nullable=nullable)


def _node(path: str, kind: str, **kw: Any) -> Node:
    return Node(key=path.rsplit(".", 1)[-1], path=path, kind=kind, **kw)


def _sound(path: str, readers: dict, defaults: Optional[dict], **kw: Any) -> Node:
    """A kind of siren's way to make a sound (sounds.<purpose>.<kind>): its keys from its reader dict."""
    children = []
    for key, read in readers.items():
        unit = "s" if key in ("duration", "length") else ""
        kind = read.kind if isinstance(read, C._Read) else "yaml"
        info = dict(read.info) if isinstance(read, C._Read) else {}
        children.append(_node(f"{path}.{key}", kind, unit=unit, info=info,
                              default=_jsonable((defaults or {}).get(key))))
    return _section(path, tuple(children), **kw)


_SOUND_DEFAULTS = C.Sounds()
_SOUNDS = (
    _section("sounds.alarm", (
        _sound("sounds.alarm.zigbee", C._ZIGBEE_ALARM,
               _SOUND_DEFAULTS.alarm.zigbee),
        _sound("sounds.alarm.speaker",
               C._SPEAKER_SOUND, _SOUND_DEFAULTS.alarm.speaker),
        _sound("sounds.alarm.siren", C._SIREN_SOUND, _SOUND_DEFAULTS.alarm.siren),
    )),
    _section("sounds.chime", (
        _sound("sounds.chime.zigbee", C._ZIGBEE_SOUND,
               _SOUND_DEFAULTS.chime.zigbee, nullable=True),
        _sound("sounds.chime.siren", C._SIREN_SOUND, None,
               optional=True),
    )),
)

_EXIT = tuple(_node(f"alarm.exit.{k}", "int", default=d, unit="s",
                    info={"lo": 0, "hi": 600}) for k, d in (("away", 90), ("home", 0), ("night", 0), ("vacation", 90)))


def _vision(provider: str) -> Node:
    url = (_node("openai.url", "text", default=OPENAI_URL),) if provider == "openai" else ()
    return _section(provider, url + (
        _node(f"{provider}.api_key", "text", required=provider == "gemini",
              info={"secret": True, "reference": True}),
        _node(f"{provider}.fast", "yaml",
              widget="list"),
        _node(f"{provider}.strong", "yaml", widget="list", required=True),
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
    _section(f"{_Z}.camera", (
        *_hint(_hint(_hint(_fields(C.Camera, f"{_Z}.camera"), "image", suggest=["camera"]), "frozen", auto=_FRIGATE),
               "separate_queues", auto=_FRIGATE),
        _section(f"{_Z}.camera.privacy",
                 _hint(_fields(C.PrivacyCam, f"{_Z}.camera.privacy"), "switch", suggest=["switch"])),
        _node(f"{_Z}.camera.recordings", "yaml"),
        _section(f"{_Z}.camera.frigate",
                 _fields(C.FrigateCam, f"{_Z}.camera.frigate"), optional=True),
        _section(f"{_Z}.camera.timeouts",
                 _fields(C.Camera, f"{_Z}.camera.timeouts", part="timeouts")),
    ), optional=True),
    _node(f"{_Z}.contacts", "yaml", default=[], widget="list", item=Node(
              key="", path=f"{_Z}.contacts[]", kind="section",
              children=_hint(_fields(C.Contact, f"{_Z}.contacts[]"), "entity", suggest=[_CONTACT_CLASSES]))),
    _node(f"{_Z}.detectors", "yaml", default=[], widget="list", item=Node(
              key="", path=f"{_Z}.detectors[]", kind="section", children=_hint(
                  _fields(C.Detector, f"{_Z}.detectors[]"), "entity",
                  suggest=["binary_sensor[smoke,moisture,gas,carbon_monoxide,heat,problem]"]))),
    _node(f"{_Z}.sensors", "yaml", default=[], widget="list", item=Node(
              key="", path=f"{_Z}.sensors[]", kind="section", info={"short": "entity"}, children=(*_hint(
                  _fields(C.Sensor, f"{_Z}.sensors[]", check=_node(
                      f"{_Z}.sensors[].check", "choice", default="off",
                      info={"choices": ["ai", "trust", "record", "off"], "show": {"false": "off"}})),
                  "entity", suggest=["binary_sensor[motion,occupancy,presence]"]),
                  _section(f"{_Z}.sensors[].offline",
                           _fields(C.SensorOffline, f"{_Z}.sensors[].offline"), optional=True)))),
    _node(f"{_Z}.sirens", "yaml", default=[], widget="list", item=Node(
              key="", path=f"{_Z}.sirens[]", kind="section", info={"short": "entity"}, children=(
                  _node(f"{_Z}.sirens[].entity", "entity", required=True,
                        info={"domain": ["switch", "siren", "media_player"], "suggest": ["switch.*_alarm", "siren"]}),
                  *(_node(f"{_Z}.sirens[].{k}", "entity", info={"domain": d})
                    for k, d in (("duration", "number"), ("melody", "select"), ("volume", "select"))),
              ))),
    _node(f"{_Z}.speakers", "yaml", default=[], widget="list", item=Node(
        key="", path=f"{_Z}.speakers[]", kind="section", info={"short": "entity"},
        children=_hint(_fields(C.Speaker, f"{_Z}.speakers[]"), "entity", suggest=["media_player"]))),
))
ZONE_KEYS = ("camera", "contacts", "detectors", "sensors", "sirens", "speakers")  # read by _zones by hand


_H = "hazards.*"


def _warn(key: str, on: str = "") -> Node:
    """hazards.<key>.warn_…: its steps are on while there; `on`: its switch's words."""
    path = f"{_H}.{key}"
    return replace(_section(path, (
        _section(f"{path}.voice", _fields(C.WarnVoice, f"{path}.voice"), optional=True),
        _section(f"{path}.sirens",
                 _fields(C.WarnSirens, f"{path}.sirens"), optional=True),
    ), optional=True), info={"on": on, "warn": True})


_HAZARD = Node(key="", path=_H, kind="section", children=(
    *(f for f in _fields(C.Hazard, _H) if f.key == "name"),
    _warn("warn_default", "set here"),
    _warn("warn_home", "its own"),
    _warn("warn_night", "its own"),
    _warn("warn_away", "its own"),
    _node(f"{_H}.notify", "yaml", widget="list", default=[],
          item=Node(key="", path=f"{_H}.notify[]", kind="section", children=_fields(
              C.HazardNotify, f"{_H}.notify[]",
              to=_node(f"{_H}.notify[].to", "yaml", widget="list", required=True,
                       item=Node(key="", path=f"{_H}.notify[].to[]", kind="text")),
              when=_node(f"{_H}.notify[].when", "yaml", widget="list", default=[],
                         item=Node(key="", path=f"{_H}.notify[].when[]", kind="choice",
                                   info={"choices": list(C.HAZARD_SITUATIONS)}))))),
    _node(f"{_H}.shut_off", "yaml", widget="list", default=[],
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


def choices_text(n: Node) -> str:
    """A choice's values, each with its words when they say more: "full (sirens and checks) | silent (checks only)"."""
    words = choices_of(n.path)
    return " | ".join(c if (w := words.get(c, c).lower()) in c or w.startswith(c) else f"{c} ({w})" for c in n.info.get("choices", ()))


def written(n: Node) -> str:
    """What to write in a list or a dictionary: its entries' keys, or what an item is."""
    if n.item is None or n.widget == "keyed":
        return ""
    if n.item.children:
        return f"{{kind: {_shape(n.item)}}}" if n.widget == "dict" else _shape(n)
    return n.item.hint or choices_text(n.item)


def _keys_help(item: Node) -> str:
    """The YAML's only words on an entry's keys: from its layout, so a new key is in it."""
    return "\n".join(f"- {c.key}: " + (f"{shape}. " if (shape := _shape(c)) else "") + " ".join(filter(None, (f"{name_of(c.path)}.", hint_of(c.path), note_of(c.path), choices_text(c)))) for c in item.children)


def _item(path: str, kind: str, **kw: Any) -> Node:
    """A list's item: one field."""
    return Node(key="", path=f"{path}[]", kind=kind, **kw)


def _record(path: str, children: tuple) -> Node:
    """A list's item: a mapping, one field per key."""
    return Node(key="", path=f"{path}[]", kind="section", children=children)


_ITEMS: dict[str, Node] = {  # the lists edited item by item, by path
    "access": _record("access", tuple(
        replace(n, info={**n.info, "types": list(C.ACCESS_ONLY[n.key])}) if n.key in C.ACCESS_ONLY else n
        for n in _fields(C.Access, "access[]", presence=_node(
            "access[].presence", "yaml", widget="list", default=[],
            item=_item("access[].presence", "entity", info={"domain": list(C.PRESENCE_DOMAINS)}))))),
    "notify.targets": _item("notify.targets", "text"),
    "notify.without_panel": _item("notify.without_panel", "text"),
    "triggered.check_backoff": _item("triggered.check_backoff", "decimal", unit="s", info={"lo": 5, "hi": 600}),
    "lights.exclude": _item("lights.exclude", "text"),
    "lights.ignore_automations": _item("lights.ignore_automations", "entity", info={"domain": "automation"}),
    "tamper.camera_restarts": _item("tamper.camera_restarts", "text"),
    "vacation.when": _item("vacation.when", "choice", info={"choices": list(ARMED_STATES)}),
    **{f"{p}.{k}": _item(f"{p}.{k}", "text") for p in ("gemini", "openai") for k in ("fast", "strong")},
    "duress.to": _item("duress.to", "text"),
    "duress.again": _item("duress.again", "int", unit="s", info={"lo": 30, "hi": 86400}),
    "whatsapp.alert_chats": _item("whatsapp.alert_chats", "text"),
    "whatsapp.visitor_chats": _item("whatsapp.visitor_chats", "text"),
}


def _timings(path: str) -> Node:
    """A timed kind's `before`: [seconds, or {before, text}] (a bare number: a record of `before` alone). Left
    empty in the form: unset, the default (none at all: `enabled: false`)."""
    return _node(path, "yaml", widget="list", default=[], item=Node(
        key="", path=f"{path}[]", kind="section", info={"short": "before"}, children=(
            _node(f"{path}[].before", "int", unit="s", info={"lo": 1, "hi": 86400},
                  required=True),
            _node(f"{path}[].text", "longtext"))))


_MSG = "messages[]"
_MESSAGE = Node(key="", path=_MSG, kind="section", info={"short": "text"}, children=(
    _node(f"{_MSG}.enabled", "bool"),
    _node(f"{_MSG}.text", "longtext"),
    _node(f"{_MSG}.speakers", "yaml", widget="list", default=[], item=_item(f"{_MSG}.speakers", "text")),
    _node(f"{_MSG}.volume", "float", info={"lo": 0, "hi": 1}),
    _timings(f"{_MSG}.before"),
))
_NOT = "notifications[]"
_NOTIFICATION = Node(key="", path=_NOT, kind="section", children=(
    _node(f"{_NOT}.enabled", "bool"),
    _node(f"{_NOT}.title", "text"),
    _node(f"{_NOT}.message", "longtext"),
    _node(f"{_NOT}.targets", "yaml", widget="list", default=[],
          item=_item(f"{_NOT}.targets", "text")),
    _node(f"{_NOT}.level", "choice", info={"choices": list(LEVELS)}),
    _timings(f"{_NOT}.before"),
))


def _kinds(kinds: dict, groups: tuple, names: dict) -> dict:
    """The messages and notifications editor's catalogue (www/js/messages.js): each kind as data, by group."""
    def one(k: Any) -> dict:
        out = {"name": names[k.key], "help": k.help, "enabled": k.enabled, "placeholders": list(k.placeholders),
               "timed": k.timed, "before": [durations.text(b) for b in k.before]}
        if hasattr(k, "to"):
            out.update(where=k.where, to=k.to)
        if hasattr(k, "level"):
            out["level"] = k.level
        return out
    return {"groups": [[title, list(keys)] for title, keys in groups], "kinds": {k: one(kinds[k]) for k in kinds}}


_DICTS: dict[str, tuple[dict, Node]] = {  # the dictionaries edited key by key: (how a key is picked, the value)
    "messages": ({"kind": "choice", "choices": list(SPOKEN),
                  "defaults": {lang: {k: d[k] for k in SPOKEN} for lang, d in DEFAULT_MESSAGES.items()},
                  **_kinds(SPOKEN, SPOKEN_GROUPS, SPOKEN_NAMES)}, _MESSAGE),
    "notifications": ({"kind": "choice", "choices": list(NOTIFY),
                       **_kinds(NOTIFY, NOTIFY_GROUPS, NOTIFY_NAMES)}, _NOTIFICATION),
    "tts.options": ({"kind": "text"}, _item("tts.options", "yaml", widget="scalar")),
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
        return replace(n, item=item, unit="", default=[durations.text(x, n.unit) for x in n.default])
    return replace(n, children=kids, item=item)


# The settings rarely changed: the form folds them under "Advanced", at the end of their section or zone, while they are
# at their default. Display only: the parser, the checks and the YAML don't know about it.
_ADVANCED = frozenset({
    "zones.*.hide_empty",
    *(f"zones.*.camera.{k}" for k in ("ping", "fallback", "frozen", "capture", "every", "hd_every", "separate_queues", "live",
                                      "led", "timeouts")),
    *(f"zones.*.camera.privacy.{k}" for k in ("auto", "preset_select", "private_preset", "normal_preset")),
    *(f"zones.*.camera.frigate.{k}" for k in ("files", "before", "max", "pause_in_privacy")),
    "zones.*.sensors[].event_only", "zones.*.sensors[].offline",
    *(f"zones.*.sirens[].{k}" for k in ("duration", "melody", "volume")),
    "hazards.*.shut_off[].tries", "hazards.*.shut_off[].retry_every", "hazards.*.record_for",
    "tts.timeout",
    "sounds.alarm.zigbee.duration", "sounds.alarm.speaker.length", "sounds.alarm.siren.duration",
    "sounds.chime.zigbee.duration", "sounds.chime.siren.duration",
    "duress.record_for", "duress.again",
    "triggered.check_backoff",
    "retention.metrics",
    *(f"garden.{k}" for k in ("check_every", "end_after", "siren_long", "warn_every", "spots_name", "warning_volume")),
    "tamper.group_for",
    "sensor_health.unheard_after", "sensor_health.still_after",
    "person_check.lock", "person_check.confirm_threshold", "person_check.escalate_threshold",
    "offline.rule.on_for", "offline.rule.apart", "offline.joint.zones",
    "prompts.person", "prompts.camera_check", "prompts.summary", "prompts.garden_note",
    "drive.backfill", "drive.cleanup_at", "frigate.instance",
    "summary.max_images", "summary.first_after",
    "whatsapp.session", "whatsapp.summary_collages",
    "panel.on_save",
})


def _shown(n: Node, item: bool = False) -> Node:
    """The node, and those inside it, with the form's words and the mark of the rarely used ones."""
    info = {**n.info, "labels": choices_of(n.path)} if n.kind == "choice" else n.info
    return replace(n, name="" if item else name_of(n.path), hint=hint_of(n.path, item), note="" if item else note_of(n.path), info=info, advanced=n.path in _ADVANCED, children=tuple(map(_shown, n.children)),
                   item=_shown(n.item, True) if n.item else None)


SCHEMA: tuple[Node, ...] = tuple(map(_shown, map(_durations, _with_items((
    _section("alarm",
             _fields(C.AlarmCore, "alarm", exit=_section("alarm.exit", _EXIT))),
    _node("access", "yaml",
          widget="list", required=True),
    _section("notify",
             _fields(C.NotifyTargets, "notify"), required=True),
    _node("language", "choice", default="en", info={"choices": list(LANGUAGES)}),
    _node("zones", "yaml", widget="keyed", item=_ZONE, required=True,
          keys_help="{key: {…}}. In each zone, all optional:\n" + _keys_help(_ZONE)),
    _node("hazards", "yaml",
          widget="keyed", item=_HAZARD, keys_help="In each:\n" + _keys_help(_HAZARD)),
    _section("tts", _fields(C.Tts, "tts"), required=True),
    _node("blinds", "entity", info={"domain": "cover"}),
    _section("sounds", _SOUNDS),
    _section("entry", _fields(C.Entry, "entry")),
    _section("night", _fields(C.Night, "night")),
    _section("home_and_night",
             _fields(C.HomeAndNight, "home_and_night")),
    _section("arming", _fields(C.Arming, "arming")),
    _section("visits", _fields(C.Visits, "visits")),
    _section("duress",
             _fields(C.DuressCfg, "duress")),
    _section("triggered", _fields(C.Triggered, "triggered")),
    _section("capture", _fields(C.Capture, "capture")),
    _section("retention",
             _fields(C.Retention, "retention")),
    _section("storage", _fields(C.Storage, "storage")),
    _section("garden",
             _fields(C.Garden, "garden") + (
                 _node("garden.warning_volume", "float",
                       default=1.0, info={"lo": 0, "hi": 1}),), optional=True),
    _section("tamper", _fields(C.Tamper, "tamper")),
    _section("internet",
             _fields(C.Internet, "internet")),
    _section("sensor_health", _fields(C.SensorHealth, "sensor_health")),
    _section("lights", _fields(C.Lights, "lights")),
    _section("vacation", (
        _node("vacation.when", "yaml", widget="list",
              default=["armed_vacation"]),
        _node("vacation.scenarios", "yaml", widget="list"),
    ), optional=True),
    _section("person_check", _fields(C.PersonCheck, "person_check")),
    _section("offline",
             _fields(C.Offline, "offline") + (
                 _section("offline.rule", _fields(C.OfflineRule, "offline.rule")),
                 _section("offline.joint", _fields(C.OfflineJoint, "offline.joint")))),
    _vision("gemini"),
    _vision("openai"),
    _section("prompts",
             _fields(C.Prompts, "prompts")),
    _section("drive",
             _fields(C.Drive, "drive"), optional=True),
    _section("frigate", _fields(C.FrigateServer, "frigate"), optional=True),
    _section("summary", _fields(C.SummaryCfg, "summary")),
    _section("whatsapp",
             _fields(C.WhatsApp, "whatsapp"), optional=True),
    _section("panel", _fields(C.Panel, "panel")),
    _node("messages", "yaml"),
    _node("notifications", "yaml"),
)))))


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

