"""Phone notifications: Vigie marks each one with a level; this turns it into the Companion app's data for
both Android and iOS (each app ignores the other's fields), so a target needs no per-platform setup.

Levels (`data["level"]`, default "info"):
- "alarm": the alarm itself (countdown, person seen, a likely burglary). Android: the alarm stream channel
  (`alarm_stream`: loud, through Do Not Disturb), high priority, delivered at once. iOS: a critical alert
  (rings through silent mode and Focus; the app must be allowed critical alerts) with `notify.critical`,
  else time-sensitive.
- "important": something to look at now (a camera unreachable, the garden watch). High priority / time-sensitive.
- "info": the default. Nothing added.
- "low": a quiet log (the sirens muted). Low priority / passive.

Other fields pass as they are: `tag` (a later one replaces it), `image`, `actions`, `timeout` (Android) and
`url` (where a tap opens; Android's `clickAction` is set from it).

A tap opens the panel on what the notification is about (`panel_link`, read by www/js/link.js): the session of the journal
and the moment, a camera, or a tab of Vigie tools. The panel is for admins: the targets of `notify.without_panel` keep the
notification's own `url` (a Drive folder), else the app opens (`open_panel`)."""

from __future__ import annotations

from typing import Any, Callable, Optional
from urllib.parse import urlencode

from .commands import Notify

__all__ = ["NOTIFY_LEVELS", "platform_data", "armed_quiet", "incident_over", "panel_link", "open_panel"]

NOTIFY_LEVELS = ("alarm", "important", "info", "low")


def platform_data(data: dict[str, Any], critical: bool = False) -> dict[str, Any]:
    """The Companion app's `data` for a notification marked with `level`. `critical`: iOS alarm-level
    notifications are critical alerts (notify.critical)."""
    out = {k: v for k, v in data.items() if k != "level"}
    level = data.get("level", "info")
    if level not in NOTIFY_LEVELS:
        raise ValueError(f"notification level {level!r}")
    if "url" in out:
        out.setdefault("clickAction", out["url"])
    push: dict[str, Any] = {}
    if level == "alarm":
        out.update(priority="high", ttl=0, channel="alarm_stream")
        push = ({"interruption-level": "critical", "sound": {"name": "default", "critical": 1, "volume": 1.0}}
                if critical else {"interruption-level": "time-sensitive"})
    elif level == "important":
        out.update(priority="high", ttl=0)
        push = {"interruption-level": "time-sensitive"}
    elif level == "low":
        out["priority"] = "low"
        push = {"interruption-level": "passive"}
    if push:
        out["push"] = {**(out.get("push") or {}), **push}
    return out


PANEL, TOOLS = "/vigie_alarm", "/vigie-tools"  # const.py's PANEL_URL, TOOLS_PANEL_URL
_SESSION_KINDS = frozenset((  # what happens in an arm session: the panel shows the part of it going on at that moment
    "countdown", "triggered", "home_during_alarm", "resume", "person_detected", "person_seen", "no_image", "llm_unavailable",
    "changes_seen", "summary", "sirens_stopped", "sirens_restarted", "incident_over", "disarmed", "internet_lost", "internet_recap",
    "garden", "garden_still", "garden_clear", "visit_started", "visit_person", "visit_ending", "visit_over"))
_HAZARD_KINDS = frozenset(("hazard", "hazard_unseen", "hazard_over", "shut_off_failed"))
_CAMERA_KINDS = frozenset(("camera_lost", "camera_back"))
_TAB_KINDS = {**dict.fromkeys(("siren_lost", "siren_back", "sirens_down", "contacts_lost", "contacts_back", "contact_tampered", "sensors_weak", "detector_lost"), "overview"),
              **dict.fromkeys(("cameras_down", "camera_blind", "camera_sees", "frigate_down", "frigate_back"), "monitor")}


def panel_link(kind: str, t: float, session: str = "", hazard: str = "", name: str = "") -> str:
    """The panel's address for a notification of this kind sent at `t`; "": none (it opens what its `url` says).
    `session`: the arm session going on or just over; `hazard`: the hazard's session; `name`: the camera's zone."""
    if kind in _TAB_KINDS:
        return f"{TOOLS}?tab={_TAB_KINDS[kind]}"
    if kind in _CAMERA_KINDS and name:
        return f"{PANEL}?{urlencode({'camera': name, 't': int(t)})}"
    sid = hazard if kind in _HAZARD_KINDS else session if kind in _SESSION_KINDS else ""
    return f"{PANEL}?{urlencode({'session': sid, 't': int(t)})}" if sid else ""


def open_panel(data: dict[str, Any], link: str, admin: bool, drive: str) -> dict[str, Any]:
    """A notification's data for one target. An admin's opens the panel at `link`, the address it had (the Drive
    folder) becoming a button named `drive`; another's never opens the panel, which would refuse them."""
    out, url = dict(data), str(data.get("url") or "")
    ours = url.split("?")[0] in (PANEL, TOOLS)
    if not admin:
        if ours:
            out.pop("url")
    elif link:
        if url and not ours:
            out["actions"] = [*(out.get("actions") or ()), {"action": "URI", "title": drive, "uri": url}]
        out["url"] = link
    return out


def armed_quiet(t: Callable[..., str], sounds_on: bool, silent: bool, visit: bool) -> Optional[Notify]:
    """Arming away or vacation while the sirens won't sound (notifications.armed_quiet): sounds off, the
    silent alarm, a visit going on. `t`: Config.t. None: they will sound."""
    why = [t(k) for k, on in (("engine.quiet_sounds", not sounds_on), ("engine.quiet_visit", visit),
                              ("engine.quiet_silent", silent and not visit)) if on]
    if not why:
        return None
    text = ", ".join(why)
    return Notify(t("engine.quiet_title"), t("engine.quiet_body", why=text), {"tag": "vigie_quiet", "level": "important"},
                  "armed_quiet", {"why": text})


def incident_over(t: Callable[..., str], ended: dict, zone_names: dict, summary: Optional[dict], label: str,
                  folder_url: str, disarmed: bool = False) -> Notify:
    """The trigger time is over, back to armed, or to `disarmed` (it went off while disarmed) (notifications.incident_over): how long, the zones someone was seen
    in, the last summary's likelihood (`label`: its words), the Drive folder (`folder_url`, "" none)."""
    zones = ", ".join(zone_names.get(z, z) for z in ended.get("zones") or ())
    minutes = int(ended.get("minutes") or 0)
    likelihood = (summary or {}).get("likelihood")
    title = t("engine.over_title", label=label) if label else t("engine.over_title_plain")
    key = "engine.over_body_home" if disarmed else "engine.over_body"
    body = (t(key, minutes=minutes, zones=zones) if zones else t(f"{key}_nobody", minutes=minutes)) + (t("engine.over_link") if folder_url else "")
    data: dict[str, Any] = {"tag": "vigie_incident_over", "level": "important", "url": folder_url or "/vigie_alarm"}
    return Notify(title, body, data, "incident_over",
                  {"minutes": minutes, "zones": zones, "label": label, "likelihood": likelihood if likelihood is not None else 0.0,
                   "folder": folder_url})
