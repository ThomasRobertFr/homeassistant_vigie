"""Which person detections to believe while the internet is down and the vision model can't look (the configuration's
`offline`; docs/how-it-works.md, "Without internet"). Pure: the engine says when, and what follows.

A detection alone says little: a cheap camera takes a cat for a person. What tells them apart is the pace, and each
sensor has its own. So a presence takes a rule: `detections` within `within` s. Every sensor the model would have
checked (`check: true`) follows the general rule alone, or its own (`offline:` on the sensor), or is trusted (one
detection is enough), or only recorded (never counts); and the joint rule counts them together, across the zones.

- A detection counts when the sensor turns on, or once it has stayed on `on_for` s (`held`, from the engine's timer);
  one of the same sensor less than `apart` s after its last one counted doesn't count.
- In the joint rule, two sensors of the same zone within SAME_SIGHT s count once: a camera's own detection and
  Frigate's, on the same cat.
- The garden's sensors stand apart: never in the joint rule, and one detection is enough unless they have their own
  rule (it only starts the garden watch's warning).
- Detections are noted while online too: the internet is found down some time after it was lost, and a check then
  waiting for its answer never gets it. A zone's detections the model did look at (nobody) are forgotten.
- A rule once met forgets what met it: it takes new detections to be met again.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Any, Optional

__all__ = ["OfflineRules", "Met", "sensor_rule", "SAME_SIGHT", "KEEP"]

SAME_SIGHT = 10  # s: two sensors of a zone turning on this close saw the same thing
KEEP = 120  # s: a detection stays this long after its rule's time: its check may still be waiting for its answer
_MAX = 200  # detections kept


@dataclass(frozen=True)
class Seen:
    t: float
    sensor: str
    zone: str


@dataclass(frozen=True)
class Met:
    """A rule was met."""
    zone: str  # its last detection's
    zones: tuple  # every zone it counted, in order
    detections: int
    seconds: int  # from its first detection to its last


def sensor_rule(cfg: Any, sensor: str, zone: str = "") -> tuple[str, Any, bool]:
    """(mode, rule, joint) of a zone sensor offline. mode: "rule", "trust" or "record"; `rule`: config.OfflineRule;
    `joint`: it takes part in the joint rule. A motion sensor without its own `offline` is only recorded. `sensor`
    not in the configuration (a simulation): the general rule."""
    s = cfg.check_sensors().get(sensor)
    zone = s.zone if s is not None else zone
    general, garden = cfg.offline.rule, bool(zone) and zone == cfg.garden.zone
    own = s.offline if s is not None else None
    if own is None:
        if s is not None and s.kind != "person":
            return "record", general, False
        return "rule", (general.one() if garden else general), not garden
    has_rule = any(v is not None for v in (own.detections, own.within, own.on_for, own.apart))
    rule = own.over(general.one() if garden and not has_rule else general)
    return own.mode, rule, own.joint and own.mode != "record" and not garden


class OfflineRules:
    def __init__(self, cfg: Any) -> None:
        self.cfg = cfg
        self.seen: deque[Seen] = deque(maxlen=_MAX)
        self.on: dict[str, tuple[str, float]] = {}  # sensors on, not counted yet (on_for) -> (zone, since)

    def reset(self) -> None:
        self.seen.clear()
        self.on.clear()

    # ---- inputs
    def detected(self, sensor: str, zone: str, now: float) -> Optional[int]:
        """A sensor turned on. The seconds it must stay on to count (then `held`), None: counted, or never will."""
        mode, rule, _joint = sensor_rule(self.cfg, sensor, zone)
        if mode == "record":
            return None
        if mode == "rule" and rule.on_for:
            self.on[sensor] = (zone, now)
            return rule.on_for
        self._count(Seen(now, sensor, zone), rule.apart if mode == "rule" else 0)
        return None

    def held(self, sensor: str, now: float) -> bool:
        """It is still on after `on_for`: it counts, from now."""
        zone, _since = self.on.pop(sensor, ("", 0.0))
        if not zone:
            return False
        self._count(Seen(now, sensor, zone), sensor_rule(self.cfg, sensor, zone)[1].apart)
        return True

    def cleared(self, sensor: str) -> bool:
        """It turned off. True: it was waiting to count, and won't."""
        return self.on.pop(sensor, None) is not None

    def forget(self, zone: str, until: float) -> None:
        """The model looked at this zone and saw nobody: its detections up to then were nobody."""
        self._keep(lambda s: s.zone != zone or s.t > until)

    def _count(self, seen: Seen, apart: float) -> None:
        last = next((s.t for s in reversed(self.seen) if s.sensor == seen.sensor), None)
        if last is None or seen.t - last >= apart:
            self.seen.append(seen)

    def _keep(self, wanted: Any) -> None:
        self.seen = deque((s for s in self.seen if wanted(s)), maxlen=_MAX)

    # ---- the rules
    def take(self, now: float, garden: bool = False) -> Optional[Met]:
        """The first rule met by the detections noted, which are then forgotten; None. `garden`: the garden's sensors,
        else the others."""
        out = self._own(now, garden) or (None if garden else self._joint(now))
        if out is not None:
            self._keep(lambda s: (s.zone == self.cfg.garden.zone) is not garden)
        return out

    def _of(self, garden: bool) -> list[Seen]:
        return [s for s in self.seen if (s.zone == self.cfg.garden.zone) is garden]

    def _own(self, now: float, garden: bool) -> Optional[Met]:
        by: dict[str, list[Seen]] = {}
        for s in self._of(garden):
            by.setdefault(s.sensor, []).append(s)
        for sensor, seen in by.items():
            mode, rule, _joint = sensor_rule(self.cfg, sensor, seen[0].zone)
            met = _met(seen, 1 if mode == "trust" else rule.detections, rule.within, 1, now)
            if met is not None:
                return met
        return None

    def _joint(self, now: float) -> Optional[Met]:
        joint = self.cfg.offline.joint
        if not joint.enabled:
            return None
        seen: list[Seen] = []
        for s in self._of(garden=False):
            if not sensor_rule(self.cfg, s.sensor, s.zone)[2]:
                continue
            last = next((x for x in reversed(seen) if x.zone == s.zone), None)
            if last is None or last.sensor == s.sensor or s.t - last.t >= SAME_SIGHT:
                seen.append(s)
        return _met(seen, joint.detections, joint.within, joint.zones, now)


def _met(seen: list[Seen], detections: int, within: float, zones: int, now: float) -> Optional[Met]:
    """`detections` of these (in time order) within `within` s, in `zones` different zones; not over for more than KEEP."""
    for i, last in enumerate(seen):
        span = [s for s in seen[:i + 1] if last.t - s.t <= within]
        where = tuple(dict.fromkeys(s.zone for s in span))
        if len(span) >= detections and len(where) >= zones and now - last.t <= KEEP:
            return Met(last.zone, where, len(span), round(last.t - span[0].t))
    return None
