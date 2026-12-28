"""Who is in the house: the residents (automatic arming) and the visitors' devices (visitor mode).

- `household`: the residents' last known states -> "home" while any of them is home, "not_home" once
  every known one is away, None while none is known. The engine's automatic arming works on that one
  value (core.Engine.person_changed): the first resident back disarms, the last one leaving arms.
- `VisitorWatch`: a visitor's phone on the Wi-Fi turns visitor mode on while the alarm is armed away (or
  vacation), and is the visit's activity while it stays there (core/visit.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

_UNKNOWN = (None, "", "unknown", "unavailable")


def is_present(state: Optional[str]) -> Optional[bool]:
    """person / device_tracker: "home"; binary_sensor (a ping): "on". None: not known (a glitch)."""
    if state in _UNKNOWN:
        return None
    return state in ("home", "on")


def household(states: dict[str, Optional[str]]) -> Optional[str]:
    """The residents' states (their last known one each) -> "home" / "not_home" / None (none known)."""
    known = [p for p in map(is_present, states.values()) if p is not None]
    if not known:
        return None
    return "home" if any(known) else "not_home"


MISSED_WINDOW = timedelta(hours=1)


def missed(at: str, last_alive: Optional[float], now: datetime) -> bool:
    """A daily time ("HH:MM") passed while Vigie was stopped, less than MISSED_WINDOW ago: it is caught up. `last_alive`
    (epoch): the Store's last write, which any arming or disarming updates, so one that ran is never run again over
    what was done since. `now`: local, aware."""
    if not at or last_alive is None:
        return False
    h, m = (int(x) for x in at.split(":"))
    due = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if due > now:
        due -= timedelta(days=1)
    return last_alive < due.timestamp() and now - due <= MISSED_WINDOW


ON, OFF = "on", "off"


@dataclass
class VisitorWatch:
    """Visitor mode from the visitors' devices. Pure: the HA layer feeds the device states and the mode,
    and runs what `decide` returns (`set_quiet`, then `mode_changed(by_wifi=True, ...)`).

    - A device present while the alarm is armed away or vacation (its exit delay, a countdown too; not night
      mode: a guest staying the night would make a real break-in a visit): a visit, which ends as any other (`visits.idle`
      after the device left and nobody moved, at most `visits.max`).
    - Off, only if the Wi-Fi turned it on (`owned`), once not away any more (disarmed: someone who lives here is back;
      night mode).
    - Ended while a device is present (the panel, Google 'arme', its ceiling reached): `blocked`, not turned on again
      until every device has been gone `idle` s, or the next disarm / night mode.
    """

    idle: float  # visits.idle
    present: dict[str, bool] = field(default_factory=dict)
    owned: bool = False
    blocked: bool = False
    gone_since: Optional[float] = None

    @property
    def any_present(self) -> bool:
        return any(self.present.values())

    def update(self, entity: str, state: Optional[str], now: float) -> None:
        """A device's state. Not known (unavailable) counts as gone: the idle delay covers a glitch."""
        self.present[entity] = bool(is_present(state))
        if self.any_present:
            self.gone_since = None
        elif self.gone_since is None:
            self.gone_since = now

    def due_in(self, now: float) -> Optional[float]:
        """Seconds until `decide` must run again to unblock (None: nothing pending)."""
        if self.any_present or self.gone_since is None or not self.blocked:
            return None
        return max(0.0, self.gone_since + self.idle - now)

    def decide(self, *, away: bool, visitor: bool, now: float) -> Optional[str]:
        """ON, OFF or None (nothing to do)."""
        if not away:  # disarmed or night mode
            self.blocked = False  # the next away arming starts afresh
            return OFF if self.owned and visitor else None
        if not self.any_present:
            if self.gone_since is not None and now - self.gone_since >= self.idle:
                self.blocked = False
            return None
        return None if self.blocked or visitor else ON

    def mode_changed(self, *, by_wifi: bool, visitor: bool) -> None:
        """Visitor mode changed (after `set_quiet`)."""
        if by_wifi:
            self.owned = visitor
            return
        self.owned = False
        if not visitor and self.any_present:
            self.blocked = True
