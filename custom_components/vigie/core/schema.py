"""The configuration's layout for the settings editor: every key of the configuration, in its sections, with
its help, its kind, its default and when a change applies.

It follows the configuration's own layout, not Config's: a section of fields read from a dataclass
(config.py's `_opt` declarations) is taken from that dataclass, so its keys, defaults, bounds and help can't
drift from what the parser reads; the keys a parser reads by hand (zones, sounds, the vision model…) are
declared here. tests/vigie/test_settings.py checks both against the parser.

A node's `kind` says how the panel edits it: int, float, decimal, text, longtext, bool, choice, entity, time,
area (a form field), yaml (a YAML text box), section (its children). `widget` names a dedicated editor the panel may
offer instead of the YAML box (list; later mapping, zones, messages…); the panel falls back on the kind.

A list's `item` says what one of its items is: a field's node (a list of texts, entities, numbers…) or a section
(a list of records, e.g. alarm.codes: one field per key). The panel then edits it item by item. So does a keyed
collection (widget "keyed": zones), a mapping of a key to an item; and so does a dictionary (widget "dict":
messages…), a mapping of a key (info.keys: how it is picked, a choice, an entity or a text) to a value (`item`). A record's info may carry:
- short: the key a record holding only it is written as (sirens: `switch.x_alarm` for {entity: switch.x_alarm});
- show: how a choice shows a value written another way (sensors' check: true shows as llm), and keep: how a
  choice's value is written back (llm as true);
- suggest: for an entity, what fits the role, first in the panel's lists ("binary_sensor[door,window]": that
  device class; "switch.*_alarm": that suffix; "siren": the domain)."""

from __future__ import annotations

from dataclasses import MISSING, dataclass, field, fields, replace
from typing import Any, Optional

from . import config as C
from .clients import OPENAI_URL
from .const import ARMED_STATES
from .lang import DEFAULT_MESSAGES
from .prompts import LANGUAGES
from .retention import Retention

__all__ = ["Node", "SCHEMA", "node_at", "nodes", "leaves", "LIVE", "schema_json"]


@dataclass(frozen=True)
class Node:
    key: str  # its key in its mapping
    path: str  # from the top: "alarm.entry"
    kind: str  # see the module's docstring
    help: str = ""
    default: Any = None  # shown when unset (JSON-able; None: none)
    unit: str = ""
    apply: str = "restart"  # config.APPLY
    info: dict = field(default_factory=dict)  # lo, hi, gt; choices; domain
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
        out["apply"] = self.apply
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
                default=_jsonable(default), unit=md["unit"], apply=md["apply"], info=info,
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


def _section(path: str, help: str, children: tuple, *, optional: bool = False, required: bool = False,
             nullable: bool = False) -> Node:
    return Node(key=path.rsplit(".", 1)[-1], path=path, kind="section", help=help, children=children, optional=optional,
                required=required, nullable=nullable)


def _node(path: str, kind: str, help: str, **kw: Any) -> Node:
    return Node(key=path.rsplit(".", 1)[-1], path=path, kind=kind, help=help, **kw)


def _secs(path: str, help: str, default: int, *, lo: float = 1, apply: str = "restart") -> Node:
    return _node(path, "int", help, default=default, unit="s", info={"lo": lo}, apply=apply)


_ZONES_HELP = (
    "The house, one zone per place: {key: {…}}. A zone's key names its presence sensor, its capture folder and its "
    "panel card: don't rename one lightly. In each zone, all optional:\n"
    "- area: the Home Assistant area whose lights belong here (default: the key); name; icon.\n"
    "- night: full (alarm sound and checks, the default), check (checks, no sound), \"off\" (someone sleeps here).\n"
    "- check, summary (default true): its camera is checked during the alarm, its pictures go to the summaries; "
    "note: told to the vision model in those checks.\n"
    "- camera: {image, hd, ping, led, capture, privacy: {switch, preset_select, private_preset, normal_preset, "
    "normal_when}, recordings, timeouts: {direct, hd, hd_hold}}.\n"
    "- contacts: its doors and windows, [{entity, name, main}]. name is said in the messages; main: true for a main "
    "door (the entry countdown), the others alarm at once while away.\n"
    "- sirens: switch.<id>_alarm (a Zigbee2MQTT siren, or {entity, duration, melody, volume} to name its "
    "entities), siren.*, or media_player.* (a speaker playing the alarm sound).\n"
    "- speakers: [{entity, volume}] for the spoken messages.\n"
    "- sensors: [{entity, kind: person | motion, check: true | trust | record | false, stuck_reload, event_only}].")

