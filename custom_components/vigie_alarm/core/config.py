"""The configuration -> Config, with every check done at startup.

Each section is a frozen dataclass whose fields say how the configuration sets them: `_opt(default, reader)` (or
`field(metadata=_m(reader))` for a field without a default) declares the key, its default, how its value is
read and checked (`_n(...)`: the one way to read a number, with its bounds) and, when it differs from the
field's name, its yaml name. `_section` / `_read` read a mapping from these declarations: its keys are those
fields' (plus a parser's `extra` keys, the sub-mappings it reads itself), so any other key is an error.
A check that refuses what a public release accepted goes through core/tolerance.py's `stricter`: a start only warns.
Fields without a reader are built by the parsers (views of the zones, computed values). Checks across keys
or sections are in the parsers and in _validate().

A key whose `unit` is a time (core/durations.py's PLAIN) takes a duration with its unit too: 20 min, 45 d.

The same declarations describe each key to the settings editor (core/schema.py): `help` its text, `unit`,
and the reader's `kind` (a _Read: number, text, entity…; any other reader
is edited as YAML)."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, fields, replace
from typing import Any, Callable, Iterable, Literal, Optional, TypeVar, Union, cast

from . import durations
from .clients import OPENAI_URL
from .const import ARMED_AWAY, ARMED_HOME, ARMED_NIGHT, ARMED_VACATION, FULL_NIGHT, GARDEN_SPEAKER, NIGHT_MODES

# The alarm sound files shipped in the component (sounds/, served at SOUNDS_URL by panel.py): 5 min, 8 kHz mono
# (what a typical camera speaker gets).
SOUNDS_URL = "/vigie_alarm_static/sounds"
DEFAULT_CAMERA_SOUND = {"loud": f"{SOUNDS_URL}/alarm_loud.wav", "quiet": f"{SOUNDS_URL}/alarm_quiet.wav",
                        "length": 300}
from .prompts import (DEFAULT_CAMERA_CHECK_PROMPT, DEFAULT_GARDEN_NOTE, DEFAULT_PERSON_PROMPT,
                      DEFAULT_SUMMARY_PROMPT, LANGUAGES, PROMPT_FIELDS)
from .commands import Say
from .lang import DEFAULT_MESSAGES, tr
from .messages import (SAMPLE, SPEAKER_GARDEN, SPOKEN, MessageError, NotifySetting, Spoken, Timing,
                       parse_messages, parse_notifications, timing_text)
from .cam_ping import HOST_RE
from .recordings import DEFAULT_FOLDERS, DEFAULT_TIME, FOLDER_DIRECTIVES, check_time_format
from .tolerance import stricter, tolerating
from .vacation import Vacation, VacationError, parse_vacation


SIREN_UNKNOWN = 300  # s: a siren.* whose duration isn't written may stop by itself after it
SIREN_REFRESH_MIN = 5  # s
MAX_TIMELINE_HOURS = 48  # the camera history (HISTORY_SIZE events) rarely reaches further back


class ConfigError(ValueError):
    """Invalid configuration."""


# --------------------------------------------------------------------------- reading a value

_Reader = Callable[[Any, str], Any]  # (the configuration's value, "section.key") -> the field's value; None: its default

_DEC = "decimal"  # a _num kind: decimals allowed, a whole number stays an int (capture.every: 10 or 3.3)


class _Read:
    """A reader that also says how the settings editor shows its value: `kind` (int, float, decimal, text,
    longtext, bool, choice, entity, time) and `info` (lo, hi, gt; choices; domain; secret). A plain function reader
    is edited as YAML."""

    def __init__(self, fn: _Reader, kind: str, **info: Any) -> None:
        self.fn, self.kind, self.info = fn, kind, {k: v for k, v in info.items() if v is not None}

    def __call__(self, v: Any, where: str) -> Any:
        return self.fn(v, where)


def _num(value: Any, where: str, *, kind: Any = int, lo: Optional[float] = None, hi: Optional[float] = None,
         gt: Optional[float] = None) -> Any:
    """The one way to read a number. `kind`: int (a whole number), float, or _DEC. Bounds: lo <= v <= hi,
    v > gt. A boolean, a null or a non-finite value is never a number."""
    v: Any = None
    if not isinstance(value, bool):
        try:
            if kind is int:
                v = (int(value) if value.is_integer() else None) if isinstance(value, float) else int(value)
            else:
                v = float(value)
                v = v if math.isfinite(v) else None
        except (TypeError, ValueError, OverflowError):
            v = None
    if v is None:
        raise ConfigError(f"{where}: expected {'a whole number' if kind is int else 'a number'}, got {value!r}")
    if kind == _DEC and v == int(v):
        v = int(v)
    if (lo is not None and v < lo) or (hi is not None and v > hi) or (gt is not None and not v > gt):
        if lo is not None and hi is not None:
            rule = f"between {lo} and {hi}"
        else:
            rule = " and ".join(r for r in (gt is not None and f"> {gt}", lo is not None and f">= {lo}",
                                            hi is not None and f"<= {hi}") if r)
        raise ConfigError(f"{where}: must be {rule}, got {value!r}")
    return v


def _n(kind: Any = int, *, lo: Optional[float] = None, hi: Optional[float] = None,
       gt: Optional[float] = None) -> _Read:
    """A number reader (_num), its bounds declared with the key."""
    return _Read(lambda v, where: _num(v, where, kind=kind, lo=lo, hi=hi, gt=gt),
                 "int" if kind is int else "float" if kind is float else "decimal", lo=lo, hi=hi, gt=gt)


def _timed(read: _Reader, unit: str) -> _Reader:
    """`read`, given a duration ("20 min") as a number in the key's own `unit` when that is a time."""
    if unit not in durations.PLAIN:
        return read

    def fn(v: Any, where: str) -> Any:
        if isinstance(v, str) and v.strip() and not durations.written(v):
            try:
                float(v)
            except ValueError:
                raise ConfigError(f"{where}: a duration, like 30 s, 20 min, 2 h or 45 d, got {v!r}") from None
        n, info = durations.plain(v, unit), read.info if isinstance(read, _Read) else {}
        if durations.written(v):  # out of bounds: said as it was written
            lo, hi = (info.get(k) for k in ("lo", "hi"))
            if (lo is not None and n < lo) or (hi is not None and n > hi):
                a, b = (None if x is None else durations.text(x, unit) for x in (lo, hi))
                raise ConfigError(f"{where}: must be " + (f"between {a} and {b}" if a and b else f"at least {a}" if a else f"at most {b}")
                                  + f", got {v}")
        return read(n, where)
    return _Read(fn, read.kind, **read.info) if isinstance(read, _Read) else fn


def _m(read: _Reader, *, yaml: str = "", part: str = "", required: bool | str = False, help: str = "",
       unit: str = "", kind: str = "") -> dict:
    """A field's configuration metadata: its reader; `yaml` its key when not the field's name; `part` the
    sub-mapping it is in ("": the section itself); `required` a falsy or absent value is an error (a str:
    the error's text). For the editor: `help`, `unit`, `kind` (instead of the reader's)."""
    return {"read": _timed(read, unit), "yaml": yaml, "part": part, "required": required, "help": help, "unit": unit,
            "kind": kind}


def _opt(default: Any, read: _Reader, *, yaml: str = "", part: str = "", required: bool | str = False,
         help: str = "", unit: str = "", kind: str = "") -> Any:
    """A field set by the configuration, with its default (see _m)."""
    return field(default=default, metadata=_m(read, yaml=yaml, part=part, required=required, help=help, unit=unit,
                                                kind=kind))


_text = _Read(lambda v, where: None if v is None or v == "" else str(v), "text")
_secret_text = _Read(_text.fn, "text", secret=True)  # the journal never says it


def _str_fn(v: Any, where: str) -> str:
    """A text that may be empty but not null."""
    if v is None:
        raise ConfigError(f"{where}: expected a text, got None")
    return str(v)


_str = _Read(_str_fn, "text")


def _flag_fn(v: Any, where: str) -> Optional[bool]:
    """true or false, nothing else: a text ("false") would count as true. Empty: the default."""
    if v is None or v == "":
        return None
    if not isinstance(v, bool):
        stricter(ConfigError(f"{where}: true or false, got {v!r}"),
                 f"{where}: a text or a number, so it counts as {'true' if v else 'false'}: write true or false, without quotes")
    return bool(v)


_flag = _Read(_flag_fn, "bool")


def _raw(v: Any, where: str) -> Any:
    return v


def _entities(suffixes: bool = False) -> _Reader:
    """Entities, a list or one alone -> a tuple (empty entries dropped). `suffixes`: also "*<suffix>"; never "*"
    alone, every entity."""
    rule = r"[a-z0-9_]+\.[a-z0-9_]+" + (r"|\*[a-z0-9_.]+" if suffixes else "")

    what = "an entity" + (" or *suffix" if suffixes else "")

    def read(v: Any, where: str) -> tuple:
        out = tuple(x for x in (v if isinstance(v, (list, tuple)) else [v]) if x not in (None, ""))
        for x in out:
            if not isinstance(x, str) or not re.fullmatch(rule, x):
                err = ConfigError(f"{where}: {x!r} is not {what}")
                if v and not isinstance(v, (list, tuple, dict, str)):
                    raise err
                stricter(err, f"{where}: something in it is not {what}" + (
                    ': "*" leaves out every light' if suffixes and x == "*" else ", so it has no effect") + ": write entities only")
        # what isn't a text can't be compared with an entity; a mapping's keys were read as its entities
        return tuple(x for x in (v if isinstance(v, dict) else out) if isinstance(x, str))
    return read


def _entity(value: Any, domain: str, where: str, required: bool = False) -> Optional[str]:
    if value in (None, ""):
        if required:
            raise ConfigError(f"{where}: missing")
        return None
    if not str(value).startswith(domain + "."):
        raise ConfigError(f"{where}: {value} is not a {domain}")
    return str(value)


def _ent(domain: str) -> _Read:
    return _Read(lambda v, where: _entity(v, domain, where), "entity", domain=domain)


def _hhmm_fn(v: Any, where: str) -> Optional[str]:
    if v is None:
        return None
    txt = str(v)
    parts = txt.split(":")
    if len(parts) < 2 or not all(p.isdigit() for p in parts[:2]) or not (0 <= int(parts[0]) < 24 and 0 <= int(parts[1]) < 60):
        raise ConfigError(f"{where}: expected HH:MM, got {v}")
    return f"{int(parts[0]):02d}:{int(parts[1]):02d}"


_hhmm = _Read(_hhmm_fn, "time")


def _day_spans(v: Any, where: str) -> tuple:
    """[HH:MM-HH:MM, …] -> ((from, to), …) in seconds of the day; a span may go past midnight."""
    out = []
    for i, x in enumerate(v if isinstance(v, (list, tuple)) else [v]):
        ends = [p.strip() for p in str(x).split("-")]
        if len(ends) != 2 or not all(re.fullmatch(r"\d{1,2}:\d{2}", p) for p in ends):
            raise ConfigError(f"{where}[{i}]: expected HH:MM-HH:MM, got {x!r}")
        a, b = (sum(int(n) * k for n, k in zip(str(_hhmm_fn(p, f"{where}[{i}]")).split(":"), (3600, 60))) for p in ends)
        if a == b:
            raise ConfigError(f"{where}[{i}]: it starts and ends at the same time")
        out.append((a, b))
    return tuple(out)


def _choice(*options: str) -> _Read:
    def read(v: Any, where: str) -> str:
        if str(v) not in options:
            raise ConfigError(f"{where}: one of {', '.join(options)}, got {v!r}")
        return str(v)
    return _Read(read, "choice", choices=options)


def _maybe(read: _Reader) -> _Reader:
    """`read`, a null being no value (the default)."""
    fn = lambda v, where: None if v is None else read(v, where)  # noqa: E731
    return _Read(fn, read.kind, **read.info) if isinstance(read, _Read) else fn


def _mapping(raw: Any, where: str, keys: Any) -> dict:
    """A configuration mapping (null: empty) whose keys are among `keys`: any other is a typo, an error."""
    if raw is None:
        return {}
    keys = list(keys)
    if not isinstance(raw, dict):
        raise ConfigError(f"{where}: expected a mapping of {', '.join(keys)}")
    unknown = sorted(set(map(str, raw)) - set(keys))
    if unknown:
        # `code:"…"` without a space is one long key: its value isn't said, it may be a secret
        glued = any(":" in k for k in unknown)
        raise ConfigError(f"{where or 'the configuration'}: unknown key(s) "
                          + ", ".join(k.split(":")[0] + ":…" if ":" in k else k for k in unknown)
                          + (" (a space is missing after the colon)" if glued else ""))
    return raw


def _spec(of: Any, part: str = "") -> dict[str, tuple[str, _Reader, bool | str]]:
    """yaml key -> (field name, reader, required): a dataclass's fields with a reader in `part`, or a
    {key: reader} dict (a mapping without a dataclass, read into a dict)."""
    if isinstance(of, dict):
        return {k: (k, r, False) for k, r in of.items()}
    return {(f.metadata["yaml"] or f.name): (f.name, f.metadata["read"], f.metadata["required"])
            for f in fields(of) if "read" in f.metadata and f.metadata["part"] == part}


def _read(of: Any, raw: Any, where: str, *, part: str = "", extra: tuple = (),
          defaults: Optional[dict] = None) -> dict:
    """The values of a configuration mapping, by field name: those it sets, and `defaults` (computed ones) for
    those it doesn't; the others are left to the dataclass's defaults. `extra`: keys the caller reads."""
    spec = _spec(of, part)
    raw = _mapping(raw, where, [*spec, *extra])
    out = dict(defaults or {})
    for key, (name, read, required) in spec.items():
        if required and not raw.get(key):
            raise ConfigError(f"{where}.{key}: {required if isinstance(required, str) else 'missing'}")
        if key in raw:
            value = read(raw[key], f"{where}.{key}")
            if value is not None:
                out[name] = value
    return out


_T = TypeVar("_T")


def _section(cls: type[_T], raw: Any, where: str, *, extra: tuple = (), defaults: Optional[dict] = None,
             **given: Any) -> _T:
    """A section's dataclass from its mapping (_read); `given`: the fields the parser builds."""
    return cast(Any, cls)(**_read(cls, raw, where, extra=extra, defaults=defaults), **given)


# --------------------------------------------------------------------------- config


WATCH_SITUATIONS = ("disarmed", "home_and_night", "away", "vacation", "visit")  # privacy.watch_during's values
WATCH_DEFAULT = ("home_and_night", "away", "vacation", "visit")  # without home_and_night in a `night: off` zone


def _watch_fn(v: Any, where: str) -> Optional[tuple]:
    if v is None:
        return None  # the default
    items = v if isinstance(v, (list, tuple)) else [v]
    bad = [str(x) for x in items if str(x) not in WATCH_SITUATIONS]
    if bad:
        raise ConfigError(f"{where}: a list among {', '.join(WATCH_SITUATIONS)}, got {', '.join(bad)}")
    return tuple(x for x in WATCH_SITUATIONS if x in [str(i) for i in items])


