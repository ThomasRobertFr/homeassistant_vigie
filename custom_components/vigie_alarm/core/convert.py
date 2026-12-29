"""The configuration's settings that were renamed, merged or removed: one function each, which puts an older document in the
current shape and says what it converted. core/messages.py's `migrate` runs them on every document, `deprecated` on a
copy of the one saved, for its warnings (a path, what replaces it, never a value). docs/upgrading.md says how long an old
form is accepted.

An old key beside the new one is left out: the new one wins. A value of the wrong type is carried as it is, for
parse_config to name it."""

from __future__ import annotations

from typing import Any, Iterator

_ABSENT = object()
_SAVE = "The next save in Settings"

RETURNS = {  # a notification of a return -> the loss whose setting it follows
    "camera_back": "camera_lost", "camera_sees": "camera_blind", "siren_back": "siren_lost", "contacts_back": "contacts_lost",
    "frigate_back": "frigate_down", "drive_back": "drive_failed", "whatsapp_up": "whatsapp_down"}
AT_ARMING = ("bypassed", "cameras_down", "sirens_down", "sensors_weak")  # -> armed_problems

_GONE = (  # (section, key, why nothing replaces it, or what does)
    ("triggered", "siren_refresh", "Vigie works it out from the sirens' own durations"),
    ("triggered", "strong_sustain", "it is twice triggered.sustain"),
    ("garden", "siren_short", "the spoken warning comes first, then the siren after garden.level2_after"),
    ("garden", "trigger", "put that sensor in the garden's zone, with check: trust"),
    ("person_check", "trusted_notify_every", "it is always 2 min"),
    ("visits", "off_after", "a visitor's device on the Wi-Fi counts as activity: the visit ends visits.idle after it left"),
    ("visitors", "off_after", "a visitor's device on the Wi-Fi counts as activity: the visit ends visits.idle after it left"),
    ("whatsapp", "visit_minutes", "a visit asked without a duration is started for 1 h, and goes on while there is activity"),
    ("whatsapp", "visit_max_minutes", "visits.max applies to every visit"))

_RENAMED = (  # (section, key, new section, new key)
    ("night", "sirens_for", "home_and_night", "sirens_for"),
    ("alarm", "entry_night", "alarm", "entry_home_and_night"),
    ("messages", "night_intrusion", "messages", "home_and_night_intrusion"))


def convert(doc: dict) -> list[str]:
    """`doc` in the current shape, in place: a warning for each old setting found, in the order of the functions below."""
    said: list[str] = []
    for f in (_renamed, _internet, _gone, _notifications, _zones):
        f(doc, said)
    return said


OLD_ROOT = "/media/cameras"  # storage.root's default up to 2.5.0


def settle(doc: Any) -> None:
    """In place, in the current shape: the picture folder of a document saved up to 2.5.0 that left it to the default of its time,
    written out, so that Vigie goes on with it. Its Store says that it is one (config_store.py's DEFAULTS)."""
    if isinstance(doc, dict):
        storage = doc.setdefault("storage", {})
        if isinstance(storage, dict) and not storage.get("root"):
            storage["root"] = OLD_ROOT


def _old(said: list[str], path: str, new: str) -> None:
    said.append(f"{path}: an old form, replaced by {new}. {_SAVE} writes the new one; a later major version of Vigie will refuse "
                "the old one")


def _unused(said: list[str], path: str, new: str) -> None:
    said.append(f"{path}: an old setting, not used, as {new} beside it says otherwise. {_SAVE} removes it")


def _nothing(said: list[str], path: str, why: str) -> None:
    said.append(f"{path}: does nothing any more, {why}. {_SAVE} removes it")


def _take(doc: dict, section: str, key: str) -> Any:
    """The key taken out of its section, which goes too once empty; _ABSENT: not there."""
    sec = doc.get(section)
    if not isinstance(sec, dict) or key not in sec:
        return _ABSENT
    v = sec.pop(key)
    if not sec and section not in ("garden", "whatsapp"):  # there, even empty, these two turn a feature on
        del doc[section]
    return v


def _put(doc: dict, section: str, key: str, v: Any) -> bool:
    """The value put in its new place, unless there is one already: whether it is the value there now."""
    sec = doc.get(section)
    if isinstance(sec, dict) and sec.get(key) is not None:
        return bool(sec[key] == v)
    if not isinstance(sec, dict):
        sec = doc[section] = {}
    sec[key] = v
    return True


def _renamed(doc: dict, said: list[str]) -> None:
    for section, key, to, name in _RENAMED:
        if (v := _take(doc, section, key)) is _ABSENT:
            continue
        new = f"{to}.{name}"
        if v is None or _put(doc, to, name, v):
            _old(said, f"{section}.{key}", new)
        else:
            _unused(said, f"{section}.{key}", new)