_SOUND_HELP = {  # the keys of config.py's _ZIGBEE_SOUND, _SPEAKER_SOUND, _SIREN_SOUND readers
    "melody": ("The melody's number on the Zigbee siren.", ""),
    "volume": ("The Zigbee siren's volume.", ""),
    "duration": ("How long the siren sounds by itself (Vigie switches it on again before the end, but at night).", "s"),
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
                    info={"lo": 0, "hi": 600}) for k, d in (("away", 90), ("night", 0), ("vacation", 90)))


def _vision(provider: str) -> Node:
    help = ("The vision model, through Google's Gemini API." if provider == "gemini" else
            "The vision model, through any OpenAI-compatible API (a local server included).")
    url = (_node("openai.url", "text", "The API's base URL (…/v1).", default=OPENAI_URL),) if provider == "openai" else ()
    return _section(provider, help + " One of gemini and openai at most; without one, sensors use check: trust or "
                    "record and there are no camera checks or summaries.", url + (
        _node(f"{provider}.api_key", "text", "The API key (!secret <key>)."),
        _node(f"{provider}.fast", "yaml", "The person check's first opinion: model names, tried in order.",
              widget="list"),
        _node(f"{provider}.strong", "yaml", "The alarm's camera checks, the garden watch, double checks and "
              "summaries: model names, tried in order.", widget="list"),
    ), optional=True)


_RETENTION_HELP = {
    "full": "Every captured image is kept this long.",
    "thin_every": "Then one image per camera this often…",
    "thin_until": "…until this age; older capture images go (but an incident's or event's).",
    "keep": "An incident's or an event's pictures, and the journal, are kept this long.",
    "recordings": "The cameras' own recordings and their events. At most keep.",
    "visit": "A visit's record. Between full and keep.",
}
_RETENTION = tuple(_secs(f"retention.{f.name}", _RETENTION_HELP[f.name], getattr(Retention(), f.name))
                   for f in fields(Retention))


def _hint(nodes: tuple, key: str, **info: Any) -> tuple:
    """The nodes, `key`'s with more info (suggest…)."""
    return tuple(replace(n, info={**n.info, **info}) if n.key == key else n for n in nodes)


def _kind(nodes: tuple, **kinds: str) -> tuple:
    """The nodes, with the kind given for a key whose reader doesn't say it."""
    return tuple(replace(n, kind=kinds[n.key]) if n.key in kinds else n for n in nodes)