@dataclass(frozen=True)
class PrivacyCam:
    """A camera's privacy (`camera.privacy`). It watches in the situations of `watch_during` (core/privacy.py's
    `watch_situation`) and during every alarm, and is private the rest of the time, while house privacy is on; house privacy off, it always
    watches. `auto` false: Vigie never makes it private or opens it on its own (the panel's button and its switch
    still do). With a shutter (`switch`), Vigie closes and opens it; without one (`logical`), Vigie keeps the
    camera private itself with its own switch (`switch.vigie_<zone>_privacy`, `logical_switch`): Vigie takes and
    shows no image, Frigate doesn't record it. Either way, no image is asked while it is private."""
    key: str
    switch: Optional[str] = _opt(None, _ent("switch"),
                                 help="The camera's privacy switch: on closes its shutter. Empty: no shutter; Vigie "
                                      "keeps the camera private itself (Vigie takes and shows no image, Frigate doesn't "
                                      "record it).")
    watch_during: tuple = _opt(WATCH_DEFAULT, _watch_fn,
                               help="When the camera watches, among disarmed, home_and_night (home mode and night "
                                    "mode), away, vacation and visit (a visit while armed); it is private the rest of "
                                    "the time. It always watches while an alarm, a fire or a leak goes on. During the "
                                    "exit delay it follows the mode being armed, during the entry countdown the armed "
                                    "mode. Default: home_and_night, away, vacation, visit; without home_and_night when "
                                    "the zone is night: off (someone sleeps there). With disarmed in it, it is never "
                                    "private.")
    auto: bool = _opt(True, _flag,
                      help="Vigie makes the camera private or not after `watch_during`. false: never on its own; the "
                           "panel's button, its switch or your automations do it. Left private, it stays so even during "
                           "an alarm.")
    preset_select: Optional[str] = _opt(None, _ent("select"),
                                        help="A select of the camera's position presets: it moves to `private_preset`"
                                             " before going private, to `normal_preset` when it starts watching.")
    private_preset: Optional[str] = _opt(None, _raw, kind="text",
                                         help="The preset it goes to before going private (none: it doesn't move).")
    normal_preset: str = _opt("Normal", _text,
                              help="The preset it goes back to when it starts watching.")
    logical: bool = False  # no shutter: `switch` is Vigie's own (logical_switch)


def logical_switch(key: str) -> str:
    """The switch Vigie makes for a camera it keeps private itself (no shutter)."""
    return f"switch.vigie_{key}_privacy"


@dataclass(frozen=True)
class FrigateCam:
    """A camera's continuous footage kept by a Frigate video recorder (`camera.frigate`), read through Frigate's
    integration: the panel's footage line and player, and a copy of each incident's footage. `camera` None: the
    Frigate name of the zone's `image` entity, found at startup (frigate.py)."""
    key: str
    camera: Optional[str] = _opt(None, _text,
                                 help="The camera's name in Frigate. Empty: the name of the `image` entity, when that "
                                      "entity is Frigate's.")
    copy: bool = _opt(True, _flag,
                      help="Keep an incident's footage in Vigie's storage and its Drive folder, deleted with the incident "
                           "(Frigate deletes its own sooner): Frigate's files, as they come.")
    files: str = _opt("/media/frigate/recordings", _text,
                      help="Frigate's recordings folder, as Home Assistant sees it. Not there (Frigate on another "
                           "machine): clips asked from Frigate once the incident is over.")
    before: int = _opt(60, _n(lo=0, hi=600), unit="s",
                       help="The copy starts this long before the incident.")
    max: int = _opt(1800, _n(lo=60, hi=7200), unit="s",
                    help="At most this much footage copied per incident and camera (its first minutes).")
    pause_in_privacy: bool = _opt(True, _flag,
                                  help="Frigate stops recording the camera while it is private and records again when "
                                       "it leaves privacy. Vigie then owns the camera's Frigate recordings switch: it "
                                       "keeps it on whenever the camera isn't private.")
    events: bool = _opt(False, _flag,
                        help="Frigate's detections (its review items) become this camera's events, as traces: on its "
                             "timeline with Frigate's thumbnail, ▶ playing its footage. Needs detection on in Frigate.")


@dataclass(frozen=True)
class Camera:
    """A zone's camera (`zones.<key>.camera`). Its key is the zone's; `night` and `note` are the
    zone's settings, copied here for the code that works per camera."""
    key: str  # the zone's key in the configuration (living_room, garden…)
    image: str = field(metadata=_m(_ent("camera"), required=True,
                                   help="The camera entity used for still images (the fast one)."))
    night: str = "full"  # the zone's: at night full (alarm sound + checks), silent (checks only), off (neither)
    host: Optional[str] = _opt(None, _text,
                               help="The camera's address (IP or name): Vigie pings it, for the tampering alerts and "
                                    "the camera's health. Empty: the address its integration uses, when it has one "
                                    "for this camera alone.")
    ping: Union[str, Literal[False], None] = _opt(
        None, _Read(lambda v, where: False if v is False else _entity(v, "binary_sensor", where), "entity",
                    domain="binary_sensor", show={"false": "false"}, keep={"false": False}, off="Off: never pinged"),
        help="A binary_sensor saying whether the camera answers, used for the tampering alerts instead of Vigie's own "
             "ping. false: Vigie doesn't ping the camera, nor tells when it stops answering (one on battery, that sleeps).")
    signal: Optional[str] = _opt(None, _ent("sensor"),
                                 help="A sensor of the camera's Wi-Fi signal, in dBm: shown in its health.")
    hd: Optional[str] = _opt(None, _ent("camera"),
                             help="The full-resolution camera entity (opens a stream for each frame): the HD frames. "
                                  "Optional.")
    fallback: Optional[str] = _opt(None, _ent("camera"),
                                   help="Another camera entity for the same view, used when `image` fails or is frozen: "
                                        "e.g. the camera's own snapshot, when `image` is a video recorder's. It is asked in "
                                        "turn with the HD frames.")
    frozen: Optional[bool] = _opt(None, _flag, help="Refuse a still image that stays the same for 5 s: an old one, served "
                                  "by a video recorder that lost the camera. Empty: only when `image` is Frigate's. "
                                  "false: never, for a camera whose still images change slowly.")
    capture: bool = _opt(True, _flag,
                         help="Capture this camera's images all the time (the local evidence).")
    every: Optional[float] = _opt(None, _n(_DEC, gt=0, hi=30), unit="s",
                                  help="This camera's image interval (at most 30 s, so its timeline bands stay "
                                       "whole), instead of `capture.every`. Empty: the global one.")
    hd_every: Optional[float] = _opt(None, _n(_DEC, gt=0), unit="s",
                                     help="This camera's HD frame interval, instead of `capture.hd_every`. Empty: "
                                          "the global one.")
    alarm: bool = _opt(True, _flag,
                       help="false: this camera isn't part of the alarm, e.g. one that sees the street. While the alarm goes off, "
                            "the vision model doesn't look at it, its pictures aren't in the incident's summaries, and someone "
                            "it sees doesn't make a visit last longer. It still records, its pictures are still evidence, "
                            "and Vigie still tells when it is lost.")
    separate_queues: Optional[bool] = _opt(None, _flag,
                                           help="The still images don't come from the camera itself (e.g. a video recorder's "
                                                "latest frame): still images and HD frames each wait in their own queue, so "
                                                "an HD frame being taken never delays a still image. Empty: only when `image` "
                                                "is Frigate's.")
    live: Optional[str] = _opt(None, _choice("captures", "image", "hd"),
                               help="What the panel's live view of this camera shows: captures (Vigie's images), image (the "
                                    "live video of the `image` entity) or hd (that of the `hd` entity: one more stream opened "
                                    "on the camera while it is watched, which may slow its HD frames). Without that entity, "
                                    "or while its video is down: the captures. Empty: image when `image` is Frigate's, "
                                    "else captures.")
    note: str = ""  # told to Gemini in the camera checks (what the camera sees, who is normal there)
    led: Optional[str] = _opt(None, _ent("switch"),
                              help="A switch of the camera's indicator LED: on while the alarm is pending or "
                                   "triggered.")
    privacy_switch: Optional[str] = None  # privacy.switch: no image is asked while it is on
    recordings: Optional[str] = None  # folder of the camera's own uploads (`recordings.path`): shown as traces
    recordings_folders: str = DEFAULT_FOLDERS  # their day sub-folders (strftime; "": none)
    recordings_time: str = DEFAULT_TIME  # the start time in their file names (strftime)
    recordings_reindex: bool = False  # each new clip rewritten with its index first (recordings.py `_reindex`)
    recordings_events: str = "recording"  # what each becomes: "recording", "person" or "motion" events; "": footage only, no event
    frigate: Optional[FrigateCam] = None  # camera.frigate: its continuous footage in Frigate (None: none)
    # camera.timeouts (s), tuned for cameras slow to open a stream (capture.py's docstring): a still image given up after
    # `direct` (before the camera integration's own fallback at 4 s opens a whole stream); an HD frame after `hd`, then
    # watched `hd_hold` more (its RTSP session isn't closed): no HD frame of that camera meanwhile.
    direct_timeout: float = _opt(3, _n(_DEC, gt=0), yaml="direct", part="timeouts", unit="s",
                                 help="A still image is given up after this long.")
    hd_timeout: float = _opt(8, _n(_DEC, gt=0), yaml="hd", part="timeouts", unit="s",
                             help="An HD frame is given up after this long.")
    hd_hold: float = _opt(20, _n(_DEC, gt=0), part="timeouts", unit="s",
                          help="After a given-up HD frame, no other HD frame of this camera for this long (its stream"
                               " isn't closed yet).")


@dataclass(frozen=True)
class Contact:
    """A door or window of a zone (`zones.<key>.contacts`), as written; the Config keeps them by entity (main_doors,
    other_contacts, Zone.contacts)."""
    entity: str = field(metadata=_m(_ent("binary_sensor"), required="missing (a binary_sensor)",
                                    help="The contact (binary_sensor, on: open)."))
    name: str = field(metadata=_m(_text, required="missing (said in the messages: '{label} open')",
                                  help='Said in the messages ("{label} open").'))
    main: bool = _opt(False, _flag, help="A main door: the entry countdown.")


@dataclass(frozen=True)
class Siren:
    """A siren with an entity of its own (a zone's `sirens`, but the speakers). Its availability is its
    liveness, like a camera's ping. `kind`:
    - "zigbee": a Zigbee siren driven through its Zigbee2MQTT entities in HA (the default names fit the NEO NAS-AB02B2): an
      on/off switch, a number for the duration, selects for the melody and the volume. By default
      `switch.<id>_alarm` and beside it `number.<id>_duration`, `select.<id>_melody`, `select.<id>_volume`;
      another siren names them (`{entity, duration, melody, volume}`). Its availability is its liveness.
    - "siren": an entity of HA's siren domain (`siren.turn_on` with tone, volume_level, duration)."""
    key: str  # the zone's key, then <zone>_2, <zone>_3… (entity names, journal, panel)
    entity: str  # switch.<id>_alarm, siren.*
    zone: str = ""  # the zone it is in
    kind: str = "zigbee"
    entities: tuple = ()  # zigbee: (duration, melody, volume) entities named in the configuration; () = the default names

    def _sibling(self, domain: str, suffix: str, i: int) -> str:
        if self.entities:
            return self.entities[i]
        return f"{domain}.{self.entity.split('.', 1)[1].removesuffix('_alarm')}_{suffix}"

    @property
    def duration(self) -> str:
        return self._sibling("number", "duration", 0)

    @property
    def melody(self) -> str:
        return self._sibling("select", "melody", 1)

    @property
    def volume(self) -> str:
        return self._sibling("select", "volume", 2)


_VOLUME = _n(float, lo=0, hi=1)  # a media player's volume


@dataclass(frozen=True)
class Speaker:
    key: str  # its zone (GARDEN_SPEAKER for the garden warning)
    entity: str = field(metadata=_m(_ent("media_player"), required=True,
                                    help="The speaker (media_player)."))
    volume: float = _opt(0.5, _VOLUME,
                         help="Its volume for Vigie's messages (0 to 1).")


SIREN_SPEAKER_DOMAIN = "media_player"  # a siren of this domain plays the alarm sound file
SIREN_ZIGBEE_DOMAIN = "switch"  # switch.<id>_alarm: a Zigbee2MQTT siren
SIREN_HA_DOMAIN = "siren"  # HA's siren domain


@dataclass(frozen=True)
class Sound:
    """One purpose of `sounds` (alarm, chime): how each kind of siren makes it. None: that kind doesn't."""
    zigbee: Optional[dict] = None  # {melody, volume (low/medium/high), duration}
    speaker: Optional[dict] = None  # {loud, quiet: files' URLs, length: s}
    siren: Optional[dict] = None  # siren.turn_on data: {tone, volume_level 0-1, duration}, each optional


@dataclass(frozen=True)
class Sounds:
    """sounds: the alarm (every siren, while the alarm goes off) and the entry chime (the entry zone's)."""
    alarm: Sound = field(default_factory=lambda: Sound(zigbee={"melody": 11, "volume": "high", "duration": 300},
                                                       speaker=dict(DEFAULT_CAMERA_SOUND), siren={}))
    chime: Sound = field(default_factory=lambda: Sound(zigbee={"melody": 1, "volume": "low", "duration": 1}))


SENSOR_KINDS = ("person", "motion")
SENSOR_CHECKS = ("", "ai", "trust", "record")  # a zone sensor's `check` (Sensor)


def _sensor_check(v: Any, where: str) -> str:
    chk = "" if v in (False, None, "off") else str(v)  # YAML reads off as false
    if chk not in SENSOR_CHECKS:
        raise ConfigError(f"{where}: ai, trust, record or off, got {v!r}")
    return chk


OFFLINE_MODES = ("rule", "trust", "record")  # a zone sensor's `offline.mode`
_DETECTIONS, _WITHIN, _ON_FOR, _APART = _n(lo=1, hi=20), _n(lo=1, hi=3600), _n(lo=0, hi=600), _n(lo=0, hi=600)
_ON_FOR_HELP = ("A detection counts once the sensor has stayed on this long. For a sensor that holds while someone is there "
                "(Frigate's, some PIRs); leave 0 for one that only pulses.")
_APART_HELP = "A detection sooner than this after the sensor's last one doesn't count: for a sensor that flickers."


@dataclass(frozen=True)
class OfflineRule:
    """`offline.rule`: how many detections of a sensor make a presence while the internet is down (core/offline.py)."""
    detections: int = _opt(3, _DETECTIONS, unit="detections", help="How many detections of the same sensor it takes.")
    within: int = _opt(45, _WITHIN, unit="s", help="In how long.")
    on_for: int = _opt(0, _ON_FOR, unit="s", help=_ON_FOR_HELP)
    apart: int = _opt(0, _APART, unit="s", help=_APART_HELP)

    def one(self) -> "OfflineRule":
        """The same, one detection being enough."""
        return replace(self, detections=1)


@dataclass(frozen=True)
class OfflineJoint:
    """`offline.joint`: the detections of several sensors counted together."""
    enabled: bool = _opt(True, _flag, help="Count the detections of every sensor together too, besides each sensor's own rule.")
    detections: int = _opt(3, _DETECTIONS, unit="detections", help="How many detections it takes, all sensors together.")
    within: int = _opt(45, _WITHIN, unit="s", help="In how long.")
    zones: int = _opt(1, _n(lo=1, hi=20), unit="zones", help="In how many different zones at least.")


@dataclass(frozen=True)
class Offline:
    """offline: what a person detection does while the internet is down (`internet`) and the vision model can't look."""
    enabled: bool = _opt(True, _flag,
                         help="While the internet is down and the vision model can't look, enough person detections start "
                              "the countdown. false: a detection the model can't check never does.")
    rule: OfflineRule = field(default_factory=OfflineRule)
    joint: OfflineJoint = field(default_factory=OfflineJoint)


def _ping(v: Any, where: str) -> Optional[str]:
    if v in (None, ""):
        return None
    if str(v).startswith("binary_sensor."):
        return _entity(v, "binary_sensor", where)
    if not isinstance(v, str) or not HOST_RE.fullmatch(v) or "_" in v:  # sensor.my_ping: no host has a _
        raise ConfigError(f"{where}: an address (8.8.8.8, a host name) or a binary_sensor, got {v!r}")
    return v