def _internet(doc: dict, said: list[str]) -> None:
    """tamper.internet_ping, offline.ping and their two delays -> internet: {ping, main_link, lost_after}. With both pings
    the second is the internet by any link, the first the main link alone; with one, it is the internet."""
    main, other = _take(doc, "tamper", "internet_ping"), _take(doc, "offline", "ping")
    two = all(v not in (_ABSENT, None, "") for v in (main, other))
    for path, v, key in (("tamper.internet_ping", main, "main_link" if two else "ping"), ("offline.ping", other, "ping"),
                         ("tamper.internet_lost_after", _take(doc, "tamper", "internet_lost_after"), "lost_after"),
                         ("offline.after", _take(doc, "offline", "after"), "lost_after")):
        if v is not _ABSENT:
            (_old if v in (None, "") or _put(doc, "internet", key, v) else _unused)(said, path, f"internet.{key}")


def _gone(doc: dict, said: list[str]) -> None:
    for section, key, why in _GONE:
        if _take(doc, section, key) is not _ABSENT:
            _nothing(said, f"{section}.{key}", why)


def _notifications(doc: dict, said: list[str]) -> None:
    """The returns' settings: they follow their loss's. The four told at arming -> armed_problems: off when all four were,
    else sent to who got `bypassed`."""
    for key, loss in RETURNS.items():
        if _take(doc, "notifications", key) is not _ABSENT:
            _nothing(said, f"notifications.{key}", f"it follows notifications.{loss}")
    old = {k: v for k in AT_ARMING if (v := _take(doc, "notifications", k)) is not _ABSENT}
    if not old:
        return
    new: dict[str, Any] = {}
    if all(isinstance(old.get(k), dict) and old[k].get("enabled") is False for k in AT_ARMING):
        new["enabled"] = False
    elif isinstance(old.get("bypassed"), dict) and old["bypassed"].get("targets") is not None:
        new["targets"] = old["bypassed"]["targets"]
    kept = not new or _put(doc, "notifications", "armed_problems", new)
    for k in old:
        (_old if kept else _unused)(said, f"notifications.{k}", "notifications.armed_problems")


def _each_zone(doc: dict) -> Iterator[tuple[str, dict]]:
    zones = doc.get("zones")
    for key, z in (zones.items() if isinstance(zones, dict) else ()):
        if isinstance(z, dict):
            yield f"zones.{key}", z


def _zones(doc: dict, said: list[str]) -> None:
    for where, z in _each_zone(doc):
        if z.get("night") == "check":
            z["night"] = "silent"
            _old(said, f"{where}.night", "night: silent")
        sensors = z.get("sensors")
        for i, s in enumerate(sensors if isinstance(sensors, list) else ()):
            if isinstance(s, dict) and (s.get("check") is True or s.get("check") == "llm"):
                s["check"] = "ai"
                _old(said, f"{where}.sensors[{i}].check", "check: ai")
        _camera_alarm(z, where, said)
        _watch(z, where, said)


def _camera_alarm(z: dict, where: str, said: list[str]) -> None:
    """A zone's `check` and `summary` -> its camera's `alarm`, `check` deciding: a camera the vision model wasn't to look at
    during an alarm stays out of it, one only left out of the summaries is part of it."""
    cam, old = z.get("camera"), {k: z.pop(k) for k in ("check", "summary") if k in z}
    if not isinstance(cam, dict):
        for k in old:
            _nothing(said, f"{where}.{k}", "the zone has no camera")
        return
    check = old.get("check")
    if check not in (None, True) and cam.get("alarm") is None:
        cam["alarm"] = check
    alarm = cam.get("alarm") if cam.get("alarm") is not None else True
    for k, v in old.items():
        if v is None or v == alarm:
            _old(said, f"{where}.{k}", f"{where}.camera.alarm")
        else:
            _unused(said, f"{where}.{k}", f"{where}.camera.alarm" if "alarm" in cam else f"{where}.check")


def _watch(z: dict, where: str, said: list[str]) -> None:
    """camera.privacy.watch_during: `night` -> home_and_night; `triggered` left out, a camera always watches during an
    alarm."""
    cam = z.get("camera")
    priv = cam.get("privacy") if isinstance(cam, dict) else None
    if not isinstance(priv, dict):
        return
    watch = priv.get("watch_during")
    items = [watch] if isinstance(watch, str) else watch
    if not isinstance(items, list) or not {"night", "triggered"} & {x for x in items if isinstance(x, str)}:
        return
    path = f"{where}.camera.privacy.watch_during"
    if "night" in items:
        _old(said, path, "home_and_night instead of night in it")
    if "triggered" in items:
        said.append(f"{path}: triggered in it does nothing any more, a camera always watches during an alarm. {_SAVE} removes it")
    new = [("home_and_night" if x == "night" else x) for x in items if x != "triggered"]
    priv["watch_during"] = [x for i, x in enumerate(new) if x not in new[:i]]
