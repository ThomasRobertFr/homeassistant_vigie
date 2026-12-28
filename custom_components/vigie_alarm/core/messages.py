"""The catalogue of what Vigie says and sends, and the configuration's `messages:` and `notifications:` sections.

Vigie keeps a fixed catalogue: every spoken message kind (SPOKEN) and every phone notification kind (NOTIFY).
A house turns a kind on or off (`enabled`), rewords it, routes it, and sets its level or volume; it never adds
one (that is an automation on Vigie's events). Every kind can be turned off.

`messages:` {kind: text, or {enabled, text, speakers, volume, before}}: `speakers` are zone keys (or "garden")
whose speakers say it instead of the default ones; `before` (timed kinds only: something with an end) is when
to say it, a list of seconds before the end, or of {before, text} for a text of its own.

`notifications:` {kind: {enabled, title, message, targets, level, before}}: `title`/`message` replace the
default texts (str.format templates, with the kind's placeholders); `targets` replaces notify.targets for this
kind; `level` replaces the level Vigie gives it.

A text's placeholders are the kind's, checked at parsing (an unknown one is refused). `migrate` turns an older
document into this shape (a plain string stays the text; entry.warnings becomes messages.entry_warning): parse_config
takes the current shape only, so a document goes through core/document.py's `current` first."""

from __future__ import annotations

import copy
import re
import string
from dataclasses import dataclass, field
from typing import Any, Optional

from .lang import DEFAULT_MESSAGES
from .tolerance import stricter

__all__ = ["SPOKEN", "NOTIFY", "LEVELS", "SPEAKERS_DEFAULT", "SPOKEN_GROUPS", "NOTIFY_GROUPS", "Spoken", "Timing", "NotifySetting", "NotifyOut", "MessageError",
           "parse_messages", "parse_notifications", "migrate", "deprecated", "superseded", "timing_text", "timings_due", "apply_notify", "all_targets",
           "SPEAKER_GARDEN"]

LEVELS = ("alarm", "important", "info", "low")
# where a spoken kind is said when its `speakers` is unset: the entry zone, the night zone, every zone with
# speakers, the garden warning's, the entry zone or the night zone at night, every zone or the night zone at
# night, the speaker the Tests tab picks
SPEAKERS_DEFAULT = ("entry", "night", "all", "garden", "entry_night", "all_night", "picked")
SPEAKER_GARDEN = "garden"  # the garden warning's speakers (garden.speakers), as a `speakers` entry


class MessageError(ValueError):
    """An invalid `messages:` or `notifications:` entry (config.py turns it into a ConfigError)."""


@dataclass(frozen=True)
class SpokenKind:
    key: str
    where: str  # where it is said by default, in words (the docs)
    help: str
    to: str = "entry"  # the same for the panel: one of SPEAKERS_DEFAULT
    enabled: bool = True
    placeholders: tuple = ()
    timed: bool = False  # takes `before`
    before: tuple = ()  # the default `before`, seconds, latest first


@dataclass(frozen=True)
class NotifyKind:
    key: str
    help: str
    level: str = "info"  # the level it is sent at, unless its notification says one (VARYING: here, the highest)
    enabled: bool = True
    placeholders: tuple = ()
    timed: bool = False
    before: tuple = ()
    routed: bool = False  # who gets it and its level are set elsewhere (hazards.<key>.notify), not here


_LEFT = ("seconds_left", "minutes_left")

SPOKEN: dict[str, SpokenKind] = {k.key: k for k in (
    SpokenKind("welcome", "the entry zone", "A countdown starts while away.", placeholders=("seconds_left",)),
    SpokenKind("no_door", "every zone's speakers", "Instead of the welcome: someone is indoors while away though no "
               "main door opened (alarm.entry_no_door).", "all", placeholders=("seconds_left",)),
    SpokenKind("entry_warning", "the entry zone", "Before the end of an away countdown, with the entry chime.",
               placeholders=_LEFT, timed=True, before=(60, 30)),
    SpokenKind("disarmed", "the entry zone", "Disarmed after a countdown or an alarm while away.",
               placeholders=("who",)),
    SpokenKind("night_door", "the night zone", "A contact opens at night (the countdown).", "night",
               placeholders=("label",)),
    SpokenKind("home_door", "the entry zone", "A contact opens in home mode (the countdown).", placeholders=("label",)),
    SpokenKind("intrusion", "every zone's speakers", "The alarm going off while away, again every "
               "triggered.message_every.", "all"),
    SpokenKind("night_intrusion", "the night zone, or the entry zone in home mode",
               "The alarm going off at night or in home mode, once.", "night"),
    SpokenKind("lights_off", "every zone's speakers", "A light switched on during an away alarm (turned off again).",
               "all"),
    SpokenKind("garden_warning", "the garden's speakers", "The garden watch's first level.", "garden"),
    SpokenKind("garden_night", "the night zone", "Someone still in the garden at night.", "night"),
    SpokenKind("arming", "the entry zone", "The exit delay starts; with `before`, also again before its end.",
               placeholders=_LEFT, timed=True),
    SpokenKind("open_at_arming", "the entry zone, or the night zone at night",
               "Arming with contacts open: they are ignored until disarmed.", "entry_night", placeholders=("labels",)),
    SpokenKind("armed", "the entry zone", "The exit delay is over: armed away. Home mode armed.", enabled=False),
    SpokenKind("night_armed", "the night zone", "Night mode armed.", "night", enabled=False),
    SpokenKind("visit_start", "the entry zone", "A visit starts.", placeholders=("who",)),
    SpokenKind("visit_ending", "the entry zone", "Before the end of a visit that has an end.",
               placeholders=_LEFT, timed=True, before=(300, 120)),
    SpokenKind("visit_over", "the entry zone", "A visit ends while the alarm is on."),
    SpokenKind("person_seen", "every zone's speakers", "The alarm going off while away: someone seen in a zone "
               "for the first time (instead of the next intrusion message).", "all", placeholders=("zone",)),
    SpokenKind("tamper", "every zone's speakers; at night the night zone, in home mode the entry zone",
               "The alarm going off: a watched camera or siren goes offline.", "all_night", placeholders=("name",)),
    SpokenKind("fire", "every zone's speakers", "A detector of the fire hazard goes off: said again and again "
               "(hazards.fire.warn_….voice).", "all", placeholders=("label",)),
    SpokenKind("leak", "every zone's speakers", "A detector of the leak hazard goes off (hazards.leak.warn_….voice).",
               "all", placeholders=("label",)),
    SpokenKind("hazard", "every zone's speakers", "A detector of a hazard of your own goes off.", "all",
               placeholders=("hazard", "label")),
    SpokenKind("test", "the speaker picked", "The Tests tab's test message.", "picked"),
)}