@dataclass(frozen=True)
class Internet:
    """internet: how Vigie knows that the internet works. An address is pinged by Vigie (ping.py); a binary_sensor is read."""
    ping: Optional[str] = _opt(None, _ping, kind="text",
                               help="What answers while the internet works: an address Vigie pings every 5 s (8.8.8.8), or a "
                                    "binary_sensor. With a second link, one reached by whichever link works. Empty: Vigie "
                                    "can't notice that the line is cut.")
    main_link: Optional[str] = _opt(None, _ping, kind="text",
                                    help="Only with a second link (a 4G router, for example): what answers while the main link "
                                         "works, an address your router sends through that link alone, or a binary_sensor.")
    lost_after: int = _opt(60, _n(lo=1), unit="s",
                           help="Down this long: an alert while armed, and the detections are no longer sent to the vision "
                                "model (offline). With a second link, longer than the switch to it.")

    @property
    def main(self) -> Optional[str]:
        """What says whether the main link works: the only one, without a second."""
        return self.main_link or self.ping

    @property
    def other(self) -> Optional[str]:
        """With a second link, what says whether the internet works by any link."""
        return self.ping if self.main_link else None

    @property
    def pings(self) -> tuple[str, ...]:
        """Vigie reaches the internet while one of them answers."""
        return tuple(p for p in (self.main, self.other) if p)


@dataclass(frozen=True)
class SensorOffline:
    """A zone sensor's own `offline`: what is left out is `offline.rule`'s."""
    mode: str = _opt("rule", _choice(*OFFLINE_MODES),
                     help="rule: it takes several detections (below; what is empty is offline.rule's). trust: one is enough. "
                          "record: never counts, pictures only.")
    detections: Optional[int] = _opt(None, _DETECTIONS, unit="detections", help="How many detections it takes.")
    within: Optional[int] = _opt(None, _WITHIN, unit="s", help="In how long.")
    on_for: Optional[int] = _opt(None, _ON_FOR, unit="s", help=_ON_FOR_HELP)
    apart: Optional[int] = _opt(None, _APART, unit="s", help=_APART_HELP)
    joint: bool = _opt(True, _flag, help="Its detections count in offline.joint too.")

    def over(self, general: OfflineRule) -> OfflineRule:
        own = {k: v for k in ("detections", "within", "on_for", "apart") if (v := getattr(self, k)) is not None}
        return replace(general, **own)


@dataclass(frozen=True)
class Sensor:
    """A presence sensor of a zone (`zones.<key>.sensors`): a camera's own person or motion detection, a PIR…
    Every one is a trace on the zone's timeline (a key point when it turns on). With `check`, turning on
    also starts the person check of the zone's camera while armed away (the garden: at night too); while the
    countdown or the alarm runs, a person sensor without a model check is trusted (presence, human sign).
    `check` (SENSOR_CHECKS): "" none; "ai" its pictures go to the vision model, a confirmed person alarms;
    "trust" the detection itself alarms (no LLM); "record" pictures and a notification, never an alarm."""
    entity: str = field(metadata=_m(_ent("binary_sensor"), required=True,
                                    help="The presence sensor (binary_sensor): a camera's person or motion detection,"
                                         " a PIR…"))
    zone: str
    kind: str = _opt("motion", _choice(*SENSOR_KINDS),
                     help="person (a person detection) or motion.")
    check: str = _opt("", _sensor_check,
                      help="What turning on does while armed: off (a trace only), ai (the vision model checks the camera's "
                           "pictures), trust (the detection alarms by itself), record (pictures and a notification, "
                           "no alarm).")
    event_only: bool = _opt(False, _flag,
                            help="It only reports detections (some cameras' ONVIF sensors): it is unavailable "
                                 "until its first detection and drops back to it at random, which means "
                                 "nothing. Unavailable counts as off: never a warning, and an on after it is a "
                                 "detection like any off to on.")
    offline: Optional[SensorOffline] = None  # with check: ai, what it does while the internet is down (core/offline.py)


HAZARD_SITUATIONS = ("home", "night", "away")  # core/hazards.py's hazard_situation
BUILTIN_HAZARDS = ("fire", "leak")  # there without being written; any other key of `hazards` is the house's own
NOTIFY_PHONES, NOTIFY_GROUPS = "phones", "groups"  # notify.targets, whatsapp.alert_chats, in a hazard's `to`
NOTIFY_RESIDENTS = "residents"  # in duress.to: the phones of the residents who are out
VOICE_EVERY_MIN = 15  # s: closer messages would leave the sirens no room
_CHAT = re.compile(r"\S+@(g|c)\.us")


def _voice_every(v: Any, where: str) -> int:
    every = _num(v, where, lo=0, hi=3600)
    if 0 < every < VOICE_EVERY_MIN:
        raise ConfigError(f"{where}: 0 (said once) or at least {VOICE_EVERY_MIN}, got {v!r}")
    return every


_AFTER, _DURATION = _n(lo=0, hi=86400), _n(lo=1, hi=86400)


@dataclass(frozen=True)
class WarnVoice:
    """The spoken message of a warning (`hazards.<key>.warn_….voice`)."""
    after: int = _opt(0, _AFTER, unit="s", help="The message starts this long after the detection.")
    duration: int = _opt(1800, _DURATION, unit="s", help="It is repeated for this long, from its start.")
    every: int = _opt(45, _Read(_voice_every, "int", lo=0, hi=3600), unit="s",
                      help="From the start of one message to the next, at least 15. Once the sirens sound, they fill "
                           "the time between two messages. 0: said once.")


@dataclass(frozen=True)
class WarnSirens:
    """The sirens of a warning (`hazards.<key>.warn_….sirens`): every zone's."""
    after: int = _opt(0, _AFTER, unit="s", help="The sirens start this long after the detection.")
    duration: int = _opt(1800, _DURATION, unit="s", help="They sound for this long, from their start.")


@dataclass(frozen=True)
class Warn:
    """What sounds in a situation: a step that is None never comes."""
    voice: Optional[WarnVoice] = None
    sirens: Optional[WarnSirens] = None


def _situations(v: Any, where: str) -> Optional[tuple]:
    if v is None:
        return None
    if not isinstance(v, (list, tuple)) or not v:
        raise ConfigError(f"{where}: a list of {', '.join(HAZARD_SITUATIONS)} (left out: all of them)")
    bad = [str(x) for x in v if x not in HAZARD_SITUATIONS]
    if bad or len(set(v)) != len(v):
        raise ConfigError(f"{where}: " + (f"unknown {', '.join(bad)} (known: {', '.join(HAZARD_SITUATIONS)})" if bad else "listed twice"))
    return tuple(x for x in HAZARD_SITUATIONS if x in v)


def _hazard_to(v: Any, where: str) -> tuple:
    if not isinstance(v, (list, tuple)) or not v:
        raise ConfigError(f"{where}: a list of {NOTIFY_PHONES}, {NOTIFY_GROUPS}, notify.* or script.* actions, chat ids")
    for x in v:
        if not isinstance(x, str) or not (x in (NOTIFY_PHONES, NOTIFY_GROUPS) or _CHAT.fullmatch(x)
                                          or re.fullmatch(r"(notify|script)\.[a-z0-9_]+", x)):
            raise ConfigError(f"{where}: {x!r} is not {NOTIFY_PHONES}, {NOTIFY_GROUPS}, a notify.* or script.* action, "
                              "or a chat id (…@g.us, …@c.us)")
    if len(set(v)) != len(v):
        raise ConfigError(f"{where}: listed twice")
    return tuple(v)


@dataclass(frozen=True)
class HazardNotify:
    """Who is told of a hazard, when (`hazards.<key>.notify`)."""
    to: tuple = _opt((), _hazard_to, required="who is told (phones, groups, notify.*, a chat id)",
                     help="phones (notify.targets), groups (whatsapp.alert_chats), a notify.* or script.* action, a "
                          "WhatsApp chat id. A chat named only here can't command Vigie.")
    when: tuple = _opt(HAZARD_SITUATIONS, _situations, help="The situations it is for: home, night, away. Left out: all.")
    after: Optional[int] = _opt(None, _AFTER, unit="s",
                                help="This long after the detection, unless someone has seen it by then. Empty: at once "
                                     "for phones, whatsapp.start_after for chats.")
    level: Optional[str] = _opt(None, _choice("alarm", "important", "info", "low"),
                                help="The phones' level. Empty: alarm for fire, important for the others.")


_SHUT_STATES = {"valve": ("closed", "open"), **{d: ("off", "on") for d in ("switch", "input_boolean", "fan", "light")}}


def _shut_entity(v: Any, where: str) -> str:
    if not re.fullmatch(rf"({'|'.join(_SHUT_STATES)})\.[a-z0-9_]+", str(v)):
        raise ConfigError(f"{where}: {v!r} is not one of {', '.join(d + '.*' for d in _SHUT_STATES)}")
    return str(v)


def _shut_to(v: Any, where: str) -> Optional[str]:
    if v is None or v == "":
        return None
    v = {True: "on", False: "off"}[v] if isinstance(v, bool) else str(v)  # YAML: on is true
    return _choice("off", "on", "closed", "open")(v, where)


@dataclass(frozen=True)
class ShutOff:
    """Something Vigie operates when a hazard starts (`hazards.<key>.shut_off`): the water mains, the gas…"""
    entity: str = _opt("", _Read(_shut_entity, "entity", domain=list(_SHUT_STATES)), required=True,
                       help="A switch, a valve, a fan…")
    to: str = _opt("", _Read(_shut_to, "choice", choices=("off", "on", "closed", "open")),
                   help="The state it is put in. Empty: closed for a valve, off for the others.")
    tries: int = _opt(5, _n(lo=1, hi=100), help="It is asked at most this many times, then an alarm notification says it failed.")
    retry_every: int = _opt(15, _n(lo=2, hi=600), unit="s", help="Asked again this often until it is in that state.")


_LEAK_WARN = Warn(WarnVoice(after=60), WarnSirens(after=600, duration=600))


@dataclass(frozen=True)
class Hazard:
    """A kind of danger that isn't an intrusion (`hazards.<key>`): how people are warned, what is shut off. `fire` and
    `leak` are built in; the logic is core/hazards.py's."""
    key: str
    name: str = _opt("", _text, help="What it is called in the messages. Required for one of your own.")
    warn_default: Warn = _LEAK_WARN
    warn_home: Optional[Warn] = None
    warn_night: Optional[Warn] = None
    warn_away: Optional[Warn] = None
    notify: tuple = (HazardNotify(to=(NOTIFY_PHONES,)),)
    shut_off: tuple = ()
    record_for: int = _opt(1800, _n(lo=60, hi=86400), unit="s",
                           help="The cameras are recorded for this long after the last detector went off.")

    def warn(self, situation: str) -> Warn:
        """What sounds in this situation: its own `warn_…` whole, else warn_default."""
        own = getattr(self, f"warn_{situation}")
        return self.warn_default if own is None else own

    @property
    def level(self) -> str:
        return "alarm" if self.key == "fire" else "important"

    @property
    def message(self) -> str:
        """Its spoken kind (core/messages.py)."""
        return self.key if self.key in BUILTIN_HAZARDS else "hazard"


@dataclass(frozen=True)
class Detector:
    """A smoke, leak… detector of a zone (`zones.<key>.detectors`): it works in every alarm state."""
    entity: str = field(metadata=_m(_ent("binary_sensor"), required="missing (a binary_sensor)",
                                    help="The detector (binary_sensor, on: smoke, water…)."))
    hazard: str = field(metadata=_m(_text, required="missing (fire, leak or one of `hazards`)",
                                    help="fire, leak, or one of your own in `hazards`."))
    zone: str
    name: str = _opt("", _text, help="Where it is, said in the messages. Empty: the zone's name.")


def _zone_night(v: Any, where: str) -> str:
    night = {False: "off", True: "full"}.get(v, v) if isinstance(v, bool) else v  # YAML: off = false
    return _choice("full", "silent", "off")(night, where)


def _zone_name(v: Any, where: str) -> str:
    if not isinstance(v, str) or not v.strip():
        raise ConfigError(f"{where}: a non-empty text")
    return v.strip()


def _zone_icon(v: Any, where: str) -> str:
    icon = v or ""
    if not isinstance(icon, str) or not re.fullmatch(r"(mdi:)?[a-z0-9-]*", icon):
        raise ConfigError(f"{where}: a Material Design icon name, e.g. sofa or mdi:sofa")
    return icon.removeprefix("mdi:")


@dataclass(frozen=True)
class Zone:
    """A part of the house and what is attached to it (`zones.<key>`): at most one camera, its contacts,
    its sirens (Zigbee ones and speakers playing the alarm sound) and its speakers (spoken messages)."""
    key: str
    area: str = field(metadata=_m(_text,
                                  help="The Home Assistant area whose lights belong to this zone (default: the zone's"
                                       " key)."))
    name: str = _opt("", _zone_name,
                     help="Shown in the panel and the reports (default: the key, capitalized).")
    icon: str = _opt("", _zone_icon,
                     help="Its Material Design icon in the panel, e.g. sofa.")
    camera: Optional[Camera] = None
    contacts: tuple = ()  # contact entities, in file order
    sirens: tuple = ()  # keys of its sirens with an entity of their own, zigbee or siren.* (Config.sirens)
    sound_speakers: tuple = ()  # media_player entities among its sirens: the alarm sound file
    speakers: tuple = ()  # Speaker: spoken messages
    detectors: tuple = ()  # Detector: smoke, leak… (Config.hazards), in every alarm state
    sensors: tuple = ()  # Sensor: presence sensors (traces; with check: the camera's person check)
    night: str = _opt("full", _zone_night,
                      help="At night: full (alarm sound and checks), silent (checks only), off (neither: someone "
                           "sleeps here).")
    hide_empty: bool = _opt(False, _flag,
                            help="Leave its card out of the panel while there is nothing to show: no event and no "
                                 "picture in the period shown, no door open and no detector on now.")
    note: str = _opt("", lambda v, where: str(v or "").strip(), kind="longtext",
                     help="Told to the vision model in this camera's checks: what it sees, who is normal there.")


@dataclass(frozen=True)
class Entry:
    """entry: the countdown courtesy (main doors)."""
    zone: str = _opt("", _text,
                     help="The entry zone: its speakers say the countdown messages, its sirens chime (sounds.chime). Empty: "
                          "the zone of the main doors. To write when they are in several zones, or when that zone has "
                          "no speaker.")


@dataclass(frozen=True)
class Tts:
    entity: str = _opt("", _ent("tts"), required=True,
                       help="The text-to-speech entity (tts.*) for every spoken message.")
    options: dict = field(default_factory=dict, metadata=_m(lambda v, where: dict(v or {}),
                                                            help="Options passed to tts.speak (voice, …)."))
    timeout: float = _opt(10.0, _n(float, gt=0), unit="s",
                          help="A message not said by then is given up.")


def _backoff(v: Any, where: str) -> Optional[tuple]:
    """triggered.check_backoff: seconds between camera check rounds after the last person seen, rising."""
    if v is None:
        return None
    if not isinstance(v, (list, tuple)) or not v:
        raise ConfigError(f"{where}: a list of durations, e.g. [10, 15, 30, 60, 90, 120] or [10 s, 1 min]")
    read = _timed(_n(_DEC, lo=5, hi=600), "s")  # a check takes ~10-20 s
    out = tuple(read(x, f"{where}[{i}]") for i, x in enumerate(v))
    if any(b < a for a, b in zip(out, out[1:])):
        raise ConfigError(f"{where}: never shorter than the one before, got {list(out)}")
    return out


