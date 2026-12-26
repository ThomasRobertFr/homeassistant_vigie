"""What happened while the internet was down, told once it is back (docs/how-it-works.md, "Without internet"). Pure: which
of the journal's detections are still to be checked by the vision model (`unchecked`), the alarm's own events of the
outage (`alarm_events`), and the notification that sums them up (`recap`). outage.py asks the model and sends it."""

from __future__ import annotations

import time as _time
from typing import Any, Callable, Iterable, Mapping, Optional

from .commands import Notify
from .const import PENDING, TRIGGERED

__all__ = ["unchecked", "alarm_events", "recap", "LATE_CHECKS", "RECENT"]

LATE_CHECKS = 20  # detections checked after an outage, the latest first
BEFORE = 90  # s before the loss: a check asked then may never have got its answer (a chain of models takes up to that)
APART = 10  # s: two detections of a zone this close show the same thing: one is checked
RECENT = 300  # s: a person seen on a detection this recent may still be there: the countdown starts
SEEN_SAID = 3  # sightings told, one per zone


def _t(e: Mapping[str, Any]) -> float:
    return float(e.get("t") or 0)


def unchecked(history: Mapping[str, Iterable[dict]], since: float, until: float, skip: Iterable[str] = ()) -> list[dict]:
    """The outage's detections with pictures and no verdict, the latest first. `skip`: sensors left out."""
    skip = set(skip)
    return sorted((e for events in history.values() for e in events
                   if e.get("mode") in ("evidence", "llm", "trusted") and e.get("sensor") and e["sensor"] not in skip
                   and not e.get("verdict") and not e.get("pending") and (e.get("frames") or e.get("hd"))
                   and since - BEFORE <= _t(e) <= until), key=_t, reverse=True)


def to_check(entries: list[dict]) -> list[dict]:
    """Those worth asking the model about: not two of the same moment, LATE_CHECKS at most."""
    out: list[dict] = []
    for e in entries:
        if not any(x.get("room") == e.get("room") and abs(_t(x) - _t(e)) < APART for x in out):
            out.append(e)
    return out[:LATE_CHECKS]


def alarm_events(sessions: Iterable[Mapping[str, Any]], since: float, until: float) -> list[dict]:
    """The countdowns, the alarms and the disarms of that time, in order."""
    return sorted((e for s in sessions for e in s.get("events") or () if e.get("kind") == "alarm"
                   and e.get("milestone") in ("pending", "triggered", "disarmed") and since <= _t(e) <= until), key=_t)


def _clock(t: float, day_of: float) -> str:
    then, ref = _time.localtime(t), _time.localtime(day_of)
    return _time.strftime("%H:%M" if then[:3] == ref[:3] else "%d/%m %H:%M", then)


def recap(t: Callable[..., str], names: Mapping[str, str], since: float, until: float, entries: list[dict], alarms: list[dict],
          state: Optional[str], armed: bool, checked: bool = True, image_url: Callable[[str], str] = str) -> Optional[Notify]:
    """The notification; None: nothing happened. `entries`: the outage's detections (`unchecked`, some with their verdict
    since). `state`, `armed`: the alarm now. `checked`: the model was asked (False: it is about to be)."""
    if not entries and not alarms:
        return None

    def zone(e: Mapping[str, Any]) -> str:
        return names.get(str(e.get("room")), str(e.get("room")))

    seen = [e for e in entries if e.get("status") == "human" and e.get("verdict")]
    unsure = [e for e in entries if not e.get("verdict")]
    went_off = [e for e in alarms if e["milestone"] == "triggered"]
    counted = [e for e in alarms if e["milestone"] == "pending"]
    title = ("going_off" if state == TRIGGERED else "countdown" if state == PENDING else "went_off" if went_off else
             "seen" if seen else "nobody" if entries and checked and not any(_left(e, entries) for e in unsure) else "detections")
    said = [t("outage.span", start=_clock(since, until), end=_clock(until, until))]
    if went_off:
        said.append(t("outage.went_off", time=_clock(_t(went_off[0]), until), reason=went_off[0].get("reason") or "?"))
    elif counted:
        said.append(t("outage.countdown", time=_clock(_t(counted[0]), until)))
    off = next((e for e in reversed(alarms) if e["milestone"] == "disarmed"), None)
    if off is not None and (went_off or counted):
        said.append(t("outage.disarmed", time=_clock(_t(off), until), who=off.get("by") or "?"))
    if entries:
        said.append(t("outage.detections", count=len(entries), zones=", ".join(dict.fromkeys(zone(e) for e in reversed(entries)))))
    best = sorted(seen, key=lambda e: -float((e.get("verdict") or {}).get("confidence") or 0))
    first: dict[str, dict] = {}
    for e in best:
        first.setdefault(str(e.get("room")), e)
    for e in list(first.values())[:SEEN_SAID]:
        said.append(t("outage.seen", zone=zone(e), time=_clock(_t(e), until),
                      description=str((e.get("verdict") or {}).get("description") or "").strip()))
    left = [e for e in unsure if _left(e, entries)]
    if entries and not checked:
        said.append(t("outage.checking"))
    elif left:
        said.append(t("outage.unchecked", count=len(left)))
    elif entries and not seen:
        said.append(t("outage.nobody"))
    now = state in (PENDING, TRIGGERED)
    data: dict[str, Any] = {"tag": "vigie_internet_recap",
                            "level": "alarm" if now or ((seen or went_off) and armed) else "important" if seen or went_off or counted else "info"}
    if best and (picture := best[0].get("hd") or next(iter(best[0].get("frames") or ()), "")):
        data["image"] = image_url(str(picture))
    return Notify(t(f"outage.title_{title}"), " ".join(said), data, "internet_recap",
                  {"minutes": max(1, round((until - since) / 60)), "detections": len(entries),
                   "zones": ", ".join(zone(e) for e in first.values()), "reason": (went_off[0].get("reason") or "") if went_off else ""})


def _left(e: Mapping[str, Any], entries: list[dict]) -> bool:
    """No verdict, nor one of the same zone at the same moment (`to_check` asks about one of them)."""
    return not e.get("verdict") and not any(x.get("verdict") and x.get("room") == e.get("room") and abs(_t(x) - _t(e)) < APART
                                            for x in entries)