NOTIFY: dict[str, NotifyKind] = {k.key: k for k in (
    # the alarm itself
    NotifyKind("countdown", "A countdown starts, with its Disarm, Alarm now (and at night or in home mode I'm leaving) buttons.", "alarm",
               placeholders=("labels", "seconds")),
    NotifyKind("triggered", "The alarm goes off.", "alarm", placeholders=("reason",)),
    NotifyKind("home_during_alarm", "A resident comes home while the alarm goes off: it is not disarmed.", "alarm"),
    NotifyKind("resume", "Home Assistant restarted during an alarm.", "alarm"),
    NotifyKind("person_detected", "Before the alarm goes off: the person check (or a trusted sensor) confirms someone.", "alarm",
               placeholders=("zone",)),
    NotifyKind("person_seen", "While the alarm goes off: a camera check sees someone, or a trusted sensor detects them.", "alarm",
               placeholders=("zone", "description")),
    NotifyKind("no_image", "A detection the camera gave no image for: not checked.", "alarm",
               placeholders=("zone", "state")),
    NotifyKind("llm_unavailable", "A detection the vision model couldn't check.", "alarm",
               placeholders=("zone", "state")),
    # tampering
    NotifyKind("camera_lost", "A watched camera stops answering.", "important",
               placeholders=("name", "seconds")),
    NotifyKind("siren_lost", "A watched siren becomes unreachable.", "important",
               placeholders=("name", "seconds")),
    NotifyKind("internet_lost", "The internet is down while armed.", "important",
               placeholders=("seconds",)),
    NotifyKind("internet_recap", "The internet is back: what was detected meanwhile, and whether the alarm went off. Nothing "
               "happened: not sent.", "alarm", placeholders=("minutes", "detections", "zones", "reason")),
    NotifyKind("camera_back", "A lost camera answers again.", placeholders=("name",)),
    NotifyKind("siren_back", "A lost siren is reachable again.", placeholders=("name",)),
    NotifyKind("cameras_down", "Cameras unreachable at arming.", placeholders=("zones",)),
    NotifyKind("camera_blind", "While armed: cameras that answer but give no live image, from any source.", "important",
               placeholders=("zones",)),
    NotifyKind("camera_sees", "Those cameras give live images again.", placeholders=("zones",)),
    NotifyKind("frigate_down", "While armed: Frigate gives no live image of two cameras or more. It says whether "
               "the cameras' own are used.", "important", placeholders=("zones",)),
    NotifyKind("frigate_back", "Frigate's images are live again.", placeholders=("zones",)),
    NotifyKind("sirens_down", "Sirens unreachable at arming.", placeholders=("sirens",)),
    NotifyKind("contacts_lost", "Door or window contacts unreachable, while armed or at arming.", "important",
               placeholders=("labels",)),
    NotifyKind("contacts_back", "Every lost contact is reachable again."),
    NotifyKind("contact_tampered", "While armed: a contact's own tamper switch says its case was opened.", "important",
               placeholders=("label",)),
    NotifyKind("sensors_weak", "At arming: sensors with a low battery, an open case or not heard from (sensor_health).",
               placeholders=("labels",)),
    # the alarm going off
    NotifyKind("changes_seen", "A camera check sees signs of a burglary.", "alarm",
               placeholders=("zones", "changes")),
    NotifyKind("summary", "The incident summary, with its likelihood.", "alarm",
               placeholders=("label", "likelihood", "text")),
    NotifyKind("sirens_stopped", "The sirens stop: no sign of anyone for a while.", placeholders=("minutes",)),
    NotifyKind("sirens_restarted", "A sign turns the sirens back on.", "alarm", placeholders=("what",)),
    NotifyKind("incident_over", "The trigger time is over: back to armed (or disarmed, as before the alarm), with what was "
               "seen and the Drive link.",
               "important", placeholders=("minutes", "zones", "label", "likelihood", "folder")),
    # arming and disarming
    NotifyKind("armed", "Armed: the mode, and what was bypassed.", "low", enabled=False,
               placeholders=("mode", "labels")),
    NotifyKind("bypassed", "Armed with contacts open: ignored until disarmed.", "important",
               placeholders=("labels",)),
    NotifyKind("leaving", "The countdown's I'm leaving button: armed away.", placeholders=("seconds",)),
    NotifyKind("disarmed", "Disarmed from away or vacation: who and how.", "important",
               placeholders=("who", "how")),
    NotifyKind("code_refused", "A wrong alarm code (and the lock after too many).", "important",
               placeholders=("what",)),
    NotifyKind("muted", "Test mode: a siren (or a message) that would have sounded.", "low", placeholders=("what",)),
    # visits
    NotifyKind("visit_started", "A visit starts.", placeholders=("end", "source")),
    NotifyKind("visit_person", "Someone seen during a visit (recorded, no alert).", "important", enabled=False,
               placeholders=("zone",)),
    NotifyKind("visit_ending", "A visit ends soon.", enabled=False, placeholders=(*_LEFT, "until"), timed=True,
               before=(300,)),
    NotifyKind("visit_over", "A visit is over.", placeholders=("duration",)),
    # the garden
    NotifyKind("garden", "Someone in the garden while armed: the first level.", "important", placeholders=("what",)),
    NotifyKind("garden_still", "Still someone in the garden: the outdoor siren.", "important",
               placeholders=("minutes",)),
    NotifyKind("garden_clear", "Nobody left in the garden: the watch is over."),
    # fire, leaks and the house's own hazards
    NotifyKind("hazard", "A smoke, leak… detector goes off. Who gets it and its level: hazards.<key>.notify.", "alarm",
               placeholders=("hazard", "label"), routed=True),
    NotifyKind("hazard_unseen", "The voice and the sirens of a hazard ended and nobody has seen it. To the same phones.",
               "alarm", placeholders=("hazard", "label"), routed=True),
    NotifyKind("hazard_over", "A hazard's recording ended, with its Drive link.", "info",
               placeholders=("hazard", "label", "folder")),
    NotifyKind("shut_off_failed", "What a hazard shuts off (hazards.<key>.shut_off) didn't answer.", "alarm",
               placeholders=("hazard", "name")),
    NotifyKind("detector_lost", "A smoke, leak… detector is unavailable for a while, in any alarm state.", "important",
               placeholders=("labels",)),
    # services
    NotifyKind("drive_failed", "Drive is out of reach, or refuses pictures.", "important", placeholders=("error",)),
    NotifyKind("drive_back", "Drive answers again: what an outage held back is sent.", "info", placeholders=("files",)),
    NotifyKind("whatsapp_down", "Vigie's WhatsApp is down.", "important", placeholders=("text",)),
    NotifyKind("whatsapp_up", "Vigie's WhatsApp is back."),
    NotifyKind("whatsapp_keepalive", "The weekly reminder to open WhatsApp Business."),
    NotifyKind("whatsapp_disarm_failed", "A disarm asked from WhatsApp failed.", "important", placeholders=("name",)),
    NotifyKind("whatsapp_visit", "A visit ended from WhatsApp.", "important",
               placeholders=("name",)),
)}