@dataclass(frozen=True)
class Triggered:
    """triggered: the alarm going off (its sounds: `sounds.alarm`)."""
    sustain: int = _opt(300, _n(lo=1), unit="s",
                        help="Away: the sirens go on while a person was seen, a door opened or a light was switched "
                             "on in this window. Twice as long after a sign of tampering (a camera lost, the line cut).")
    # Gemini check of every camera: the n-th round after the last person seen waits check_backoff[n] s (the
    # last value from then on); a person seen starts it again from the first.
    check_backoff: tuple = _opt((10, 15, 30, 60, 90, 120), _backoff, unit="s",
                                help="Seconds between two rounds of camera checks after the last person seen, rising;"
                                     " the last one repeats.")
    message_every: int = _opt(45, _n(lo=1), unit="s",
                              help="Away: the spoken intrusion message, repeated this often on every speaker.")

    @property
    def strong_sustain(self) -> int:
        """The same window after a strong sign (tampering)."""
        return 2 * self.sustain

@dataclass(frozen=True)
class Night:
    """night: night mode (armed_night)."""
    at: Optional[str] = _opt(None, _hhmm,
                             help="Armed night at this time (HH:MM) if someone is home and the alarm is disarmed. "
                                  "None: by hand only.")
    wake_at: Optional[str] = _opt(None, _hhmm,
                                  help="Night mode disarmed at this time (HH:MM).")
    zone: str = _opt("", _text,
                     help="Where someone sleeps: its speakers say the night messages (a door opening, the alarm). "
                          "None: no message at night, only the phone notifications (the sirens: the zones with "
                          "night: full).")


@dataclass(frozen=True)
class HomeAndNight:
    """home_and_night: the alarm going off with people home (in home or night mode, or set off while disarmed)."""
    sirens_for: int = _opt(180, _n(lo=1), unit="s",
                           help="With people home, the sirens sound this long, once. At night, in home mode, and for an alarm "
                                "set off while disarmed (a panic button).")


@dataclass(frozen=True)
class Vision:
    """The vision model, from the configuration's `gemini:` or `openai:` section (one at most)."""
    provider: str = ""  # "gemini", "openai" (any OpenAI-compatible API); "": none (Config.llm false)
    api_key: str = ""  # may be empty for a local OpenAI-compatible server
    url: str = ""  # openai: the API's base URL (…/v1)
    fast: tuple = ()  # first opinion of the person check, tried in order
    strong: tuple = ()  # alarm checks, garden watch, double checks, summaries, tried in order


@dataclass(frozen=True)
class Drive:
    credentials: str = _opt("", _str,
                            help="The OAuth file (client_id, client_secret, refresh_token), a path under /config.")
    folder: str = _opt("", _str,
                       help="The Drive folder id: one sub-folder per incident and per day.")
    backfill: int = _opt(1800, _n(lo=0), unit="s",
                         help="When an incident starts, the local images of this long before go to its folder (0: "
                              "none).")
    cleanup: bool = _opt(False, _flag,
                         help="Every day, Vigie's old Drive folders go to Drive's bin (retention.keep for incidents, "
                              "thin_until for the rest).")
    cleanup_at: str = _opt("04:10", _hhmm,
                           help="When the daily cleanup runs (HH:MM).")


def _media_root(v: Any, where: str) -> Optional[str]:
    if not v:
        return None
    root = str(v).rstrip("/")
    parts = root.split("/")
    # /media/<something>: never /media itself (the purge would reach every other media file)
    if not root.startswith("/media/") or len(parts) < 3 or not all(parts[1:]) or ".." in parts:
        raise ConfigError(f"{where}: a folder of Vigie's own under /media (/media/<folder>), got {root!r}")
    return root


@dataclass(frozen=True)
class Storage:
    """storage: where Vigie keeps its pictures. `root` is Vigie's alone: everything under it is purged
    (retention). Under HA's /media, so the companion app shows the pictures (media-source URLs)."""
    root: str = _opt("/media/cameras", _media_root, kind="text",
                     help="Vigie's own folder under /media for its pictures. Everything under it is purged "
                          "(retention).")

    @property
    def capture(self) -> str:
        return f"{self.root}/capture"  # the capture's images (core/capstore.py)

    @property
    def tmp(self) -> str:
        return f"{self.root}/tmp"  # the backfill's archives while they upload (deleted after)

    @property
    def tests(self) -> str:
        return f"{self.root}/tests"  # the daily Drive test file

    @property
    def metrics(self) -> str:
        return f"{self.root}/metrics"  # the cameras' health, a file per day (core/cam_metrics.py)


@dataclass(frozen=True)
class Garden:
    zone: str = _opt("", _text, required=True,
                     help="The garden zone (its camera and speakers). No garden section: no garden watch.")
    light: Optional[str] = _opt(None, _ent("light"),
                                help="The floodlight turned on while someone is there.")
    check_every: int = _opt(30, _n(lo=1), unit="s",
                            help="The garden camera is checked this often during the watch.")
    level2_after: int = _opt(120, _n(lo=1), unit="s",
                             help="Still seen this long after the first sighting: the alarm sound in the garden. "
                                  "Shorter than alarm_after.")
    alarm_after: int = _opt(240, _n(lo=1), unit="s",
                            help="Still seen this long after the first sighting: the full alarm.")
    end_after: int = _opt(120, _n(lo=1), unit="s",
                          help="The watch ends when nobody was seen for this long.")
    siren_long: int = _opt(120, _n(lo=1), unit="s",
                           help="Seconds of alarm sound when still there after level2_after.")
    speakers: tuple = ()  # Speaker: the garden zone's speaker sirens, at garden.warning_volume: the warning message
    warn_every: int = _opt(15, _n(lo=1), unit="s",
                           help="\"Warning, the alarm is on\" on the garden speaker while someone is there, this "
                                "often.")
    spots: Optional[str] = _opt(None, _ent("light"),
                                help="A light inside turned on at first sight when armed away (someone seems home).")
    spots_name: str = _opt("", _text,
                           help="How the notification names it (empty: \"indoor spots\").")


@dataclass(frozen=True)
class Tamper:
    lost_after: int = _opt(60, _n(lo=1), unit="s",
                           help="A camera or siren unreachable this long while armed: an alert (and a strong sign "
                                "once the alarm goes off).")
    group_for: int = _opt(1800, _n(lo=0, hi=86400), unit="s",
                          help="The cameras' losses are told in one notification, updated without a sound when the same camera "
                               "comes and goes, until none was lost for this long. The sirens' too. 0: one per camera and siren.")
    camera_restarts: tuple = _opt((), _day_spans,
                                  help="When the cameras restart by themselves each day (a list of HH:MM-HH:MM): one lost then "
                                       "is only told if it is still gone after it, or at once if a countdown or the alarm "
                                       "starts.")


@dataclass(frozen=True)
class SensorHealth:
    """What makes a door contact, a detector, a presence sensor or a siren worth a look (core/sensor_health.py)."""
    battery: int = _opt(15, _n(lo=0, hi=100), unit="%",
                        help="A battery at this level or under it is low (0: only a sensor that says so itself).")
    unheard_after: int = _opt(2, _n(lo=0, hi=365), unit="days",
                              help="A sensor whose last_seen (Zigbee2MQTT's, when turned on) is older than this is a warning. "
                                   "0: never.")
    still_after: int = _opt(30, _n(lo=0, hi=365), unit="days",
                            help="A battery sensor none of whose values has changed for this long is noted in the Overview: "
                                 "it may be dead. 0: never.")
    at_arming: bool = _opt(True, _flag,
                           help="Arming sends the sensors to look at (notifications.armed_problems): when there is a new one, "
                                "else once a week.")


@dataclass(frozen=True)
class Lights:
    exclude: tuple = _opt((), _entities(suffixes=True),
                          help="Lights never treated as switched on by hand (a list of entities, or *suffixes): "
                               "floodlights, decorations…")
    ignore_parents: tuple = _opt((), _entities(), yaml="ignore_automations",
                                 help="Automations whose light changes are legitimate (a list of automation "
                                      "entities).")


@dataclass(frozen=True)
class PersonCheck:
    frames: int = _opt(4, _n(lo=1, hi=6), unit="pictures",
                       help="Pictures sent to the vision model per check.")
    lock: int = _opt(45, _n(lo=1), unit="s",
                     help="One check per zone at a time: a detection sooner after the zone's last check only adds its"
                          " pictures, and the last one is checked when this time is over.")
    confirm: float = _opt(0.5, _n(float, lo=0, hi=1), yaml="confirm_threshold",
                          help="The model's confidence from which a person is believed (0 to 1). Higher: fewer false "
                               "alarms, and fewer real ones.")
    escalate: float = _opt(0.3, _n(float, lo=0, hi=1), yaml="escalate_threshold",
                           help="From this confidence the strong model looks again (0 to 1). Lower: more double "
                                "checks. At most confirm_threshold.")


def _template(key: str) -> _Reader:
    """A prompt: text whose placeholders are its own (PROMPT_FIELDS); household: any text."""
    def read(v: Any, where: str) -> Optional[str]:
        if v is None:
            return None
        if not isinstance(v, str) or (key in PROMPT_FIELDS and not v.strip()):
            raise ConfigError(f"{where}: a non-empty text")
        if key in PROMPT_FIELDS:
            names = PROMPT_FIELDS[key]
            try:
                v.format(**dict.fromkeys(names, ""))
            except (KeyError, IndexError, ValueError) as err:
                raise ConfigError(f"{where}: bad placeholder ({err!r}); available: "
                                  f"{', '.join('{' + f + '}' for f in sorted(names))} (a literal brace: {{{{ }}}})") from None
        return v
    return read


@dataclass(frozen=True)
class Prompts:
    """prompts: Gemini's prompts (templates, core/prompts.py) and what the house tells it."""
    person: str = _opt(DEFAULT_PERSON_PROMPT, _template("person"), kind="longtext",
                       help="The person check's prompt. Placeholders: {frames} (must stay), {household}, {language}.")
    camera_check: str = _opt(DEFAULT_CAMERA_CHECK_PROMPT, _template("camera_check"), kind="longtext",
                             help="A camera's check while the alarm goes off and during the garden watch.")
    summary: str = _opt(DEFAULT_SUMMARY_PROMPT, _template("summary"), kind="longtext",
                        help="The incident summary's prompt.")
    garden_note: str = _opt(DEFAULT_GARDEN_NOTE, _template("garden_note"), kind="longtext",
                            help="Said in the garden camera's checks ({garden_note}).")
    household: str = _opt("", _template("household"), kind="longtext",
                          help="Who lives here, who may come in, pets ({household} in the prompts).")


@dataclass(frozen=True)
class Capture:
    """Images of every camera all the time (no video: the cheap cameras can't take it); uploaded to Drive
    only during an incident (from the countdown on)."""
    rooms: tuple = ()  # cameras with capture: true, in the configuration's order
    # The defaults write ~50 MB an hour per camera (~1.2 GB a day, before the purge). Faster (e.g. 3.3 / 10) gives the
    # incident more pictures; hd_every stays under 25 s so that a camera check gets a recent HD frame.
    every: float = _opt(10, _n(_DEC, gt=0), unit="s",
                        help="Per camera, an image this often, all the time (one decimal).")
    hd_every: float = _opt(20, _n(_DEC, gt=0), unit="s",
                           help="Per camera, an HD frame this often: every (hd_every / every)-th image is HD. At "
                                "least `every`.")


@dataclass(frozen=True)
class Retention:
    """How long pictures and journal entries are kept (core/retention.py applies it)."""
    # The capture's defaults are short, for small disks: at the default capture rate a camera writes ~50 MB an
    # hour; these keep ~60 MB per camera. An event's or an incident's pictures are kept to `keep`.
    full: int = _opt(3600, _n(lo=1), unit="s", help="Every captured image is kept this long.")
    thin_every: int = _opt(1800, _n(lo=1), unit="s", help="Then one image per camera this often…")
    thin_until: int = _opt(86400, _n(lo=1), unit="s",
                           help="…until this age; older capture images go (but an incident's or event's).")
    keep: int = _opt(45 * 86400, _n(lo=1), unit="s",
                     help="An incident's or an event's pictures, and the journal, are kept this long.")
    recordings: int = _opt(7 * 86400, _n(lo=1), unit="s",
                           help="The cameras' own recordings and their events. At most keep.")
    visit: int = _opt(15 * 86400, _n(lo=1), unit="s",  # its capture, from the backfill before it, and its Drive folder
                      help="A visit's record. Between full and keep.")
    metrics: int = _opt(30 * 86400, _n(lo=1), unit="s",
                        help="The cameras' health, Frigate's missing footage included (Vigie tools › Monitoring › Camera "
                             "health), a file per day: a day's goes once it ended this long ago.")


@dataclass(frozen=True)
class SummaryCfg:
    """summary: the incident summary by Gemini, from the countdown on."""
    every: int = _opt(120, _n(lo=0), unit="s",
                      help="An incident summary this often (0: none; a person is then notified again every 2 min per "
                           "zone).")
    max_images: int = _opt(10, _n(lo=1, hi=16), unit="pictures",
                           help="Pictures per summary: those with a person first (up to 70 %), then the other "
                                "cameras.")
    first_after: int = _opt(30, _n(lo=1), unit="s",
                            help="The first summary this long after the trigger (the first camera checks have "
                                 "answered by then).")


EXIT_KEYS = {"away": ARMED_AWAY, "home": ARMED_HOME, "night": ARMED_NIGHT, "vacation": ARMED_VACATION}  # alarm.exit's keys


def _code(v: Any, where: str) -> str:
    """A code, a text only: YAML reads an unquoted one as a number, another one when it starts with 0 (012345 is
    octal). The value is never in the error."""
    if v is None:
        return ""
    if not isinstance(v, str):
        stricter(ConfigError(f"{where}: put the code in quotes, in secrets.yaml too (without them, YAML reads it as a number)"),
                 f"{where}: the code is not in quotes, so YAML reads it as a number. If it starts with 0, that is another number, "
                 "and the code you type is refused. Put it in quotes, in secrets.yaml too, then restart")
    return str(v)


_CODE_RE = re.compile(r"\d{4,8}")


def _exit(v: Any, where: str) -> dict:
    """alarm.exit: {away, home, night, vacation} -> seconds, by armed state; each defaults to AlarmCore's."""
    ex = durations.plain(_mapping(v, where, EXIT_KEYS))
    d = AlarmCore().exit
    return {state: _num(ex[key], f"{where}.{key}", lo=0, hi=600) if key in ex else d[state]
            for key, state in EXIT_KEYS.items()}


@dataclass(frozen=True)
class AlarmCore:
    """alarm: Vigie is the alarm (engine.arm / disarm / trigger; alarm_control_panel.vigie). Durations in s."""
    exit: dict = field(default_factory=lambda: {ARMED_AWAY: 90, ARMED_HOME: 0, ARMED_NIGHT: 0, ARMED_VACATION: 90},
                       metadata=_m(_exit, help="Exit delay by armed mode: {away, home, night, vacation} in seconds "
                                               "(90, 0, 0, 90)."))
    entry: int = _opt(120, _n(lo=0, hi=600), unit="s",
                      help="A main door while away, any contact at night: the time to disarm before the alarm goes "
                           "off.")
    entry_home_and_night: Optional[int] = _opt(
        None, _Read(lambda v, where: None if v is None or v == "" else _num(v, where, lo=0, hi=600), "int", lo=0, hi=600), unit="s",
        help="The entry delay at night and in home mode, when you may be the one opening a window (empty: the same as `entry`).")
    entry_no_door: int = _opt(20, _n(lo=0, hi=600), unit="s",
                              help="A person confirmed indoors while away though no main door opened (a broken window):"
                                   " the time to disarm, at most `entry`. The full `entry` applies when no main door "
                                   "is configured, or while one is open or bypassed.")
    trigger_time: int = _opt(1800, _n(lo=60, hi=3600), unit="s",
                             help="How long the alarm stays triggered, then back to the armed mode.")

    def entry_for(self, mode: Optional[str]) -> int:
        """The entry delay in this armed mode."""
        return self.entry_home_and_night if mode in NIGHT_MODES and self.entry_home_and_night is not None else self.entry