_Z = "zones.*"
_CONTACT_CLASSES = "binary_sensor[door,window,opening,garage_door]"
_ZONE = Node(key="", path=_Z, kind="section", children=(
    *_hint(_kind(_fields(C.Zone, _Z), area="area", name="text", icon="text", night="choice"), "night",
           choices=["full", "check", "off"], show={"false": "off", "true": "full"}),
    _section(f"{_Z}.camera", "Its camera, at most one.", (
        *_hint(_fields(C.Camera, f"{_Z}.camera"), "image", suggest=["camera"]),
        _section(f"{_Z}.camera.privacy", "Its shutter: driven by Vigie (closed while disarmed), or only read.",
                 _hint(_fields(C.PrivacyCam, f"{_Z}.camera.privacy"), "switch", suggest=["switch"]), optional=True),
        _node(f"{_Z}.camera.recordings", "yaml", "The camera's own uploads, shown as traces: a folder, or {path, "
              "folders, time} (strftime patterns of its day sub-folders and file names)."),
        _section(f"{_Z}.camera.timeouts", "For cameras slow to open a stream.",
                 _fields(C.Camera, f"{_Z}.camera.timeouts", part="timeouts")),
    ), optional=True),
    _node(f"{_Z}.contacts", "yaml", "Its doors and windows. A main door starts the entry countdown; the others alarm "
          "at once while away.", default=[], item=Node(key="", path=f"{_Z}.contacts[]", kind="section", children=(
              _node(f"{_Z}.contacts[].entity", "entity", "The contact (binary_sensor, on: open).", required=True,
                    info={"domain": "binary_sensor", "suggest": [_CONTACT_CLASSES]}),
              _node(f"{_Z}.contacts[].name", "text", "Said in the messages (\"{label} open\").", required=True),
              _node(f"{_Z}.contacts[].main", "bool", "A main door: the entry countdown.", default=False),
          )), widget="list"),
    _node(f"{_Z}.sensors", "yaml", "Its presence sensors: traces on the timeline; with check, they start the "
          "camera's person check while armed.", default=[], widget="list", item=Node(
              key="", path=f"{_Z}.sensors[]", kind="section", info={"short": "entity"}, children=_hint(
                  _fields(C.Sensor, f"{_Z}.sensors[]", check=_node(
                      f"{_Z}.sensors[].check", "choice", "What turning on does while armed: llm (the vision model "
                      "checks the camera's pictures), trust (the detection alarms by itself), record (pictures and "
                      "a notification, no alarm). Empty: a trace only.",
                      info={"choices": ["llm", "trust", "record"], "show": {"true": "llm", "false": ""},
                            "keep": {"llm": True}})),
                  "entity", suggest=["binary_sensor[motion,occupancy,presence]"]))),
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
ZONE_KEYS = ("camera", "contacts", "sensors", "sirens", "speakers")  # read by _zones by hand


def _item(path: str, kind: str, help: str = "", **kw: Any) -> Node:
    """A list's item: one field."""
    return Node(key="", path=f"{path}[]", kind=kind, help=help, **kw)


def _record(path: str, children: tuple) -> Node:
    """A list's item: a mapping, one field per key."""
    return Node(key="", path=f"{path}[]", kind="section", children=children)


_MODEL = "A model name."
_ITEMS: dict[str, Node] = {  # the lists edited item by item, by path
    "alarm.codes": _record("alarm.codes", _fields(C.AlarmCode, "alarm.codes[]", visitor=_node(
        "alarm.codes[].visitor", "yaml", "A visitor's code: starts a visit instead of disarming, for at least this "
        "many seconds (60 to 86400), or true: while there is activity. Empty: a resident's code.", widget="scalar"))),
    "notify.targets": _item("notify.targets", "text", "notify.mobile_app_<phone>, or a script.*"),
    "entry.warnings": _record("entry.warnings", (
        _node("entry.warnings[].before", "int", "Said this long before the end of the countdown.", unit="s",
              info={"lo": 1, "hi": 3600}, required=True),
        _node("entry.warnings[].message", "text", "What is said.", required=True),
    )),
    "arming.residents": _item("arming.residents", "entity", info={"domain": list(C.PRESENCE_DOMAINS)}),
    "triggered.check_backoff": _item("triggered.check_backoff", "decimal", unit="s", info={"lo": 5, "hi": 600}),
    "lights.exclude": _item("lights.exclude", "text", "light.<id>, or *<suffix>"),
    "lights.ignore_automations": _item("lights.ignore_automations", "entity", info={"domain": "automation"}),
    "vacation.when": _item("vacation.when", "choice", info={"choices": list(ARMED_STATES)}),
    **{f"{p}.{k}": _item(f"{p}.{k}", "text", _MODEL) for p in ("gemini", "openai") for k in ("fast", "strong")},
    "whatsapp.alert_chats": _item("whatsapp.alert_chats", "text", "A group id (…@g.us)"),
    "whatsapp.visitor_chats": _item("whatsapp.visitor_chats", "text", "A chat id (…@g.us or …@c.us)"),
}


_PRESENCE = list(C.PRESENCE_DOMAINS)
_DICTS: dict[str, tuple[dict, Node]] = {  # the dictionaries edited key by key: (how a key is picked, the value)
    "messages": ({"kind": "choice", "choices": list(DEFAULT_MESSAGES["en"]), "defaults": DEFAULT_MESSAGES},
                 _item("messages", "longtext", "What is said ({label}: a contact's name).")),
    "visitors.devices": ({"kind": "entity", "domain": _PRESENCE}, _item("visitors.devices", "text", "Its name in the "
                                                                         "journal and the notifications.")),
    "tts.options": ({"kind": "text"}, _item("tts.options", "yaml", "A value (a text, a number…).", widget="scalar")),
}


def _with_items(nodes: tuple) -> tuple:
    """The nodes, each list of _ITEMS with its item, each dictionary of _DICTS with its keys and value."""
    def one(n: Node) -> Node:
        if n.path in _ITEMS:
            return replace(n, item=_ITEMS[n.path], widget="list")
        if n.path in _DICTS:
            keys, value = _DICTS[n.path]
            return replace(n, item=value, widget="dict", info={**n.info, "keys": keys})
        return replace(n, children=_with_items(n.children)) if n.children else n
    return tuple(one(n) for n in nodes)


SCHEMA: tuple[Node, ...] = _with_items((
    _section("alarm", "Vigie as the alarm: delays and codes.",
             _fields(C.AlarmCore, "alarm", exit=_section("alarm.exit", "Exit delay by armed mode.", _EXIT)),
             required=True),
    _section("notify", "Phone notifications: each one goes to every target, with Android's and iOS's fields.",
             _fields(C.NotifyTargets, "notify"), required=True),
    _node("language", "choice", "The language of the notifications, WhatsApp, entity states, the journal, the "
          "spoken messages' defaults and the summaries.", default="en", info={"choices": list(LANGUAGES)}),
    _node("zones", "yaml", _ZONES_HELP, widget="keyed", item=_ZONE, required=True),
    _section("tts", "Spoken messages.", _fields(C.Tts, "tts"), required=True),
    _node("blinds", "entity", "A cover closed when the alarm goes off.", info={"domain": "cover"}),
    _section("sounds", "How each kind of siren makes the alarm and the entry chime.", _SOUNDS),
    _section("entry", "The entry countdown's courtesy (main doors while away).", _fields(C.Entry, "entry"),
             required=True),
    _section("night", "Night mode (armed night).", _fields(C.Night, "night")),
    _section("arming", "Who lives here: automatic arming and disarming.", _fields(C.Arming, "arming")),
    _section("visitors", "Visits and visitor mode.", _fields(C.Visitors, "visitors")),
    _section("triggered", "The alarm going off.", _fields(C.Triggered, "triggered")),
    _section("capture", "Images of every camera, all the time (the local evidence).", _fields(C.Capture, "capture")),
    _section("retention", "How long pictures and journal entries are kept (the purge runs every hour).", _RETENTION),
    _section("storage", "Where Vigie keeps its pictures.", _fields(C.Storage, "storage")),
    _section("entrance_light", "A light turned on when a main door opens after dark.",
             _fields(C.EntranceLight, "entrance_light")),
    _section("garden", "The garden watch: someone in the garden while armed. Absent: no garden watch.",
             _fields(C.Garden, "garden") + (
                 _node("garden.warning_volume", "float", "The garden speakers' volume for the warning message.",
                       default=1.0, info={"lo": 0, "hi": 1}),), optional=True),
    _section("tamper", "Tampering alerts.", _fields(C.Tamper, "tamper")),
    _section("lights", "Lights during the alarm.", _fields(C.Lights, "lights")),
    _section("vacation", "Presence simulation while away (docs/modes.md).", (
        _node("vacation.when", "yaml", "The armed states it runs in (default: armed_vacation).", widget="list",
              default=["armed_vacation"]),
        _node("vacation.scenarios", "yaml", "The scenarios: [{name, …}] (docs/modes.md).", widget="list"),
    ), optional=True),
    _section("person_check", "The person check by the vision model.", _fields(C.PersonCheck, "person_check")),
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
    _section("google_assistant", "Google Assistant sees alarm_control_panel.vigie_google: \"disarm\" with the PIN "
             "starts a visit, \"arm\" ends it. Absent: no Google entity.", (
                 _node("google_assistant.pin_secret", "text", "The secrets.yaml key of the PIN (also "
                       "google_assistant's secure_devices_pin).", default="google_alarm_pin"),), optional=True),
    _node("messages", "yaml", "Spoken messages that differ from the defaults: {key: text}. Only {label} (a "
          "contact's name) is available."),
))


def _walk(nodes: tuple) -> list[Node]:
    out = []
    for n in nodes:
        out.append(n)
        out.extend(_walk(n.children))
    return out


_ALL = {n.path: n for n in _walk(SCHEMA)}


def node_at(path: str) -> Optional[Node]:
    return _ALL.get(path)


def nodes() -> list[Node]:
    """Every node, sections included, each before its children."""
    return list(_ALL.values())


def leaves() -> list[Node]:
    """Every node with a value (not a section)."""
    return [n for n in _ALL.values() if n.kind != "section"]


LIVE = frozenset(n.path for n in leaves() if n.apply == "live")  # applied at once by a save (settings.py)


def schema_json() -> list[dict]:
    return [n.to_json() for n in SCHEMA]