# The kinds whose level depends on the case: their notifications say it each time.
VARYING = ("internet_recap", "hazard", "hazard_unseen", "person_detected", "summary", "disarmed", "whatsapp_visit")

# The kinds by subject, in the order the panel lists them (each kind in one group).
SPOKEN_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Arming and the countdown", ("arming", "open_at_arming", "armed", "welcome", "no_door", "entry_warning", "disarmed")),
    ("Night and home", ("night_armed", "night_door", "home_door", "night_intrusion")),
    ("The alarm going off", ("intrusion", "person_seen", "lights_off", "tamper")),
    ("Visits", ("visit_start", "visit_ending", "visit_over")),
    ("Garden", ("garden_warning", "garden_night")),
    ("Fire and leaks", ("fire", "leak", "hazard")),
    ("Tests", ("test",)),
)
NOTIFY_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("The alarm itself", ("countdown", "triggered", "home_during_alarm", "resume", "person_detected", "person_seen", "no_image",
                          "llm_unavailable")),
    ("Tampering", ("camera_lost", "siren_lost", "internet_lost", "internet_recap", "camera_back", "siren_back", "cameras_down",
                   "sirens_down", "contacts_lost", "contacts_back", "contact_tampered", "sensors_weak", "camera_blind", "camera_sees", "frigate_down", "frigate_back")),
    ("The alarm going off", ("changes_seen", "summary", "sirens_stopped", "sirens_restarted", "incident_over")),
    ("Arming and disarming", ("armed", "bypassed", "leaving", "disarmed", "code_refused", "muted")),
    ("Visits", ("visit_started", "visit_person", "visit_ending", "visit_over")),
    ("Garden", ("garden", "garden_still", "garden_clear")),
    ("Fire and leaks", ("hazard", "hazard_unseen", "hazard_over", "shut_off_failed", "detector_lost")),
    ("Services", ("drive_failed", "drive_back", "whatsapp_down", "whatsapp_up", "whatsapp_keepalive", "whatsapp_disarm_failed",
                  "whatsapp_visit")),
)

# A value for each placeholder, to check a text when parsing and for the samples (Config.sample_messages): numbers where
# Vigie gives numbers.
SAMPLE: dict[str, Any] = {
    "label": "Door", "labels": "Door, Window", "zone": "Living room", "zones": "Living room", "who": "Alex",
    "how": "code", "name": "Camera", "seconds": 60, "detections": 3, "seconds_left": 30, "minutes_left": 2, "minutes": 5,
    "reason": "Door opened", "description": "a person", "state": "armed_away",
    "sirens": "Siren", "changes": "a drawer is open", "likelihood": 0.5, "text": "Summary",
    "what": "Door", "persons": 1, "folder": "https://drive.google.com", "mode": "away", "end": "18:30",
    "source": "keypad", "duration": "2 h", "error": "timeout", "until": "18:30", "hazard": "Smoke",
}