def _duress_to(v: Any, where: str) -> tuple:
    if v == [] or v == ():
        return ()
    if isinstance(v, (list, tuple)) and NOTIFY_PHONES in v:
        raise ConfigError(f"{where}: not {NOTIFY_PHONES}: they are with the people in the house, where the message would "
                          f"be seen. {NOTIFY_RESIDENTS}: those who are out; or name who is told (a notify.* action, a chat id)")
    if isinstance(v, (list, tuple)) and v.count(NOTIFY_RESIDENTS) == 1:
        rest = [x for x in v if x != NOTIFY_RESIDENTS]
        return (NOTIFY_RESIDENTS, *(_hazard_to(rest, where) if rest else ()))
    return _hazard_to(v, where)


def _duress_again(v: Any, where: str) -> tuple:
    if not isinstance(v, (list, tuple)):
        raise ConfigError(f"{where}: a list of durations after the call, e.g. [1 min, 3 min, 10 min]")
    out = tuple(_num(x, f"{where}[{i}]", lo=30, hi=86400) for i, x in enumerate(v))
    if any(b <= a for a, b in zip(out, out[1:])):
        raise ConfigError(f"{where}: each longer than the one before, got {list(out)}")
    return out


@dataclass(frozen=True)
class DuressCfg:
    """duress: a silent call for help, by a duress code (access) or vigie_alarm.duress (core/duress.py)."""
    to: tuple = _opt((), _duress_to,
                     help="Who is told: residents (those with a `notify`, while they are out), a notify.* or script.* action, "
                          "a WhatsApp chat id, groups (whatsapp.alert_chats). For the last three, people who are never in the "
                          "house: a phone there would show the message. Empty: off.")
    record_for: int = _opt(1800, _n(lo=60, hi=86400), unit="s",
                           help="The cameras that watch are recorded, and stay out of privacy, for this long.")
    again: tuple = _opt((60, 180, 600), _duress_again, unit="s",
                        help="Told again this long after the call, with new pictures, until someone presses \"I'm on it\". "
                             "Empty list: told once. None comes after record_for.")
    open_cameras: bool = _opt(False, _flag, kind="bool",
                              help="Also open the private cameras that watch when the alarm goes off. Someone in the "
                                   "house can see them move.")


PRESENCE_DOMAINS = ("person", "device_tracker", "binary_sensor")


def _presence_entity(value: Any, where: str) -> str:
    ent = str(value or "")
    if ent.split(".", 1)[0] not in PRESENCE_DOMAINS or "." not in ent:
        raise ConfigError(f"{where}: {value!r} is not a person, device_tracker or binary_sensor")
    return ent


def _presence(v: Any, where: str) -> tuple:
    if v is None or v == "":
        return ()
    items = list(v) if isinstance(v, (list, tuple)) else [v]
    out = tuple(_presence_entity(x, where) for x in items)
    if len(set(out)) != len(out):
        raise ConfigError(f"{where}: an entity is listed twice")
    return out


def _own_notify(v: Any, where: str) -> str:
    if v is None or v == "":
        return ""
    if not re.fullmatch(r"(notify|script)\.[a-z0-9_]+", str(v)):
        raise ConfigError(f"{where}: {v!r} is not a notify.* or script.* action")
    return str(v)


RESIDENT, VISITOR, GOOGLE = "resident", "visitor", "google"


@dataclass(frozen=True)
class Access:
    """Someone who can come in (`access`), and what they can do, by `type`:
    - resident: lives here. Their code disarms; their presence arms (the last one gone) and disarms (the first one back);
    - visitor: their code or their devices' presence starts a visit (core/visit.py). It never disarms;
    - google: Google Assistant. Its code is Google's PIN, only taken through the Google entity (a visit), never at the
      keypad. "": missing or refused, and the entity refuses every command."""
    name: str = _opt("", lambda v, where: str(v or "").strip(), kind="text", required="a name",
                     help="Who it is: shown in the journal and as changed_by.")
    type: str = _opt("", _choice(RESIDENT, VISITOR, GOOGLE), required="resident, visitor or google",
                     help="resident: disarms. visitor: starts a visit, never disarms. google: Google Assistant, starts a visit by voice.")
    presence: tuple = _opt((), _presence,
                           help="What says they are here: person.* or device_tracker.* (home), or binary_sensor.* (on). A resident's (one) "
                                "arms and disarms the house; a visitor's (their phones) starts a visit while armed.")
    code: str = _opt("", _Read(_code, "text", secret=True),
                     help="4 to 8 digits, or !secret <key> for one kept in secrets.yaml (in quotes there). For google: the PIN, the same as google_assistant's secure_devices_pin.")
    stay: int = _opt(0, _n(lo=0, hi=86400), unit="s",
                     help="A visit by their code lasts at least this long (at least 60, at most visits.max). 0: while there is activity.")
    notify: str = _opt("", _own_notify, kind="text",
                       help="Their own phone: notify.mobile_app_<phone>, or a script.*. Only used where `residents` are told "
                            "(duress.to). For Vigie's notifications, see notify.targets.")
    duress_code: str = _opt("", _Read(_code, "text", secret=True),
                            help="A second code, for when someone forces them: it does what their code does, and tells "
                                 "`duress.to` without a sign in the house. Written like `code`.")

    @property
    def google(self) -> bool:
        return self.type == GOOGLE

    @property
    def visitor(self) -> Optional[int]:
        """A visitor's: the s their visit lasts at least (0: while there is activity). None: not a visitor."""
        return self.stay if self.type == VISITOR else None


ACCESS_ONLY = {"presence": (RESIDENT, VISITOR), "stay": (VISITOR,), "notify": (RESIDENT,), "duress_code": (RESIDENT,)}  # field -> its types


def _access(raw: Any) -> tuple[Access, ...]:
    """access: [{name, type, …}]. What is wrong with Google's code never stops the alarm: it is then without one."""
    out: list[Access] = []
    for i, a in enumerate(cast("tuple[Access, ...]", _records(Access, raw, "access") or ())):
        where = f"access[{i}]"
        for key, types in ACCESS_ONLY.items():
            if getattr(a, key) and a.type not in types:
                raise ConfigError(f"{where}.{key}: not for a {a.type} (only {' or '.join(types)})")
        if 0 < a.stay < 60:
            raise ConfigError(f"{where}.stay: 0, or at least 60")
        for key in ("code", "duress_code"):
            if getattr(a, key) and not a.google and not _CODE_RE.fullmatch(getattr(a, key)):
                raise ConfigError(f"{where}.{key}: must be 4 to 8 digits, in quotes")
        if not a.google and not a.code and not a.presence:
            raise ConfigError(f"{where}: a code or a presence, or it does nothing")
        if a.type == RESIDENT and len(a.presence) > 1:
            raise ConfigError(f"{where}.presence: one entity for a resident (a person.* can follow several devices)")
        if a.duress_code and not a.code:
            raise ConfigError(f"{where}.duress_code: beside a code")
        out.append(a)
    if len({a.name for a in out}) != len(out):
        raise ConfigError("access: two with the same name")
    for kind in (RESIDENT, VISITOR):
        seen = [e for a in out if a.type == kind for e in a.presence]
        if len(set(seen)) != len(seen):
            raise ConfigError(f"access: two {kind}s with the same presence")
    if len(own := [a.notify for a in out if a.notify]) != len(set(own)):
        raise ConfigError("access: two residents with the same notify")
    if sum(a.google for a in out) > 1:
        raise ConfigError("access: at most one of type google")
    typed = _typed(out)
    if len(set(typed)) != len(typed):
        raise ConfigError("access: the same code twice (the journal couldn't tell who it was, or a duress code from a plain one)")
    if not any(a.type == RESIDENT and a.code for a in out):
        raise ConfigError("access: at least one resident with a code")
    return tuple(replace(a, code=_google_code(a.code, typed, f"access[{i}].code")) if a.google else a for i, a in enumerate(out))


def _google_code(code: str, typed: list[str], where: str) -> str:
    wrong = ("missing, or not in secrets.yaml" if not code else "must be 4 to 8 digits" if not _CODE_RE.fullmatch(code)
             else "the PIN must not be a keypad code" if code in typed else "")
    if not wrong:
        return code
    stricter(ConfigError(f"{where}: {wrong}"), f"{where}: {wrong}. The Google alarm entity refuses every command until it is fixed")
    return ""


def _typed(access: Iterable[Access]) -> list[str]:
    """Everything the keypad takes: the codes and the duress codes."""
    return [x for a in access if not a.google for x in (a.code, a.duress_code) if x]


@dataclass(frozen=True)
class Arming:
    """arming: with the residents (`access`). The house is home while any of them is; when the last one leaves, armed away after
    `leave_after` s; the first one back disarms."""
    leave_after: int = _opt(60, _n(lo=1), unit="s",
                            help="The last resident gone for this long: armed away.")


@dataclass(frozen=True)
class Visits:
    """visits: when a visit ends, and the visitor card. Who visits: `access`."""
    card: bool = _opt(False, _flag,
                      help="The visitor card's event (vigie_nfc_visitor) starts a visit.")
    idle: int = _opt(1200, _n(lo=300, hi=7200), unit="s",
                     help="No door, no indoor person and no visitor's device on the Wi-Fi for this long: the visit ends, the "
                          "house is armed again.")
    max: int = _opt(14400, _n(lo=1800, hi=86400), unit="s",
                    help="A visit lasts at most this long from its start, however it started. At least idle.")


def _targets(v: Any, where: str) -> tuple:
    targets = v if isinstance(v, list) else [v]
    for t in targets:
        if not re.fullmatch(r"(notify|script)\.[a-z0-9_]+", str(t)):
            raise ConfigError(f"{where}: {t!r} is not a notify.* or script.* action")
    if len(set(map(str, targets))) != len(targets):
        raise ConfigError(f"{where}: listed twice")
    return tuple(map(str, targets))


@dataclass(frozen=True)
class NotifyTargets:
    """notify: who gets the phone notifications. Each one is sent to every target with the Companion
    app's data for Android and iOS (core/notify.py)."""
    # notify.* actions (notify.mobile_app_<phone>) or script.* (given title, message, data)
    targets: tuple = _opt((), _targets, required="at least one notify.mobile_app_<phone> (or a script.*)",
                          help="Who gets the phone notifications: notify.mobile_app_<phone> actions, or script.* "
                               "(given title, message, data).")
    without_panel: tuple = _opt((), lambda v, where: _targets(v, where) if v else (), kind="yaml",
                                help="Those of the targets whose owner isn't a Home Assistant admin. The Vigie panel is for "
                                     "admins: a tap on a notification opens it for the others, never for these.")
    critical: bool = _opt(False, _flag,
                          help="iOS: alarm-level notifications are critical alerts (they ring through silent mode).")


def _action(v: Any, where: str) -> str:
    action = str(v or "")
    if action and not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", action):
        raise ConfigError(f"{where}: an action (domain.name), got {action!r}")
    return action


@dataclass(frozen=True)
class Panel:
    """The sidebar panel's display settings (nothing the engine uses)."""
    timeline_hours: float = _opt(3.0, _n(float, gt=0, hi=MAX_TIMELINE_HOURS), unit="h",
                                 help="Width of each camera's event timeline (also selectable in the panel).")
    on_save: str = _opt("", _action, kind="text",
                        help="An action called with {message} after the panel saved the settings (e.g. a git commit)."
                             " Empty: none.")


def _waha_url(v: Any, where: str) -> str:
    url = str(v).rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise ConfigError(f"{where}: http(s)://host:port of WAHA")
    return url


def _chats(suffixes: tuple, what: str) -> _Reader:
    """One chat id or a list of them -> a tuple of ids (empty entries dropped)."""
    def read(v: Any, where: str) -> tuple:
        items = v if isinstance(v, (list, tuple)) else [v]
        out = tuple(str(c).strip() for c in items if c and str(c).strip())
        for c in out:
            if not c.endswith(suffixes):
                raise ConfigError(f"{where}: {c!r} is not {what}")
        if len(set(out)) != len(out):
            raise ConfigError(f"{where}: listed twice")
        return out
    return read


def _test_chat(v: Any, where: str) -> str:
    test = str(v or "")
    if test and not test.endswith(("@g.us", "@c.us")):
        raise ConfigError(f"{where}: the owner's own chat (…@c.us or …@g.us)")
    return test


@dataclass(frozen=True)
class WhatsApp:
    """whatsapp: the alert groups and the visitor chats, through a WAHA bridge (vigie docs/whatsapp.md).
    Being in a chat is the permission: anyone there may send that chat's commands. Absent (no url): off."""
    url: str = _opt("", _waha_url, required=True, kind="text",
                    help="WAHA's base URL, e.g. http://<add-on hostname>:3000.")
    api_key: str = _opt("", _secret_text, required=True,
                        help="WAHA's X-Api-Key, as it is or as !secret <key>.")
    session: str = _opt("default", _text,
                        help="The WAHA session.")
    webhook_id: str = _opt("", _secret_text, required=True,
                           help="The Home Assistant webhook WAHA posts the messages to: a long random text, as it is or as !secret <key>.")
    hmac_key: str = _opt("", _secret_text, required=True,
                         help="WAHA signs every webhook with it, as it is or as !secret <key>.")
    # groups told of an alarm going off while away (…@g.us): family, friends, neighbours…
    alert_chats: tuple = _opt((), _chats(("@g.us",), "a group id (…@g.us)"),
                              help="Groups told of an alarm going off while away (…@g.us): family, neighbours…")
    # chats that turn visitor mode on and off (…@g.us or …@c.us): pet sitter, guests…
    visitor_chats: tuple = _opt((), _chats(("@g.us", "@c.us"), "a chat id (…@g.us or …@c.us)"),
                                help="Chats that turn visitor mode on and off (…@g.us or …@c.us): a pet sitter, "
                                     "guests…")
    test_chat: str = _opt("", _test_chat, kind="text",
                          help="Your own chat with Vigie: every command, and what the alert groups would have got "
                               "while the sounds are off.")
    keepalive: bool = _opt(False, _flag,
                           help="Every Monday at 19:00, a short message to the test chat, so the WhatsApp Business "
                                "app on the phone stays active. Needs test_chat.")
    # would have got while the sounds are off or while there is no alert group
    home: str = _opt("", _text,
                     help="The home's name in the messages (empty: the default wording).")
    start_after: int = _opt(30, _n(lo=1), unit="s",
                            help="After the alarm goes off away, the alert groups are told this late (a mistake "
                                 "disarmed sooner never reaches them).")
    summary_collages: int = _opt(2, _n(lo=0, hi=5),
                                 help="Mosaics of 4 pictures sent with each summary after the key picture (0: the key"
                                      " picture alone).")

    @property
    def enabled(self) -> bool:
        return bool(self.url)


def normalize_phone(value: Any) -> str:
    """'+33 6 12 34 56 78' -> '33612345678'; 'lid:123' kept as is."""
    txt = str(value).strip()
    if txt.startswith("lid:"):
        return txt
    digits = "".join(ch for ch in txt if ch.isdigit())
    return digits[2:] if digits.startswith("00") else digits  # 0033… = +33…


