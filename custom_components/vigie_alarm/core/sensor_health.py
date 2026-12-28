"""The health of the contacts, detectors, presence sensors and sirens: battery, tamper switch, last sign of life. Pure.

A dead sensor often looks fine: a Zigbee contact with a flat battery stays "closed" for ever. What tells it is beside it,
on its device in Home Assistant (`find_companions`): its battery (a percentage, or a "low" flag), its tamper switch, its
`last_seen` (Zigbee2MQTT's, when turned on there). Without a `last_seen`, the best sign of life is a value that changes:
`SensorLife` keeps each sensor's last values and when one last differed. It is in Vigie's Store, and compares values
rather than dates: after a restart Home Assistant gets every sensor's last message again, which is no news of it.

`problems` says what is wrong (CODES), for the Overview (core/setup.py), Repairs (core/repairs.py) and the
notification at arming (`arming_note`). A camera's own sensors are left out: Vigie pings the camera."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Iterable, Mapping, Optional

from .commands import Notify

__all__ = ["CODES", "Companions", "SensorLife", "arming_note", "find_companions", "health_entities", "problems"]

# battery (its level), battery_low (its own flag), case_open, unheard (last_seen too old), still (no value changed)
CODES = ("battery", "battery_low", "case_open", "unheard", "still")
SAVE_EVERY = 3600  # s: a motion sensor changes all day long: its last change is written at most this often
TOLD_AGAIN = 7 * 86400  # s: the same problems are told again at an arming after this long
DAY = 86400
_NO_VALUE = (None, "", "unavailable", "unknown")


@dataclass(frozen=True)
class Companions:
    """The entities beside a sensor, on its device."""
    battery: Optional[str] = None  # a percentage
    battery_low: Optional[str] = None  # a binary_sensor, on: low
    tamper: Optional[str] = None  # a binary_sensor, on: open
    last_seen: Optional[str] = None  # a timestamp
    values: tuple[str, ...] = ()  # every one whose change is a sign of life

    def entities(self) -> list[str]:
        return list(dict.fromkeys(e for e in (self.battery, self.battery_low, self.tamper, self.last_seen, *self.values) if e))


def health_entities(cfg: Any) -> dict[str, str]:
    """entity -> its name in the messages ("": Home Assistant's), for everything whose health is followed."""
    out = {e: cfg.label(e) for e in [*cfg.main_doors, *cfg.other_contacts]}
    out.update({e: d.name for e, d in cfg.detectors().items()})
    out.update({s.entity: "" for z in cfg.zones.values() for s in z.sensors})
    out.update({s.entity: "" for s in cfg.sirens.values()})
    return out


def find_companions(entity: str, siblings: Iterable[Mapping[str, Any]]) -> Companions:
    """`siblings`: the enabled entities of its device, itself included: {entity, device_class}. A camera's: none."""
    sib = [s for s in siblings if s["entity"] != entity]
    if any(s["entity"].startswith("camera.") for s in sib):
        return Companions()

    def first(domain: str, device_class: str) -> Optional[str]:
        return next((s["entity"] for s in sib if s["entity"].startswith(domain + ".") and s.get("device_class") == device_class), None)

    seen = next((s["entity"] for s in sib if s["entity"].startswith("sensor.") and s["entity"].endswith("_last_seen")), None)
    return Companions(battery=first("sensor", "battery"), battery_low=first("binary_sensor", "battery"),
                      tamper=first("binary_sensor", "tamper"), last_seen=seen,
                      values=tuple(s["entity"] for s in sib if s["entity"] != seen and s["entity"].split(".")[0] in ("sensor", "binary_sensor")))


def _number(v: Any) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if 0 <= x <= 100 else None


def _time(v: Any) -> Optional[float]:
    """A last_seen: ISO 8601, or epoch milliseconds (Zigbee2MQTT's `epoch`)."""
    try:
        if isinstance(v, (int, float)) or str(v).isdigit():
            return float(v) / 1000 if float(v) > 1e11 else float(v)
        at = datetime.fromisoformat(str(v))
        return at.timestamp() if at.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


class SensorLife:
    """When a value of each sensor last changed."""

    def __init__(self) -> None:
        self._saved: dict[str, float] = {}  # sensor -> its `moved` when `note` last asked for a save
        self.seen: dict[str, dict] = {}  # sensor -> {"moved": epoch s, "values": {entity: its last value}}

    def note(self, sensor: str, values: Mapping[str, Optional[str]], now: float) -> bool:
        """Its entities' states now (some or all). True: something to save."""
        known = {e: v for e, v in values.items() if v not in _NO_VALUE}
        if not known:
            return False
        rec = self.seen.setdefault(sensor, {"moved": now, "values": {}})
        old = rec["values"]
        if any(e in old and old[e] != v for e, v in known.items()):
            rec["moved"] = now
        new = any(e not in old for e in known)
        old.update(known)
        if not new and rec["moved"] - self._saved.get(sensor, 0) < SAVE_EVERY:
            return False
        self._saved[sensor] = rec["moved"]
        return True

    def keep(self, sensors: Iterable[str]) -> None:
        """Those of the configuration only."""
        wanted = set(sensors)
        self.seen = {e: r for e, r in self.seen.items() if e in wanted}

    def load(self, saved: Any) -> None:
        for e, r in (saved.items() if isinstance(saved, dict) else ()):
            if isinstance(r, dict) and isinstance(r.get("moved"), (int, float)) and isinstance(r.get("values"), dict):
                self.seen[e] = {"moved": float(r["moved"]), "values": dict(r["values"])}
                self._saved[e] = float(r["moved"])

    def dump(self) -> dict:
        return self.seen

    def look(self, sensor: str, comp: Companions, state_of: Callable[[str], Optional[str]], last_seen: Any = None) -> dict:
        """Its health now: {battery (%), low, case_open, last_seen, moved}, each None when nothing says it. `last_seen`:
        the sensor's own attribute of that name (Zigbee2MQTT's older layout)."""
        def flag(e: Optional[str]) -> Optional[bool]:
            return {"on": True, "off": False}.get(str(state_of(e))) if e else None

        rec = self.seen.get(sensor)
        return {"battery": _number(state_of(comp.battery)) if comp.battery else None, "low": flag(comp.battery_low),
                "case_open": flag(comp.tamper),
                "last_seen": _time(state_of(comp.last_seen) if comp.last_seen else last_seen),
                "moved": rec["moved"] if rec else None}


def problems(cfg: Any, looks: Mapping[str, dict], now: float) -> list[dict]:
    """What is wrong with each sensor: {entity, code, value (%, or days)}, one battery problem at most per sensor."""
    h, out = cfg.sensor_health, []
    for e, x in looks.items():
        def add(code: str, value: Optional[int] = None, e: str = e) -> None:
            out.append({"entity": e, "code": code, "value": value})

        if x["battery"] is not None and h.battery and x["battery"] <= h.battery:
            add("battery", round(x["battery"]))
        elif x["low"]:
            add("battery_low")
        if x["case_open"]:
            add("case_open")
        if x["last_seen"] is not None:
            if h.unheard_after and now - x["last_seen"] > h.unheard_after * DAY:
                add("unheard", int((now - x["last_seen"]) // DAY))
        elif x["moved"] is not None and (x["battery"] is not None or x["low"] is not None):  # on a battery: it may be flat
            if h.still_after and now - x["moved"] > h.still_after * DAY:
                add("still", int((now - x["moved"]) // DAY))
    return out


def arming_note(cfg: Any, found: list[dict], name_of: Callable[[str], str], told: Optional[Mapping[str, Any]],
                now: float) -> tuple[Optional[Notify], Optional[dict]]:
    """The notification at arming, and what to remember as `told` ({t, keys}). None: nothing new since the last one, less than
    a week ago. `still` isn't told: a window nobody opens looks the same."""
    weak = [p for p in found if p["code"] != "still"]
    if not cfg.sensor_health.at_arming or not weak:
        return None, None if not weak else dict(told) if told else None
    keys = sorted({f"{p['entity']}:{'battery' if p['code'].startswith('battery') else p['code']}" for p in weak})
    if told and set(keys) <= set(told.get("keys") or ()) and now - float(told.get("t") or 0) < TOLD_AGAIN:
        return None, dict(told)
    text = " · ".join(cfg.t(f"engine.sensors_weak_{p['code']}", label=name_of(p["entity"]),
                            **({"percent": p["value"]} if p["code"] == "battery" else {"days": p["value"]} if p["code"] == "unheard" else {}))
                      for p in weak)
    labels = ", ".join(dict.fromkeys(name_of(p["entity"]) for p in weak))
    return (Notify(cfg.t("engine.sensors_weak_title"), text, {"tag": "vigie_sensors_weak"}, "sensors_weak", {"labels": labels}),
            {"t": now, "keys": keys})