@dataclass(frozen=True)
class Timing:
    """One `before` entry: said or sent `before` seconds before the end; `text` its own text ("": the kind's)."""
    before: int
    text: str = ""


@dataclass(frozen=True)
class Spoken:
    """A spoken kind's settings."""
    key: str
    enabled: bool
    text: str
    speakers: Optional[tuple] = None  # zone keys (or SPEAKER_GARDEN); None: the default ones
    volume: Optional[float] = None  # None: each speaker's
    before: tuple = ()  # Timing, latest first (timed kinds)


@dataclass(frozen=True)
class NotifySetting:
    """A notification kind's settings ("" / None: Vigie's own)."""
    key: str
    enabled: bool = True
    title: str = ""
    message: str = ""
    targets: Optional[tuple] = None
    level: Optional[str] = None
    before: tuple = ()  # Timing (timed kinds), latest first


@dataclass(frozen=True)
class NotifyOut:
    """A notification as it is sent, after its kind's settings."""
    title: str
    message: str
    data: dict = field(default_factory=dict)
    targets: tuple = ()


def _placeholders(text: str, where: str, formats: bool) -> set[str]:
    out = set()
    try:
        for _, name, spec, conversion in string.Formatter().parse(text):
            if name and ("." in name or "[" in name or (not formats and (spec or conversion))):
                name = re.split(r"[.[]", name)[0]
                stricter(MessageError(f"{where}: a placeholder is its name alone, like {{{name}}}"),
                         f"{where}: a placeholder is its name alone, like {{{name}}}: with more, Vigie's own text is used if it fails")
            if name:
                out.add(name)
    except MessageError:
        raise
    except ValueError as err:
        raise MessageError(f"{where}: bad braces ({err}; a literal brace is doubled)") from None
    return out


def _check_text(text: str, allowed: tuple, where: str, formats: bool = False) -> str:
    """The text, its placeholders among `allowed` (a literal brace is doubled). `formats`: a notification's title
    or message may have one ({likelihood:.0%}): one that fails when it is sent leaves Vigie's own text (render); a
    spoken message, or a `before` text, has nothing to fall back on."""
    unknown = sorted(_placeholders(text, where, formats) - set(allowed))
    if unknown == ["label"] and not formats:  # 1.0.0 took {label} in every message, then failed to say it
        stricter(MessageError(f"{where}: {{label}} isn't available here"),
                 f"{where}: {{label}} isn't available here, so Vigie says its own text: write it without {{label}}")
        allowed = (*allowed, "label")
    elif unknown:
        avail = ", ".join("{" + p + "}" for p in allowed) or "none"
        raise MessageError(f"{where}: unknown placeholder(s) {', '.join('{' + p + '}' for p in unknown)} "
                           f"(available: {avail})")
    try:
        text.format(**{p: SAMPLE.get(p, "x") for p in allowed})
    except (KeyError, IndexError, ValueError) as err:
        raise MessageError(f"{where}: bad placeholder ({err!r})") from None
    return text


def _flag(v: Any, where: str) -> bool:
    if not isinstance(v, bool):
        raise MessageError(f"{where}: true or false")
    return v


def _mapping(v: Any, where: str, keys: tuple) -> dict:
    if not isinstance(v, dict):
        raise MessageError(f"{where}: a mapping of {', '.join(keys)}")
    unknown = sorted(set(map(str, v)) - set(keys))
    if unknown:
        raise MessageError(f"{where}: unknown key(s) {', '.join(unknown)} (known: {', '.join(keys)})")
    return v


def _timings(v: Any, where: str, allowed: tuple) -> tuple:
    """`before`: [seconds, or {before, text}], each once, latest first."""
    if v is None:
        return ()
    if not isinstance(v, list):
        raise MessageError(f"{where}: a list of seconds, or of {{before: seconds, text: …}} ([] for none)")
    out = []
    for i, x in enumerate(v):
        w = f"{where}[{i}]"
        text = ""
        if isinstance(x, dict):
            x = dict(_mapping(x, w, ("before", "text")))
            text = str(x.get("text") or "").strip()
            if text:
                _check_text(text, allowed, f"{w}.text")
            x = x.get("before")
            w += ".before"
        if isinstance(x, bool) or not isinstance(x, (int, float)) or int(x) != x or not 1 <= x <= 86400:
            raise MessageError(f"{w}: a whole number of seconds, 1 to 86400")
        out.append(Timing(int(x), text))
    if len({t.before for t in out}) != len(out):
        raise MessageError(f"{where}: the same time twice")
    return tuple(sorted(out, key=lambda t: -t.before))


def timings_due(timings: tuple, left: float, done: Any = ()) -> list[tuple[int, Timing, float]]:
    """(index from 1, timing, seconds from now) of the `before` entries still ahead when the end is `left` s away,
    except those whose `before` is in `done` (already said: a visit extended doesn't repeat its end)."""
    return [(i, t, left - t.before) for i, t in enumerate(timings, 1) if left - t.before > 1 and t.before not in done]