@dataclass(frozen=True)
class Config:
    """The configuration, one sub-object per section (same names as in it). `zones` is the house; `cameras`,
    `sirens`, `speakers`, the contacts, `privacy` and `capture.rooms` are views of it, built at parsing."""
    main_doors: dict[str, str]  # entity -> label (contacts with main: true, every zone)
    other_contacts: dict[str, str]  # entity -> label
    sirens: dict[str, Siren]  # the sirens with an entity of their own (zigbee, siren.*), every zone, by key
    speakers: dict[str, tuple]  # zone -> its Speakers (zones with speakers only)
    zones: dict[str, Zone] = field(default_factory=dict)
    notify: NotifyTargets = field(default_factory=NotifyTargets)  # phone notifications (required)
    messages: dict[str, Spoken] = field(default_factory=dict)  # every spoken kind (core/messages.py)
    notifications: dict[str, NotifySetting] = field(default_factory=dict)  # every notification kind
    cameras: dict[str, Camera] = field(default_factory=dict)  # the zones with a camera, by zone key
    blinds: Optional[str] = None
    privacy: tuple = ()  # PrivacyCam
    entry: Entry = field(default_factory=Entry)
    tts: Tts = field(default_factory=Tts)
    triggered: Triggered = field(default_factory=Triggered)
    night: Night = field(default_factory=Night)
    home_and_night: HomeAndNight = field(default_factory=HomeAndNight)
    internet: Internet = field(default_factory=Internet)
    vision: Vision = field(default_factory=Vision)
    drive: Drive = field(default_factory=Drive)
    garden: Garden = field(default_factory=Garden)
    tamper: Tamper = field(default_factory=Tamper)
    sensor_health: SensorHealth = field(default_factory=SensorHealth)
    lights: Lights = field(default_factory=Lights)
    contact_rooms: dict[str, str] = field(default_factory=dict)  # contact entity -> its zone
    person_check: PersonCheck = field(default_factory=PersonCheck)
    offline: Offline = field(default_factory=Offline)  # the person detections while the internet is down
    capture: Capture = field(default_factory=Capture)
    arming: Arming = field(default_factory=Arming)
    visits: Visits = field(default_factory=Visits)
    panel: Panel = field(default_factory=Panel)
    retention: Retention = field(default_factory=Retention)
    summary: SummaryCfg = field(default_factory=SummaryCfg)
    whatsapp: WhatsApp = field(default_factory=WhatsApp)
    sounds: Sounds = field(default_factory=Sounds)
    prompts: Prompts = field(default_factory=Prompts)
    storage: Storage = field(default_factory=Storage)
    language: str = "en"  # the messages' and notifications' language (LANGUAGES), and the summary's
    vacation: Vacation = field(default_factory=Vacation)  # presence simulation while away (core/vacation.py)
    alarm: AlarmCore = field(default_factory=AlarmCore)  # Vigie as the alarm: its delays
    access: tuple[Access, ...] = ()  # who can come in: residents, visitors, Google
    hazards: dict[str, Hazard] = field(default_factory=dict)  # fire, leak and the house's own, by key
    duress: DuressCfg = field(default_factory=DuressCfg)  # a silent call for help (core/duress.py)

    @property
    def language_name(self) -> str:
        """The language's English name, as the prompts say it (French)."""
        return LANGUAGES[self.language]

    @property
    def residents(self) -> tuple[Access, ...]:
        """Who lives here."""
        return tuple(a for a in self.access if a.type == RESIDENT)

    @property
    def resident_entities(self) -> tuple[str, ...]:
        """What says that each resident is home (one without a presence doesn't count)."""
        return tuple(e for a in self.residents for e in a.presence)

    @property
    def visitor_devices(self) -> dict[str, str]:
        """What says that each visitor is here: entity -> their name."""
        return {e: a.name for a in self.access if a.type == VISITOR for e in a.presence}

    @property
    def google(self) -> Optional[Access]:
        """Google Assistant's entry (None: no Google entity)."""
        return next((a for a in self.access if a.google), None)

    def label(self, entity: str) -> str:
        return self.main_doors.get(entity) or self.other_contacts.get(entity) or entity

    def speakers_of(self, key: str) -> tuple:
        """The Speakers of a message target: a zone's speakers, or the garden warning's (GARDEN_SPEAKER)."""
        if key == GARDEN_SPEAKER:
            return self.garden.speakers
        return self.speakers.get(key, ())

    def speaker_key(self, name: str) -> str:
        """The message target of a name as a user writes it (a message's `speakers`, the test services): a zone, or
        "garden", the garden warning's speakers when there are some."""
        return GARDEN_SPEAKER if name == SPEAKER_GARDEN and self.garden.speakers else name

    @staticmethod
    def speaker_name(key: str) -> str:
        """A message target as a user writes it (the journal): speaker_key's inverse."""
        return SPEAKER_GARDEN if key == GARDEN_SPEAKER else key

    def entry_sirens(self) -> list[str]:
        """The sirens that chime during the entry countdown: the entry zone's whose kind has a chime."""
        zone = self.zones.get(self.entry.zone)
        return [k for k in (zone.sirens if zone else ()) if getattr(self.sounds.chime, self.sirens[k].kind) is not None]

    def capture_pace(self, room: str) -> tuple[float, float]:
        """(every, hd_every) of this camera's capture: its own `every` / `hd_every`, else `capture`'s."""
        cam = self.cameras[room]
        return (cam.every if cam.every is not None else self.capture.every,
                cam.hd_every if cam.hd_every is not None else self.capture.hd_every)

    def detectors(self) -> dict[str, Detector]:
        """entity -> Detector, every zone's (smoke, leak…)."""
        return {d.entity: d for z in self.zones.values() for d in z.detectors}

    def hazard_text(self, hazard: Hazard, label: str) -> str:
        """What is said when this hazard's detectors `label` go off."""
        return self.message(hazard.message, label=label, **({"hazard": hazard.name} if hazard.message == "hazard" else {}))

    def hazard_messages(self) -> list[str]:
        """The message of every detector going off alone, for those that may be said (generated in advance)."""
        out = {}
        for d in self.detectors().values():
            h = self.hazards[d.hazard]
            if self.spoken(h.message).enabled and any(h.warn(s).voice for s in HAZARD_SITUATIONS):
                out[self.hazard_text(h, d.name)] = None
        return list(out)

    def check_sensors(self) -> dict[str, Sensor]:
        """entity -> Sensor, the sensors that start their zone camera's person check."""
        return {s.entity: s for z in self.zones.values() for s in z.sensors if s.check}

    @property
    def llm(self) -> bool:
        """A vision model is configured (`gemini:` with an api_key, or `openai:`): person checks by LLM,
        camera checks during the alarm, summaries. Without one, cameras still capture, and their sensors use
        `check: trust / record`."""
        return bool(self.vision.provider)

    @property
    def siren_refresh(self) -> float:
        """How often (s) a siren that must go on is switched on again: before the shortest of those in use stops by itself,
        with a third of its duration to spare, 60 s at most."""
        kinds, snd = {s.kind for s in self.sirens.values()}, self.sounds.alarm
        plays = [(snd.zigbee or {}).get("duration")] if "zigbee" in kinds else []
        if "siren" in kinds:
            plays.append((snd.siren or {}).get("duration") or SIREN_UNKNOWN)
        if self.sound_speakers():
            plays.append((snd.speaker or {}).get("length"))
        shortest = min((p for p in plays if p), default=SIREN_UNKNOWN)
        return max(shortest * 2 / 3, shortest - 60, SIREN_REFRESH_MIN)

    def check_mode(self, zone: str) -> str:
        """The `check` of the zone's first sensor that has one ("ai", "trust", "record"; "" none)."""
        return next((s.check for s in self.zones[zone].sensors if s.check), "") if zone in self.zones else ""

    def checked(self, zone: str) -> bool:
        """The zone has a sensor that starts its camera's person check (its presence, an alarm sensor when away)."""
        return zone in self.zones and any(s.check for s in self.zones[zone].sensors)

    def zone_of_area(self, area: Optional[str]) -> Optional[str]:
        """The zone whose `area` is this HA area, or None."""
        return next((z.key for z in self.zones.values() if area and z.area == area), None)

    def message(self, key: str, **kw: Any) -> str:
        """A spoken kind's text, formatted (said or not: `say` checks `enabled`)."""
        return self._format(self.message_template(key), key, kw)

    def _format(self, text: str, key: str, kw: dict) -> str:
        """A text with its values; Vigie's own when that fails (one tolerated at the start, like {who[0]}): a
        countdown or an alarm goes on whatever its words."""
        try:
            return text.format(**kw)
        except (LookupError, ValueError, TypeError, AttributeError):
            return DEFAULT_MESSAGES[self.language].get(key, key).format(**kw)

    def timing_message(self, key: str, timing: Timing, seconds_left: float) -> str:
        """The text of a timed kind's `before` entry, with seconds_left / minutes_left."""
        text = timing_text(self.language, key, timing, self.message_template(key))
        return self._format(text, key, {"seconds_left": int(round(seconds_left)), "minutes_left": int(round(seconds_left / 60))})

    def message_template(self, key: str) -> str:
        m = self.messages.get(key)
        return m.text if m else DEFAULT_MESSAGES[self.language].get(key, key)

    def say(self, key: str, zones: Any, text: Optional[str] = None, **kw: Any) -> list:
        """The Say commands of a spoken kind: none if it is turned off; on its `speakers` if set, else on `zones`
        (zone keys, or GARDEN_SPEAKER; "" skipped). `text`: already formatted (a timed entry's)."""
        m = self.messages.get(key)
        if m is not None and not m.enabled:
            return []
        targets = [self.speaker_key(s) for s in m.speakers] if m is not None and m.speakers is not None else [z for z in zones if z]
        said = text if text is not None else self.message(key, **kw)
        return [Say(t, said, m.volume if m is not None else None) for t in targets if self.speakers_of(t)]

    def notifying(self, kind: str) -> bool:
        """The notification kind is on (notifications.<kind>.enabled): for a kind off by default, not built."""
        n = self.notifications.get(kind)
        return n is None or n.enabled

    def spoken(self, key: str) -> Spoken:
        return self.messages[key]

    def fixed_messages(self) -> dict[str, str]:
        """key -> text of the messages Vigie says with known words (pre-generated, offered by the Tests tab): the
        kinds without placeholders, each timed entry as <kind>.<seconds>, `arming` with the away exit delay, `welcome` and `no_door` with
        their entry delay."""
        out: dict[str, str] = {}
        for key, m in self.messages.items():
            if not m.enabled:
                continue
            for t in m.before:
                out[f"{key}.{t.before}"] = self.timing_message(key, t, t.before)
            if key == "arming":
                exit_s = float(self.alarm.exit.get(ARMED_AWAY) or 0)
                out[key] = self.message(key, seconds_left=int(exit_s), minutes_left=int(round(exit_s / 60)))
            elif key == "welcome":
                out[key] = self.message(key, seconds_left=self.alarm.entry)
            elif key == "no_door":  # must be ready: the internet may be cut on purpose
                out[key] = self.message(key, seconds_left=min(self.alarm.entry, self.alarm.entry_no_door))
            elif not SPOKEN[key].placeholders:
                out[key] = self.message(key)
        return out

    def sample_messages(self) -> dict[str, str]:
        """key -> text of every spoken kind with made-up values (the Tests tab), each timed entry as
        <kind>.<seconds>: what `fixed_messages` holds, plus the kinds with a contact, zone or name in them."""
        door = next(iter(self.main_doors.values()), self.t("journal.door_fallback"))
        zone = next((z.name for z in self.zones.values()), "")
        values = {**SAMPLE, "label": door, "labels": door, "zone": zone, "name": next(iter(self.cameras), ""), "who": ""}
        out = self.fixed_messages()
        for key, m in self.messages.items():
            kind = SPOKEN[key]
            if key not in out and not kind.timed:
                out[key] = self.message(key, **{p: values[p] for p in kind.placeholders})
        return out

    def t(self, key: str, /, **kw: Any) -> str:
        """A text of the string catalogue (core/lang/) in this house's language."""
        return tr(self.language, key, **kw)

    def sirens_for(self, group: str) -> tuple[list[str], list[str]]:
        """(siren keys, speaker siren entities) of a full-siren group: every zone's away, the zones
        with `night: full` at night."""
        zones = [z for z in self.zones.values() if group != FULL_NIGHT or z.night == "full"]
        return [k for z in zones for k in z.sirens], [e for z in zones for e in z.sound_speakers]

    def sound_speakers(self) -> list[str]:
        """Every speaker siren (the alarm sound), every zone."""
        return [e for z in self.zones.values() for e in z.sound_speakers]

    def leds_for(self) -> list[tuple[str, str]]:
        """(camera, LED switch) lit while the alarm is pending or triggered: every camera with a `led`."""
        return [(c.key, c.led) for c in self.cameras.values() if c.led]


# --------------------------------------------------------------------------- parsing

# The configuration's sections (the parsers read each; any other key is a typo, an error)
_TOP_KEYS = ("alarm", "zones", "sounds", "entry", "night", "tts", "notify", "blinds", "triggered", "garden", "tamper",
             "lights", "person_check", "capture", "arming", "gemini", "openai", "drive", "messages", "notifications", "panel",
             "retention", "summary", "whatsapp", "visits", "prompts", "language", "storage",
             "vacation", "hazards", "offline", "sensor_health", "duress", "access", "internet", "home_and_night")


def _on(raw: Any, where: str = "", needs: str = "") -> bool:
    """A section that turns its feature on is there: even empty ({}), it is then checked (Settings shows it on).
    `needs`: the setting it can't be on without."""
    if raw is None or raw is False:
        return False
    if needs and not raw:
        stricter(ConfigError(f"{where}.{needs}: missing"), f"{where}: there but empty, so it is off: remove it, or set {where}.{needs}")
        return False
    return True


def _req(d: dict, key: str, where: str) -> Any:
    if key not in d or d[key] in (None, ""):
        raise ConfigError(f"{where}: missing '{key}'")
    return d[key]


def parse_config(raw: Any, tolerated: Optional[list[str]] = None) -> Config:
    """Validate the configuration, in its current shape: an older document goes through core/document.py's `current`
    first, or its old keys are refused here. `tolerated`: a list, at a start: what a public release accepted and a
    save now refuses is accepted, each with a warning added to it (core/tolerance.py)."""
    try:
        with tolerating(tolerated):
            return _validate(_parse(raw))
    except ConfigError:
        raise
    except (TypeError, ValueError, AttributeError, IndexError, KeyError) as err:
        # a list where a mapping is expected...: still a clear startup error
        raise ConfigError(f"the configuration: bad value ({type(err).__name__}: {err})") from None


def _notify_targets(raw: Any) -> NotifyTargets:
    """notify: {targets: [notify.* | script.*], critical}. A bare list is the targets."""
    return _section(NotifyTargets, {"targets": raw} if isinstance(raw, list) else raw, "notify")


def _visits(raw: Any) -> Visits:
    visits = _section(Visits, raw, "visits")
    if visits.max < visits.idle:
        raise ConfigError("visits.max: at least visits.idle")
    return visits


def _recording_events(value: Any, where: str) -> str:
    """`recordings.events`: true (a plain recording), false (footage only: "") or the type of its events."""
    if value is True or value is False:
        return "recording" if value else ""
    if value not in SENSOR_KINDS:
        raise ConfigError(f"{where}: expected true, false, {' or '.join(SENSOR_KINDS)}, got {value!r}")
    return value


def _recordings(value: Any, where: str) -> tuple[Optional[str], str, str, bool, str]:
    """A camera's `recordings`: a folder, or {path, folders, time, reindex, events} -> (folder, folders, time, reindex, events)."""
    if not isinstance(value, dict):
        return _folder(value, where), DEFAULT_FOLDERS, DEFAULT_TIME, False, "recording"
    _mapping(value, where, ("path", "folders", "time", "reindex", "events"))
    folders = str(value.get("folders", DEFAULT_FOLDERS) or "").strip("/")
    time = str(value.get("time") or DEFAULT_TIME)
    if err := check_time_format(folders, FOLDER_DIRECTIVES):
        raise ConfigError(f"{where}.folders: {err}")
    if ".." in folders.split("/"):
        raise ConfigError(f"{where}.folders: no '..'")
    if err := check_time_format(time):
        raise ConfigError(f"{where}.time: {err}")
    if not all(f"%{d}" in time for d in ("m", "d", "H", "M", "S")) or not ("%Y" in time or "%y" in time):
        raise ConfigError(f"{where}.time: needs the year, month, day, hour, minute and second")
    if value.get("path") in (None, ""):
        raise ConfigError(f"{where}.path: missing")
    return (_folder(value["path"], f"{where}.path"), folders, time, _flag(value.get("reindex", False), f"{where}.reindex"),
            _recording_events(value.get("events", True), f"{where}.events"))