def timing_text(lang: str, key: str, timing: Timing, kind_text: str) -> str:
    """The text of a `before` entry: its own, else the language's default for that time (entry_warning.60), else
    the kind's (formatted with seconds_left / minutes_left by the caller)."""
    return timing.text or DEFAULT_MESSAGES[lang].get(f"{key}.{timing.before}") or kind_text


def parse_messages(raw: Any, lang: str, speakers: set[str]) -> dict[str, Spoken]:
    """`messages:` -> every spoken kind's settings. `speakers`: the keys a `speakers` entry may name."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise MessageError("messages: a mapping of a message kind to its text or settings")
    unknown = sorted(set(map(str, raw)) - set(SPOKEN))
    if unknown:
        raise MessageError(f"messages: unknown kind(s) {', '.join(unknown)} (known: {', '.join(SPOKEN)})")
    defaults = DEFAULT_MESSAGES[lang]
    out: dict[str, Spoken] = {}
    for key, kind in SPOKEN.items():
        where = f"messages.{key}"
        v = raw.get(key)
        if v is not None and not isinstance(v, (str, dict)):  # 1.0.0 took a number
            stricter(MessageError(f"{where}: a text, or a mapping of its settings"),
                     f"{where}: not a text, said as it is written: put it in quotes")
            v = str(v)
        if isinstance(v, str):
            v = {"text": v}
        v = dict(_mapping(v, where, ("enabled", "text", "speakers", "volume", "before") if kind.timed
                          else ("enabled", "text", "speakers", "volume"))) if v is not None else {}
        enabled = _flag(v["enabled"], f"{where}.enabled") if v.get("enabled") is not None else kind.enabled
        text = str(v.get("text") or "").strip() or defaults[key]
        _check_text(text, kind.placeholders, f"{where}.text")
        spk = v.get("speakers")
        if spk is not None:
            if not isinstance(spk, list) or not spk:
                raise MessageError(f"{where}.speakers: a list of zone keys whose speakers say it")
            bad = [str(s) for s in spk if str(s) not in speakers]
            if bad:
                raise MessageError(f"{where}.speakers: {', '.join(bad)} is not a zone with speakers "
                                   f"(known: {', '.join(sorted(speakers))})")
            if len(set(map(str, spk))) != len(spk):
                raise MessageError(f"{where}.speakers: listed twice")
            spk = tuple(map(str, spk))
        vol = v.get("volume")
        if vol is not None:
            if isinstance(vol, bool) or not isinstance(vol, (int, float)) or not 0 <= vol <= 1:
                raise MessageError(f"{where}.volume: a number from 0 to 1")
            vol = float(vol)
        before = (_timings(v["before"], f"{where}.before", kind.placeholders) if v.get("before") is not None
                  else tuple(Timing(b) for b in kind.before))
        for t in before:  # the language's default texts too (entry_warning.60); the others are checked above
            if (said := timing_text(lang, key, t, text)) not in (t.text, text):
                _check_text(said, kind.placeholders, f"{where}.before")
        out[key] = Spoken(key, enabled, text, spk, vol, before)
    return out


def parse_notifications(raw: Any, check_targets: Any) -> dict[str, NotifySetting]:
    """`notifications:` -> every notification kind's settings. `check_targets(value, where)`: the targets reader."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise MessageError("notifications: a mapping of a notification kind to its settings")
    unknown = sorted(set(map(str, raw)) - set(NOTIFY))
    if unknown:
        raise MessageError(f"notifications: unknown kind(s) {', '.join(unknown)} (known: {', '.join(NOTIFY)})")
    out: dict[str, NotifySetting] = {}
    for key, kind in NOTIFY.items():
        where = f"notifications.{key}"
        keys = ("enabled", "title", "message", "targets", "level") + (("before",) if kind.timed else ())
        v = dict(_mapping(raw[key], where, keys)) if raw.get(key) is not None else {}
        enabled = _flag(v["enabled"], f"{where}.enabled") if v.get("enabled") is not None else kind.enabled
        title = str(v.get("title") or "").strip()
        message = str(v.get("message") or "").strip()
        for name, text in (("title", title), ("message", message)):
            if text:
                _check_text(text, kind.placeholders, f"{where}.{name}", formats=True)
        targets = check_targets(v["targets"], f"{where}.targets") if v.get("targets") is not None else None
        if targets is not None and not targets:
            raise MessageError(f"{where}.targets: at least one (remove the key for notify.targets)")
        level = v.get("level")
        if kind.routed and (targets is not None or level is not None):
            raise MessageError(f"{where}: who gets it and its level are set in hazards.<key>.notify")
        if level is not None and level not in LEVELS:
            raise MessageError(f"{where}.level: one of {', '.join(LEVELS)}")
        before = (_timings(v["before"], f"{where}.before", kind.placeholders) if v.get("before") is not None
                  else tuple(Timing(b) for b in kind.before))
        out[key] = NotifySetting(key, enabled, title, message, targets, level, before)
    return out