def _frigate(value: Any, where: str, key: str) -> Optional[FrigateCam]:
    """A camera's `frigate`: absent, null or false: none; true or a mapping: its FrigateCam."""
    if value is None or value is False:
        return None
    if value is True:
        value = {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: expected a mapping ({{camera, copy, before, max, pause_in_privacy, events}}), true or false, "
                          f"got {value!r}")
    return _section(FrigateCam, value, where, key=key)


def _folder(value: Any, where: str) -> Optional[str]:
    if value in (None, ""):
        return None
    path = str(value).rstrip("/")
    if not path.startswith("/media/") or ".." in path.split("/"):
        raise ConfigError(f"{where}: expected a folder under /media, got {value!r}")
    return path


def _sound_url_fn(v: Any, where: str) -> str:
    url = str(v)
    if not url.startswith(("/", "http://", "https://")):
        raise ConfigError(f"{where}: a URL (/local/… or http…), got {url!r}")
    return url


_sound_url = _Read(_sound_url_fn, "text")


# The sounds' settings, a dict each (Sound): key -> reader.
_ZIGBEE_SOUND = {"melody": _n(), "volume": _choice("low", "medium", "high"), "duration": _timed(_n(), "s")}  # a Zigbee siren's
_ZIGBEE_ALARM = {**_ZIGBEE_SOUND, "duration": _timed(_n(lo=30, hi=600), "s")}  # the siren stops by itself after it
_SPEAKER_SOUND = {"loud": _sound_url, "quiet": _sound_url, "length": _timed(_n(), "s")}  # the files' URLs, their seconds
_SIREN_SOUND = {"tone": _raw, "volume_level": _maybe(_n(float, lo=0, hi=1)), "duration": _maybe(_timed(_n(), "s"))}  # siren.turn_on's


def _sounds(raw: Any) -> Sounds:
    """sounds: {alarm: {zigbee, speaker, siren}, chime: {zigbee, siren}}: each kind's way, defaults for the rest.
    A kind set to null in the chime: that kind doesn't chime."""
    raw = _mapping(raw, "sounds", ("alarm", "chime"))
    d = Sounds()
    a = _mapping(raw.get("alarm"), "sounds.alarm", ("zigbee", "speaker", "siren"))
    c = _mapping(raw.get("chime"), "sounds.chime", ("zigbee", "siren"))
    alarm = Sound(zigbee={**(d.alarm.zigbee or {}), **_read(_ZIGBEE_ALARM, a.get("zigbee"), "sounds.alarm.zigbee")},
                  speaker={**DEFAULT_CAMERA_SOUND, **_read(_SPEAKER_SOUND, a.get("speaker"), "sounds.alarm.speaker")},
                  siren=_read(_SIREN_SOUND, a.get("siren"), "sounds.alarm.siren"))
    chime = Sound(zigbee=(None if "zigbee" in c and c["zigbee"] is None
                          else {**(d.chime.zigbee or {}), **_read(_ZIGBEE_SOUND, c.get("zigbee"), "sounds.chime.zigbee")}),
                  siren=_read(_SIREN_SOUND, c["siren"], "sounds.chime.siren") if c.get("siren") is not None else None)
    return Sounds(alarm=alarm, chime=chime)


def _vision(raw: dict) -> Vision:
    """`gemini:` (with an api_key) or `openai:`, one at most."""
    has_gemini, has_openai = _on(raw.get("gemini")), _on(raw.get("openai"))
    if has_gemini and has_openai:
        err = ConfigError("gemini and openai: one vision model provider, not both")
        if {} not in (raw["gemini"], raw["openai"]):
            raise err
        stricter(err, "gemini and openai: only one can be there, so the empty one is off: remove it")
        has_gemini, has_openai = raw["gemini"] != {}, raw["openai"] != {}
    if has_openai and raw["openai"] == {}:
        stricter(ConfigError("openai.strong: at least one model"),
                 "openai: there but empty, so it is off: remove it, or set openai.strong")
        return Vision()
    if has_openai:
        oa = _mapping(raw["openai"], "openai", ("url", "api_key", "fast", "strong"))
        url = str(oa.get("url") or OPENAI_URL).rstrip("/")
        if not re.fullmatch(r"https?://\S+", url):
            raise ConfigError(f"openai.url: an http(s) URL, got {url!r}")
        return Vision(provider="openai", api_key=str(oa.get("api_key") or ""), url=url,
                      fast=_models(oa.get("fast"), "openai.fast"), strong=_models(oa.get("strong"), "openai.strong"))
    if not has_gemini:
        return Vision()
    gm = _mapping(raw["gemini"], "gemini", ("api_key", "fast", "strong"))
    fast, strong = _models(gm.get("fast"), "gemini.fast"), _models(gm.get("strong"), "gemini.strong")
    if not gm.get("api_key"):
        stricter(ConfigError("gemini.api_key: missing"), "gemini: no api_key, so no vision model: set gemini.api_key, or remove gemini")
        return Vision()
    return Vision(provider="gemini", api_key=str(gm["api_key"]), fast=fast, strong=strong)


def _models(v: Any, where: str) -> tuple:
    if v is None:
        return ()
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not all(isinstance(m, str) and m for m in v):
        raise ConfigError(f"{where}: a list of model names")
    return tuple(v)


def _siren(value: Any, where: str) -> tuple[str, str, tuple]:
    """A zone's siren (an entity, or {entity, duration, melody, volume}) -> (entity, kind, zigbee entities).
    Its domain says its kind: switch.* a Zigbee2MQTT siren ("zigbee"), siren.* HA's siren domain ("siren"),
    media_player.* a speaker playing the alarm sound ("speaker")."""
    if isinstance(value, dict):
        _mapping(value, where, ("entity", "duration", "melody", "volume"))
    ent = str((value.get("entity") if isinstance(value, dict) else value) or "")
    domain = ent.split(".", 1)[0] if "." in ent else ""
    named = [k for k in ("duration", "melody", "volume") if isinstance(value, dict) and k in value]
    if named and domain != SIREN_ZIGBEE_DOMAIN:
        raise ConfigError(f"{where}: duration, melody and volume are for a Zigbee siren (switch.*)")
    if domain in (SIREN_SPEAKER_DOMAIN, SIREN_HA_DOMAIN):
        return ent, "speaker" if domain == SIREN_SPEAKER_DOMAIN else "siren", ()
    if domain == SIREN_ZIGBEE_DOMAIN:
        if named:
            if len(named) != 3:
                raise ConfigError(f"{where}: name all of duration (number.*), melody and volume (select.*), or none")
            return ent, "zigbee", (str(_entity(value["duration"], "number", f"{where}.duration", required=True)),
                                   str(_entity(value["melody"], "select", f"{where}.melody", required=True)),
                                   str(_entity(value["volume"], "select", f"{where}.volume", required=True)))
        if not ent.endswith("_alarm"):
            raise ConfigError(f"{where}: switch.<id>_alarm (a NEO), or name its duration, melody and volume "
                              f"entities: {{entity: {ent}, duration: number.…, melody: select.…, volume: select.…}}")
        return ent, "zigbee", ()
    raise ConfigError(f"{where}: a Zigbee siren (switch.<id>_alarm), a siren.* or a speaker (media_player.*), "
                      f"got {ent or value!r}")


def _camera(zone: Zone, c: Any, where: str) -> tuple[Camera, Optional[PrivacyCam]]:
    """A zone's camera -> (its Camera, with the zone's settings, its PrivacyCam if it has `privacy:`)."""
    if not isinstance(c, dict):
        raise ConfigError(f"{where}: expected a mapping (image, hd, person…)")
    vals = _read(Camera, c, where, extra=("privacy", "recordings", "timeouts", "frigate"))
    if vals.get("host") and not HOST_RE.fullmatch(vals["host"]):
        raise ConfigError(f"{where}.host: an IP address or a host name, got {vals['host']!r}")
    raw_priv = c.get("privacy", True)
    if raw_priv is None or raw_priv is False:  # not to be read as the defaults
        raise ConfigError(f"{where}.privacy: a mapping (never private: {{watch_during: [{', '.join(WATCH_SITUATIONS)}]}})")
    if raw_priv is True:
        raw_priv = {}  # or absent: the defaults (no shutter: Vigie keeps the camera private itself)
    defaults = {"watch_during": tuple(s for s in WATCH_DEFAULT if not (s == "home_and_night" and zone.night == "off"))}
    priv = _section(PrivacyCam, raw_priv, f"{where}.privacy", key=zone.key, defaults=defaults)
    if priv.switch is None:
        priv = replace(priv, switch=logical_switch(zone.key), logical=True)
    else:
        vals["privacy_switch"] = priv.switch
    rec_path, rec_folders, rec_time, rec_reindex, rec_events = _recordings(c.get("recordings"), f"{where}.recordings")
    vals.update(_read(Camera, c.get("timeouts"), f"{where}.timeouts", part="timeouts"))
    vals["frigate"] = _frigate(c.get("frigate"), f"{where}.frigate", zone.key)
    return Camera(key=zone.key, **vals, recordings=rec_path, recordings_folders=rec_folders,
                  recordings_time=rec_time, recordings_reindex=rec_reindex, recordings_events=rec_events, night=zone.night, note=zone.note), priv


_ZONE_KEY = re.compile(r"(?=.*[a-z_])[a-z0-9_]+")  # the panel's CFG_KEY (www/js/config.js)


def _zones(raw: Any) -> tuple[dict, dict, list, dict]:
    """zones: -> ({key: Zone}, {key: Siren}, [PrivacyCam], {contact: (zone, label, main)})."""
    if not isinstance(raw, dict) or not raw:
        raise ConfigError("zones: expected a mapping zone -> {camera, contacts, sirens, speakers…}")
    zones, sirens, priv, contacts, owner = {}, {}, [], {}, {}  # owner: entity -> where it is (once only)

    def once(ent: str, where: str) -> None:
        if ent in owner:
            raise ConfigError(f"{where}: {ent} is already in {owner[ent]} (one place, one role)")
        owner[ent] = where

    for key, z in raw.items():
        key, where = str(key), f"zones.{key}"
        if not _ZONE_KEY.fullmatch(key):
            err = ConfigError(f"{where}: a zone key is lowercase letters without accents, digits and _, not digits only "
                              "(it names entities and folders; `name` is what is shown)")
            if not key.replace("_", "").isalnum() or key != key.lower():
                raise err
            stricter(err, f"{where}: a zone key takes lowercase letters without accents, digits and _, not digits only: some of the "
                          "zone's entities may be missing. Give it another key in the YAML (its `name` is what is shown)")
        vals = _read(Zone, z, where, extra=("camera", "contacts", "sirens", "speakers", "sensors", "detectors"),
                     defaults={"area": key, "name": key.replace("_", " ").capitalize().strip()})
        z = z or {}
        mine = []
        cs = z.get("contacts") or []
        if not isinstance(cs, list):
            raise ConfigError(f"{where}.contacts: a list of {{entity, name, main}}")
        for i, value in enumerate(cs):
            contact = _section(Contact, value, f"{where}.contacts[{i}]")
            once(contact.entity, f"{where}.contacts")
            contacts[contact.entity] = (key, contact.name, contact.main)
            mine.append(contact.entity)
        zig, sound = [], []
        srs = z.get("sirens") or []
        if not isinstance(srs, list):
            raise ConfigError(f"{where}.sirens: a list (switch.<id>_alarm, siren.*, media_player.*)")
        for i, sr in enumerate(srs):
            ent, kind, zent = _siren(sr, f"{where}.sirens[{i}]")
            once(ent, f"{where}.sirens")
            if kind == "speaker":
                sound.append(ent)
            else:
                skey = key if not zig else f"{key}_{len(zig) + 1}"
                if skey in sirens:  # a zone's second siren and the zone named so
                    stricter(ConfigError(f"{where}.sirens: the siren key '{skey}' is already taken by zone "
                                         f"{sirens[skey].zone} (rename the zone {skey})"),
                             f"{where}.sirens: two sirens would be named {skey}, so one gets another name: rename the zone {skey} "
                             "in the YAML")
                    # not the same: one of the two would never sound
                    skey = next(k for n in range(2, len(sirens) + 3) if (k := f"{key}_{n}") not in sirens)
                sirens[skey] = Siren(key=skey, entity=ent, zone=key, kind=kind, entities=zent)
                zig.append(skey)
        spk = []
        sps = z.get("speakers") or []
        if not isinstance(sps, list):
            raise ConfigError(f"{where}.speakers: a list of {{entity, volume}}")
        for i, sp in enumerate(sps):
            speaker = _section(Speaker, sp if isinstance(sp, dict) else {"entity": sp}, f"{where}.speakers[{i}]", key=key)
            once(speaker.entity, f"{where}.speakers")
            spk.append(speaker)
        sens = []
        ss = z.get("sensors") or []
        if not isinstance(ss, list):
            raise ConfigError(f"{where}.sensors: a list of {{entity, kind, check}}")
        for i, se in enumerate(ss):
            se = se if isinstance(se, dict) else {"entity": se}
            sensor = _section(Sensor, se, f"{where}.sensors[{i}]", extra=("offline",), zone=key,
                              offline=_sensor_offline(se.get("offline"), f"{where}.sensors[{i}].offline"))
            once(sensor.entity, f"{where}.sensors")
            sens.append(sensor)
        dets = []
        ds = z.get("detectors") or []
        if not isinstance(ds, list):
            raise ConfigError(f"{where}.detectors: a list of {{entity, hazard, name}}")
        for i, de in enumerate(ds):
            detector = _section(Detector, de, f"{where}.detectors[{i}]", zone=key)
            once(detector.entity, f"{where}.detectors")
            dets.append(detector if detector.name else replace(detector, name=vals["name"]))
        if any(x.check for x in sens) and z.get("camera") is None:
            raise ConfigError(f"{where}.sensors: check needs the zone's camera (it checks its pictures)")
        zone = Zone(key=key, **vals, contacts=tuple(mine), sirens=tuple(zig), sound_speakers=tuple(sound),
                    speakers=tuple(spk), sensors=tuple(sens), detectors=tuple(dets))
        if z.get("camera") is not None:
            camera, pc = _camera(zone, z["camera"], f"{where}.camera")
            zone = replace(zone, camera=camera)
            if not camera.alarm and (blind := next((i for i, x in enumerate(sens) if x.check == "ai"), None)) is not None:
                at = f"{where}.sensors[{blind}].check"
                stricter(ConfigError(f"{at}: not ai while the zone's camera has alarm: false (the vision model isn't to look at it)"),
                         f"{at}: ai, though the zone's camera has alarm: false. The vision model still looks at it when this sensor "
                         "detects someone: set check to trust, record or off, or alarm to true")
            if pc is not None:
                priv.append(pc)
        zones[key] = zone
    areas = [z.area for z in zones.values()]
    dup = sorted({a for a in areas if areas.count(a) > 1})
    if dup:
        raise ConfigError(f"zones: area {', '.join(dup)} in more than one zone")
    return zones, sirens, priv, contacts


def _warn(raw: Any, where: str) -> Optional[Warn]:
    """hazards.<key>.warn_…: {voice, sirens}; absent or null: None. A step that isn't there never comes."""
    if raw is None:
        return None
    raw = _mapping(raw, where, ("voice", "sirens"))
    return Warn(voice=None if raw.get("voice") is None else _section(WarnVoice, raw["voice"], f"{where}.voice"),
                sirens=None if raw.get("sirens") is None else _section(WarnSirens, raw["sirens"], f"{where}.sirens"))