class _Fields(dict):
    """Formatting values: a placeholder Vigie didn't give is left as written (never a crash at runtime)."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def render(template: str, fields: dict, fallback: str) -> str:
    """A text with its values, `fallback` when that fails."""
    try:
        return string.Formatter().vformat(template, (), _Fields(fields))
    except (IndexError, ValueError, TypeError, AttributeError):
        return fallback


def apply_notify(settings: dict[str, NotifySetting], default_targets: tuple, kind: str, title: str,
                 message: str, data: dict, fields: dict) -> Optional[NotifyOut]:
    """A notification after its kind's settings; None: turned off. A kind Vigie doesn't list ("": a test, a
    test alarm's own) is sent as it is."""
    s = settings.get(kind)
    if s is None:
        return NotifyOut(title, message, dict(data), default_targets)
    if not s.enabled:
        return None
    out_data = {"level": NOTIFY[kind].level, **data}
    if s.level:
        out_data["level"] = s.level
    return NotifyOut(render(s.title, fields, title) if s.title else title,
                     render(s.message, fields, message) if s.message else message,
                     out_data, s.targets or default_targets)


def all_targets(settings: dict[str, NotifySetting], default_targets: tuple) -> tuple:
    """Every target any kind may reach (clearing a notification by its tag)."""
    out = list(default_targets)
    for s in settings.values():
        out += [t for t in (s.targets or ()) if t not in out]
    return tuple(out)


# --------------------------------------------------------------------------- migration

_OLD_ENTRY_WARNING = {"last60": 60, "last30": 30}


def migrate(raw: Any) -> tuple[Any, bool]:
    """An older document in the current shape, its `!secret` references kept: (document, changed). Its keys' meaning is
    kept (what changed in the defaults is not: a camera without `privacy` is now private while disarmed, and a camera
    in a `night: off` zone at night). An old key beside the new one only fills in what the new one doesn't say:
    - entry.warnings [{before, message}] -> messages.entry_warning.before [{before, text}] ([] stays none);
    - messages.last60 / last30 (the default warnings' texts) -> messages.entry_warning.before;
      with a text of its own there, they give their times only;
    - sounds.alarm.speaker's files at the address of the first releases -> the current one (_migrate_sounds);
    - a camera's privacy: `drive: false` -> `auto: false`; `normal_when: away` -> `watch_during` without night;
      `normal_when` otherwise dropped (in a `night: off` zone, night written in, as it watched then); `privacy:
      null` (never private) -> `watch_during` with every situation (_migrate_privacy);
    - person_check.stuck_reset_after and the zone sensors' stuck_reload: dropped (_drop_stuck);
    - alarm.codes, arming.residents, visitors.devices and google_assistant -> access, one entry per person: those
      with exactly the same name are one; a resident is named after their entity (_migrate_access);
    - visitors' other settings -> visits;
    - entrance_light: dropped (Vigie turns no light on for people coming in);
    - notifications.armed_quiet and silent_started: dropped (no such notifications any more)."""
    if not isinstance(raw, dict):
        return raw, False
    out = copy.deepcopy(raw)
    changed = False
    msgs = out.get("messages")
    entry = out.get("entry")
    old_texts = {b: text for k, b in _OLD_ENTRY_WARNING.items()
                 if isinstance(msgs, dict) and msgs.get(k)
                 and (text := _old_text(msgs[k].get("text") if isinstance(msgs[k], dict) and "!secret" not in msgs[k]
                                        else msgs[k]))}
    if isinstance(msgs, dict) and any(k in msgs for k in _OLD_ENTRY_WARNING):
        for k in _OLD_ENTRY_WARNING:
            msgs.pop(k, None)
        changed = True
    if isinstance(entry, dict) and "warnings" in entry:
        warnings = entry.pop("warnings")
        changed = True
        if warnings is not None:
            if not isinstance(warnings, list):
                raise MessageError("entry.warnings: a list of {before: seconds, message: text} ([] for none)")
            before = []
            for i, w in enumerate(warnings):
                text = _old_text(w.get("message")) if isinstance(w, dict) else ""
                if not text:
                    raise MessageError(f"entry.warnings[{i}].message: the text to say")
                at = w.get("before")
                before.append({"before": int(at) if isinstance(at, str) and at.strip().isdecimal() else at, "text": text})
            _fill_entry_warning(out, before)
    elif old_texts:
        _fill_entry_warning(out, [{"before": b, "text": old_texts[b]} if b in old_texts else b for b in (60, 30)])
        changed = True
    if out.get("messages") == {}:
        out.pop("messages")
    changed = _migrate_sounds(out) or changed
    changed = _migrate_privacy(out) or changed
    changed = _drop_stuck(out) or changed
    changed = _migrate_access(out) or changed
    changed = out.pop("entrance_light", _ABSENT) is not _ABSENT or changed
    if isinstance(out.get("notifications"), dict):
        for kind in _OLD_NOTIFICATIONS:
            changed = out["notifications"].pop(kind, _ABSENT) is not _ABSENT or changed
    return out, changed


_ABSENT = object()
_OLD_NOTIFICATIONS = {"armed_quiet": "the panel's top bar says that test mode is on", "silent_started": "there is no silent alarm"}
_OLD_SOUNDS, _SOUNDS = "/vigie_static/sounds/", "/vigie_alarm_static/sounds/"  # config.py's SOUNDS_URL


def _migrate_sounds(raw: dict) -> bool:
    """The alarm sound files named at their address under the first domain, `vigie`: nothing is served there. In place."""
    files = _sub(_sub(_sub(raw, "sounds"), "alarm"), "speaker")
    old = [k for k in ("loud", "quiet") if str(_sub(files, k)).startswith(_OLD_SOUNDS)]
    for k in old:
        files[k] = _SOUNDS + files[k].removeprefix(_OLD_SOUNDS)
    return bool(old)


def _migrate_access(raw: dict) -> bool:
    """Who can come in, from the four places that said it, into `access` (left as it is when it is there already), and
    `visitors`' rules into `visits`. What is wrong in an entry is kept, for parse_config to name it. In place."""
    alarm, arming, visitors = (_sub(raw, k) for k in ("alarm", "arming", "visitors"))
    had = [k for k, there in (("codes", "codes" in (alarm if isinstance(alarm, dict) else {})),
                              ("residents", "residents" in (arming if isinstance(arming, dict) else {})),
                              ("visitors", "visitors" in raw), ("google", "google_assistant" in raw)) if there]
    if not had:
        return False
    codes = alarm.pop("codes") if "codes" in had else None
    residents = arming.pop("residents") if "residents" in had else None
    visitors, google = raw.pop("visitors", None) or {}, raw.pop("google_assistant", None) or {}
    for section, value in (("alarm", alarm), ("arming", arming)):
        if value == {}:
            raw.pop(section)
    for where, value in (("alarm.codes", codes), ("arming.residents", residents)):
        if value is not None and not isinstance(value, list):
            raise MessageError(f"{where}: expected a list")
    if not isinstance(visitors, dict):
        raise MessageError("visitors: expected a mapping")
    if not isinstance(google, dict) or set(google) - {"pin_secret"}:
        raise MessageError("google_assistant: expected {pin_secret}")
    pin = str(google.get("pin_secret") or "google_alarm_pin")
    if not re.fullmatch(r"[A-Za-z0-9_]+", pin):
        raise MessageError("google_assistant.pin_secret: a secrets.yaml key (letters, digits, _)")
    devices = visitors.pop("devices", None) or {}
    if not isinstance(devices, dict):
        raise MessageError("visitors.devices: expected a mapping entity: label")
    if visitors:
        new = raw.get("visits")
        raw["visits"] = {**visitors, **new} if isinstance(new, dict) else visitors if new is None else new
    if raw.get("access") is not None:
        return True

    out: list[Any] = []

    def add(name: str, kind: str, entity: str) -> None:
        """This presence, on the entry of that name and type; else on one of its own, under a name nobody has."""
        same = next((a for a in out if isinstance(a, dict) and a.get("name") == name and a.get("type") == kind), None)
        if same is not None and (kind == "visitor" or "presence" not in same):
            same.setdefault("presence", []).append(entity)
            return
        out.append({"name": entity if any(_sub(a, "name") == name for a in out) else name, "type": kind, "presence": [entity]})

    for c in codes or ():
        if not isinstance(c, dict):
            out.append(c)
            continue
        rest = {k: v for k, v in c.items() if k not in ("name", "google", "visitor")}
        stay = c.get("visitor")
        kind = "google" if c.get("google") else "resident" if stay is None or stay is False else "visitor"
        entry = {"name": c.get("name"), "type": kind, **rest}
        if kind == "google" and "google" in had:
            entry["code"] = {"!secret": pin}
        if kind == "visitor" and stay is not True:
            entry["stay"] = stay
        out.append(entry)
    for e in dict.fromkeys(str(x) for x in residents or ()):
        add(e.split(".", 1)[-1].replace("_", " ").strip().title() or e, "resident", e)
    for e, label in devices.items():
        add(str(label or e), "visitor", str(e))
    if "google" in had and not any(_sub(a, "type") == "google" for a in out):
        name = "Google" if not any(_sub(a, "name") == "Google" for a in out) else "Google Assistant"
        out.append({"name": name, "type": "google", "code": {"!secret": pin}})
    if out:
        raw["access"] = out
    return True


def _sub(d: Any, key: str) -> Any:
    return d.get(key) if isinstance(d, dict) else None


def deprecated(raw: Any) -> list[str]:
    """A warning for each old key or form of a document that migrate converts: its path, what replaces it, never a value.
    docs/upgrading.md says how long each is accepted."""
    out: list[str] = []
    unused = superseded(raw)

    def old(path: str, new: str) -> None:
        if path in unused:
            out.append(f"{path}: an old setting, not used, as {new} beside it says otherwise. The next save in Settings removes it")
        else:
            out.append(f"{path}: an old form, replaced by {new}. The next save in Settings writes the new one; a later major "
                       "version of Vigie will refuse the old one")

    if "warnings" in (_sub(raw, "entry") or {}):
        old("entry.warnings", "messages.entry_warning")
    for k in _OLD_ENTRY_WARNING:
        if k in (_sub(raw, "messages") or {}):
            old(f"messages.{k}", "messages.entry_warning")
    for path in _old_access(raw):
        old(path, "access")
    if set(_sub(raw, "visitors") or {}) - {"devices"}:
        old("visitors", "visits")
    files = _sub(_sub(_sub(raw, "sounds"), "alarm"), "speaker")
    for k in ("loud", "quiet"):
        if str(_sub(files, k)).startswith(_OLD_SOUNDS):
            old(f"sounds.alarm.speaker.{k}", f"{_SOUNDS}…")
    if isinstance(raw, dict) and "entrance_light" in raw:
        out.append("entrance_light: does nothing any more, an automation does it (docs/automations.md, Recipes). The next save in Settings removes it")
    for kind, why in _OLD_NOTIFICATIONS.items():
        if kind in (_sub(raw, "notifications") or {}):
            out.append(f"notifications.{kind}: does nothing any more, {why}. The next save in Settings removes it")
    if "stuck_reset_after" in (_sub(raw, "person_check") or {}):
        out.append("person_check.stuck_reset_after: does nothing any more. The next save in Settings removes it")
    zones = _sub(raw, "zones")
    for key, z in (zones.items() if isinstance(zones, dict) else ()):
        sensors = _sub(z, "sensors")
        for i, s in enumerate(sensors if isinstance(sensors, list) else ()):
            if isinstance(s, dict) and "stuck_reload" in s:
                out.append(f"zones.{key}.sensors[{i}].stuck_reload: does nothing any more. The next save in Settings removes it")
        cam, where = _sub(z, "camera"), f"zones.{key}.camera.privacy"
        if not isinstance(cam, dict) or "privacy" not in cam:
            continue
        if cam["privacy"] is None:
            old(where, f"{where}.watch_during with every situation (the camera is never private)")
        elif isinstance(cam["privacy"], dict):
            for k, new in (("drive", "auto"), ("normal_when", "watch_during")):
                if k in cam["privacy"]:
                    old(f"{where}.{k}", f"{where}.{new}")
    return out


def _old_access(raw: Any) -> list[str]:
    """The old settings `access` replaces that are there."""
    out = [f"{s}.{k}" for s, k in (("alarm", "codes"), ("arming", "residents"), ("visitors", "devices")) if k in (_sub(raw, s) or {})]
    return out + (["google_assistant"] if isinstance(raw, dict) and "google_assistant" in raw else [])


def superseded(raw: Any) -> list[str]:
    """The paths of the old keys whose value migrate leaves out, all or part of it, as the new key says otherwise."""
    out = []
    msgs = _sub(raw, "messages")
    new = _sub(msgs, "entry_warning")
    if new and (not isinstance(new, dict) or any(new.get(k) is not None for k in ("text", "before", "!secret"))):
        out += ["entry.warnings"] if _sub(_sub(raw, "entry"), "warnings") is not None else []
        out += [f"messages.{k}" for k in _OLD_ENTRY_WARNING if _sub(msgs, k)]
    if _sub(raw, "access") is not None:
        out += _old_access(raw)
    zones = _sub(raw, "zones")
    for key, z in (zones.items() if isinstance(zones, dict) else ()):
        priv = _sub(_sub(z, "camera"), "privacy")
        out += [f"zones.{key}.camera.privacy.{old}" for old, k in (("drive", "auto"), ("normal_when", "watch_during"))
                if _sub(priv, old) is not None and _sub(priv, k) is not None]
    return out


def _old_text(v: Any) -> Any:
    """A text as it was read ("": none), a `!secret` reference as it is: its value is only known at parsing."""
    return v if isinstance(v, dict) else str(v or "").strip()


def _fill_entry_warning(raw: dict, before: list) -> None:
    """messages.entry_warning, given the old warnings where it says nothing itself, in place."""
    msgs = raw.get("messages")
    if not isinstance(msgs, dict):
        msgs = raw["messages"] = {}
    new: Any = msgs.get("entry_warning") or {}
    if isinstance(new, str) or (isinstance(new, dict) and "!secret" in new):
        new = dict[str, Any](text=new)
    if not isinstance(new, dict):
        raise MessageError("messages.entry_warning: a text, or a mapping of its settings")
    if new.get("before") is None:
        if not before:  # none at all: turned off (the settings editor reads an empty list back as unset)
            if new.get("enabled") is None:
                new["enabled"] = False
        else:  # a text of its own is said at every time: the old ones would be said instead
            new["before"] = [b["before"] if isinstance(b, dict) else b for b in before] if new.get("text") else before
    msgs["entry_warning"] = new


def _drop_stuck(raw: dict) -> bool:
    """The settings of a reset of stuck detections Vigie doesn't do, removed in place; True when there were some."""
    changed = False
    check = raw.get("person_check")
    if isinstance(check, dict) and "stuck_reset_after" in check:
        del check["stuck_reset_after"]
        if not check:
            del raw["person_check"]
        changed = True
    zones = raw.get("zones")
    for z in (zones.values() if isinstance(zones, dict) else ()):
        sensors = z.get("sensors") if isinstance(z, dict) else None
        for s in (sensors if isinstance(sensors, list) else ()):
            if isinstance(s, dict) and "stuck_reload" in s:
                del s["stuck_reload"]
                changed = True
    return changed


_WATCH_ALL = ["disarmed", "night", "away", "vacation", "visit", "triggered"]
_WATCH_ARMED = ["night", "away", "vacation", "visit", "triggered"]


def _migrate_privacy(raw: dict) -> bool:
    """The zones' camera privacy in the current shape (migrate), in place; True when something changed."""
    changed = False
    zones = raw.get("zones")
    for z in (zones.values() if isinstance(zones, dict) else ()):
        cam = z.get("camera") if isinstance(z, dict) else None
        if not isinstance(cam, dict) or "privacy" not in cam:
            continue
        priv = cam["privacy"]
        if priv is None:
            cam["privacy"] = {"watch_during": list(_WATCH_ALL)}
            changed = True
            continue
        if not isinstance(priv, dict) or not ({"drive", "normal_when"} & set(priv)):
            continue
        changed = True
        if not priv.pop("drive", True) and priv.get("auto") is None:  # empty too: it meant false
            priv["auto"] = False
        when = priv.pop("normal_when", "armed")
        if priv.get("watch_during") is None:
            if when == "away":
                priv["watch_during"] = [s for s in _WATCH_ARMED if s != "night"]
            elif z.get("night") in ("off", False):  # it watched at night: kept so (the default leaves night out there)
                priv["watch_during"] = list(_WATCH_ARMED)
    return changed