def _records(cls: type[_T], raw: Any, where: str) -> Optional[tuple]:
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ConfigError(f"{where}: a list of {{{', '.join(_spec(cls))}}}")
    return tuple(_section(cls, x, f"{where}[{i}]") for i, x in enumerate(raw))


def _shut_offs(raw: Any, where: str) -> Optional[tuple]:
    out = []
    for i, x in enumerate(_records(ShutOff, raw, where) or ()):
        states = _SHUT_STATES[x.entity.split(".", 1)[0]]
        if x.to and x.to not in states:
            raise ConfigError(f"{where}[{i}].to: {' or '.join(states)} for {x.entity}, got {x.to}")
        out.append(x if x.to else replace(x, to=states[0]))
    if len({x.entity for x in out}) != len(out):
        raise ConfigError(f"{where}: an entity is listed twice")
    return None if raw is None else tuple(out)


_WARNS = ("warn_default", *(f"warn_{s}" for s in HAZARD_SITUATIONS))


def _hazards(raw: Any, language: str) -> dict[str, Hazard]:
    """hazards: {key: {name, warn_default, warn_home, warn_night, warn_away, notify, shut_off, record_for}}; `fire`
    and `leak` are always there, a key they don't write keeps their default."""
    raw = {} if raw is None else raw
    if not isinstance(raw, dict):
        raise ConfigError("hazards: expected a mapping of fire, leak or your own hazards")
    out = {"fire": Hazard("fire", name=tr(language, "hazards.fire"), warn_default=Warn(WarnVoice(), WarnSirens())),
           "leak": Hazard("leak", name=tr(language, "hazards.leak"))}
    for key, h in raw.items():
        key, where = str(key), f"hazards.{key}"
        if not _ZONE_KEY.fullmatch(key):
            raise ConfigError(f"{where}: a hazard's key is lowercase letters without accents, digits and _, not digits only")
        vals = _read(Hazard, h, where, extra=(*_WARNS, "notify", "shut_off"))
        h = h or {}
        vals |= {k: w for k in _WARNS if (w := _warn(h.get(k), f"{where}.{k}")) is not None}
        if (notify := _records(HazardNotify, h.get("notify"), f"{where}.notify")) is not None:
            if not notify:
                raise ConfigError(f"{where}.notify: at least one (remove the key for the phones)")
            vals["notify"] = notify
        if (shut := _shut_offs(h.get("shut_off"), f"{where}.shut_off")) is not None:
            vals["shut_off"] = shut
        if key not in BUILTIN_HAZARDS:
            if not vals.get("name"):
                raise ConfigError(f"{where}.name: missing (said in the messages)")
            if "warn_default" not in vals:
                raise ConfigError(f"{where}.warn_default: missing ({{}}: notifications only)")
        out[key] = replace(out.get(key) or Hazard(key), **vals)
    return out


def _sensor_offline(raw: Any, where: str) -> Optional[SensorOffline]:
    """A sensor's `offline`: a mode alone (record, trust), or a mapping. None: the general rule."""
    if raw is None or raw == "":
        return None
    if not isinstance(raw, dict):
        return _section(SensorOffline, {"mode": raw}, where)
    return _section(SensorOffline, raw, where)


def _offline(raw: Any) -> Offline:
    raw = _mapping(raw, "offline", ("enabled", "rule", "joint"))
    return _section(Offline, raw, "offline", extra=("rule", "joint"),
                    rule=_section(OfflineRule, raw.get("rule"), "offline.rule"),
                    joint=_section(OfflineJoint, raw.get("joint"), "offline.joint"))


def _garden(raw: Any, zones: dict) -> Garden:
    """garden: the garden watch (absent or null: none)."""
    if not _on(raw, "garden", "zone"):
        return Garden()
    vals = _read(Garden, raw, "garden", extra=("warning_volume",))
    if vals["zone"] not in zones:
        raise ConfigError(f"garden.zone: unknown zone '{vals['zone']}'")
    volume = _num(raw.get("warning_volume", 1.0), "garden.warning_volume", kind=float, lo=0, hi=1)
    return Garden(**vals, speakers=tuple(Speaker(key=GARDEN_SPEAKER, entity=e, volume=volume)
                                         for e in zones[vals["zone"]].sound_speakers))


def _parse(raw: Any) -> Config:
    """One pass over the configuration; cross-section checks are in _validate()."""
    if not isinstance(raw, dict):
        raise ConfigError("the configuration: expected a mapping")
    _mapping(raw, "", _TOP_KEYS)
    access = _access(raw.get("access"))
    zones, sirens, priv, contacts = _zones(_req(raw, "zones", "the configuration"))
    cams = {k: z.camera for k, z in zones.items() if z.camera is not None}
    main, other, rooms = {}, {}, {}
    for ent, (zone, label, is_main) in contacts.items():
        (main if is_main else other)[ent] = label
        rooms[ent] = zone
    if not main:
        raise ConfigError("zones: at least one contact with main: true (the main doors)")
    speakers = {k: z.speakers for k, z in zones.items() if z.speakers}

    entry = _section(Entry, raw.get("entry"), "entry")
    if not entry.zone:
        entry = Entry(zone=_entry_zone([rooms[e] for e in main], speakers))
    language = _language(raw.get("language"))
    night = _section(Night, raw.get("night"), "night")
    tts = _section(Tts, raw.get("tts"), "tts")
    sounds = _sounds(raw.get("sounds"))
    triggered = _section(Triggered, raw.get("triggered"), "triggered")
    garden = _garden(raw.get("garden"), zones)
    try:
        messages = parse_messages(raw.get("messages"), language,
                                  set(speakers) | ({SPEAKER_GARDEN} if garden.speakers else set()))
        notifications = parse_notifications(raw.get("notifications"), _targets)
    except MessageError as err:
        raise ConfigError(str(err)) from None
    panel = _section(Panel, raw.get("panel"), "panel")
    capture = _section(Capture, raw.get("capture"), "capture", rooms=tuple(k for k, c in cams.items() if c.capture))

    return Config(
        alarm=_section(AlarmCore, raw.get("alarm"), "alarm"), access=access, main_doors=main, other_contacts=other, contact_rooms=rooms, sirens=sirens, speakers=speakers,
        zones=zones,
        notify=_notify_targets(raw.get("notify")),
        messages=messages, notifications=notifications,
        cameras=cams, blinds=_entity(raw.get("blinds"), "cover", "blinds"),
        privacy=tuple(priv),
        entry=entry, tts=tts, triggered=triggered, night=night,
        vision=_vision(raw),
        drive=_section(Drive, raw.get("drive"), "drive"),
        storage=_section(Storage, raw.get("storage"), "storage"),
        garden=garden,
        tamper=_section(Tamper, raw.get("tamper"), "tamper"),
        internet=_section(Internet, raw.get("internet"), "internet"),
        home_and_night=_section(HomeAndNight, raw.get("home_and_night"), "home_and_night"),
        sensor_health=_section(SensorHealth, raw.get("sensor_health"), "sensor_health"),
        lights=_section(Lights, raw.get("lights"), "lights"),
        person_check=_section(PersonCheck, raw.get("person_check"), "person_check"),
        offline=_offline(raw.get("offline")),
        capture=capture,
        arming=_section(Arming, raw.get("arming"), "arming"), visits=_visits(raw.get("visits")),
        panel=panel,
        retention=_retention(raw.get("retention")),
        summary=_section(SummaryCfg, raw.get("summary"), "summary"),
        whatsapp=_whatsapp(raw.get("whatsapp")), sounds=sounds, prompts=_prompts(raw.get("prompts")),
        language=language,
        vacation=_vacation(raw.get("vacation")),
        hazards=_hazards(raw.get("hazards"), language), duress=_section(DuressCfg, raw.get("duress"), "duress"),
    )


def _entry_zone(main: list[str], speakers: dict) -> str:
    """The entry zone when it isn't written: the main doors'."""
    zones = list(dict.fromkeys(main))
    if len(zones) > 1:
        raise ConfigError(f"entry.zone: to write, as the main doors are in several zones ({', '.join(zones)})")
    if zones[0] not in speakers:
        raise ConfigError(f"entry.zone: to write, as the zone of the main doors ({zones[0]}) has no speaker for its messages")
    return zones[0]


def guessed_entry_zone(zones: Any) -> Optional[str]:
    """The entry zone a configuration document leaves to Vigie, from its `zones` as written; None: it can't tell."""
    zones = {k: z for k, z in zones.items() if isinstance(z, dict)} if isinstance(zones, dict) else {}
    main = [k for k, z in zones.items() for c in z.get("contacts") or () if isinstance(c, dict) and c.get("main") is True]
    try:
        return _entry_zone(main, {k: 1 for k, z in zones.items() if z.get("speakers")}) if main else None
    except ConfigError:
        return None


def _vacation(raw: Any) -> Vacation:
    try:
        return parse_vacation(raw)  # its keys are checked there
    except VacationError as err:
        raise ConfigError(str(err)) from None


def _language(raw: Any) -> str:
    lang = str(raw or "en")
    if lang not in LANGUAGES:
        raise ConfigError(f"language: one of {', '.join(LANGUAGES)}, got {lang!r}")
    return lang


def _prompts(raw: Any) -> Prompts:
    """prompts: each template must be text whose placeholders are its own (PROMPT_FIELDS)."""
    prompts = _section(Prompts, raw, "prompts")
    if "{frames}" not in prompts.person:
        raise ConfigError("prompts.person: must say {frames} (how the images are described)")
    return prompts


def _retention(raw: Any) -> Retention:
    r = _section(Retention, raw, "retention")
    if not r.full <= r.thin_until <= r.keep:
        raise ConfigError("retention: full <= thin_until <= keep")
    if r.recordings > r.keep:
        raise ConfigError("retention.recordings: at most retention.keep")
    if not r.full <= r.visit <= r.keep:
        raise ConfigError("retention.visit: between retention.full and retention.keep")
    return r


def _whatsapp(raw: Any) -> WhatsApp:
    if not _on(raw, "whatsapp", "url"):
        return WhatsApp()
    wa = _section(WhatsApp, raw, "whatsapp")
    chats = [*wa.alert_chats, *wa.visitor_chats, *([wa.test_chat] if wa.test_chat else [])]
    if not chats:
        raise ConfigError("whatsapp: at least one of alert_chats, visitor_chats, test_chat")
    if len(set(chats)) != len(chats):
        raise ConfigError("whatsapp: alert_chats, visitor_chats and test_chat must all be different chats")
    if wa.keepalive and not wa.test_chat:
        raise ConfigError("whatsapp.keepalive: needs whatsapp.test_chat")
    return wa


def _validate(cfg: Config) -> Config:
    """Checks across sections, once the whole Config is built."""
    for key, what in ((cfg.entry.zone, "entry.zone"), (cfg.night.zone, "night.zone")):
        if what == "night.zone" and not key:  # optional: no speaker where someone sleeps
            continue
        if key not in cfg.zones:
            raise ConfigError(f"{what}: unknown zone '{key}'")
        if not cfg.speakers.get(key):
            raise ConfigError(f"{what}: zone '{key}' has no speakers (its messages)")
    vs = cfg.vision.provider
    if vs and not cfg.vision.strong:
        raise ConfigError(f"{vs}.strong: at least one model")
    llm_sensors = [e for e, s in cfg.check_sensors().items() if s.check == "ai"]
    if llm_sensors and not vs:
        raise ConfigError(f"{llm_sensors[0]}: check: ai needs a vision model (gemini.api_key or openai); "
                          "without one, use check: trust (the detection alarms) or check: record (pictures only)")
    if bool(cfg.drive.credentials) != bool(cfg.drive.folder):
        raise ConfigError("drive: credentials and folder go together")
    if llm_sensors and not cfg.vision.fast:
        raise ConfigError(f"{vs}.fast: at least one model (the person check's first opinion)")
    rules = [("offline.rule", cfg.offline.rule)] + [(f"zones.{x.zone}.sensors: {x.entity}: offline", x.offline.over(cfg.offline.rule))
                                                   for z in cfg.zones.values() for x in z.sensors if x.offline]
    for where, rule in rules:
        if rule.detections > 1 and max(rule.apart, 1) * (rule.detections - 1) > rule.within:
            raise ConfigError(f"{where}: {rule.detections} detections {rule.apart} s apart never fit within {rule.within} s")
    if cfg.internet.main_link and not cfg.internet.ping:
        raise ConfigError("internet.main_link: only with a second link, beside internet.ping (with one link, internet.ping alone)")
    if cfg.internet.main_link and cfg.internet.main_link == cfg.internet.ping:
        raise ConfigError("internet.main_link: not the same as internet.ping, which answers through the second link too")
    for i, a in enumerate(cfg.access):
        if a.stay > cfg.visits.max:
            most = durations.text(cfg.visits.max)
            stricter(ConfigError(f"access[{i}].stay: at most visits.max ({most})"),
                     f"access[{i}].stay: longer than visits.max, so their visit ends after {most}: lower it, or raise visits.max")
    if cfg.offline.joint.zones > cfg.offline.joint.detections:
        raise ConfigError("offline.joint.zones: at most offline.joint.detections")
    if not cfg.garden.level2_after < cfg.garden.alarm_after:
        raise ConfigError("garden: level2_after must be shorter than alarm_after")
    if cfg.capture.hd_every < cfg.capture.every:
        raise ConfigError("capture.hd_every: at least capture.every (every image is then HD)")
    for room in cfg.capture.rooms:
        every, hd_every = cfg.capture_pace(room)
        if hd_every < every:
            raise ConfigError(f"zones.{room}.camera.hd_every: at least its `every` ({every:g} s; every image is then "
                              "HD): set both when only `every` is raised above the global `capture.hd_every`")
    for d in cfg.detectors().values():
        if d.hazard not in cfg.hazards:
            raise ConfigError(f"zones.{d.zone}.detectors: {d.entity}: unknown hazard '{d.hazard}' (known: {', '.join(cfg.hazards)})")
    for h in cfg.hazards.values():
        for i, n in enumerate(h.notify):
            for to in n.to:
                if (to == NOTIFY_GROUPS and not cfg.whatsapp.alert_chats) or (_CHAT.fullmatch(to) and not cfg.whatsapp.enabled):
                    raise ConfigError(f"hazards.{h.key}.notify[{i}].to: {to} needs "
                                      + ("whatsapp.alert_chats" if to == NOTIFY_GROUPS else "whatsapp"))
    if any(a.duress_code for a in cfg.access) and not cfg.duress.to:
        raise ConfigError("access: a duress code needs duress.to (who is told)")
    if NOTIFY_RESIDENTS in cfg.duress.to and not any(a.notify and a.presence for a in cfg.residents):
        raise ConfigError("duress.to: residents needs the `notify` and the `presence` of at least one of them (told while they are out)")
    if own := sorted({a.notify for a in cfg.residents if a.notify} & set(cfg.duress.to)):
        raise ConfigError(f"duress.to: {', '.join(own)} is a resident's phone, told even when they are home: write residents instead")
    for to in cfg.duress.to:
        if (to == NOTIFY_GROUPS and not cfg.whatsapp.alert_chats) or (_CHAT.fullmatch(to) and not cfg.whatsapp.enabled):
            raise ConfigError(f"duress.to: {to} needs " + ("whatsapp.alert_chats" if to == NOTIFY_GROUPS else "whatsapp"))
    if not cfg.person_check.escalate <= cfg.person_check.confirm:
        raise ConfigError("person_check: need escalate_threshold <= confirm_threshold")
    return cfg


def light_watched(cfg: Config, entity: str) -> bool:
    """Lights whose switching on during an alarm counts as a human sign."""
    if not entity.startswith("light."):
        return False
    return not any(entity == x or (x.startswith("*") and entity.endswith(x[1:])) for x in cfg.lights.exclude)
