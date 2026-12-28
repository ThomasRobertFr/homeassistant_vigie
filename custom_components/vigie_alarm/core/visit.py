"""When a visit ends (visitor mode: core.Engine's visits; the HA layer keeps the times). Pure.

A visit ends at the later of the end asked for (`asked`: WhatsApp 'visite 2h', the panel's 1 h, a visitor code's `stay`;
for the card, Google, a code without one and the visitors' devices, its start) and its last activity + `visits.idle`,
but never after its ceiling: its start + `visits.max`. Activity: a door, an indoor person detection, a visitor's
device on the Wi-Fi (`here`: as long as one is, its planned end is the ceiling). A visit asked for again while it goes on takes
the new end; its ceiling still counts from its start.

So a pet sitter's visit ends `idle` after they leave; a long one goes on while someone moves, up to the ceiling;
a duration asked for is guaranteed, up to the ceiling too. A cat taken for a person can't keep the house in a visit beyond the ceiling.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from .const import DISARMED, UNKNOWN_STATES

__all__ = ["QUIET_OFF", "QUIET_VISIT", "QUIET_MODES", "VISIT_ASKED", "Quiet", "visit_can_start",
           "visit_end", "visit_start_times"]

QUIET_OFF = "off"
QUIET_VISIT = "visit"  # nothing sets the alarm off (core.Engine's visitor), nothing is seen or heard in the house
QUIET_MODES = (QUIET_OFF, QUIET_VISIT)
VISIT_ASKED = 3600  # s: a visit asked for by the panel's button or by WhatsApp, without a duration


@dataclass
class Quiet:
    """How the house is kept quiet: off or a visit, and until when (the HA layer's state, in the Store). `asked` and
    `ceiling`: see the module's docstring."""
    mode: str = QUIET_OFF
    until: Optional[float] = None  # epoch s: a visit ends by itself then
    chat: str = ""  # the WhatsApp chat that turned it on (its reminder and end go there)
    asked: Optional[float] = None  # a visit's end asked for; None: no visit
    ceiling: Optional[float] = None  # the latest a visit ends
    source: str = ""  # who started it (a code's name, "Visitor card", a WhatsApp sender…): the events' visit_source

    @property
    def visit(self) -> bool:
        return self.mode == QUIET_VISIT

    def dump(self) -> Optional[dict]:
        if not self.visit:
            return None
        return {"mode": self.mode, "until": self.until, "chat": self.chat, "asked": self.asked, "ceiling": self.ceiling,
                "source": self.source}

    @classmethod
    def load(cls, data: Any) -> "Quiet":
        """From the Store; anything else than a visit is off."""
        if not isinstance(data, dict) or data.get("mode") != QUIET_VISIT:
            return cls()
        return cls(mode=QUIET_VISIT, until=_num(data.get("until")), chat=str(data.get("chat") or ""),
                   asked=_num(data.get("asked")), ceiling=_num(data.get("ceiling")), source=str(data.get("source") or ""))


def _num(v: Any) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None



def visit_can_start(state: Optional[str], unarmed: bool = False) -> bool:
    """A visit starts while the alarm is on: arming, armed, and also during the countdown or the alarm (the
    visitor set it off, then typed their code: it stops them). Disarmed or unknown: no (someone who lives here is
    home, nothing to keep quiet). Nor during an alarm set off while disarmed (`unarmed`, vigie_alarm.trigger): only a
    resident stops it, and a visit would leave the house armed."""
    return not unarmed and state not in (None, DISARMED, *UNKNOWN_STATES)


def visit_end(asked: float, last: float, idle: float, ceiling: float) -> float:
    """When the visit ends, as known now: the later of its asked end and its last activity + idle, at most its
    ceiling."""
    return min(max(asked, last + idle), ceiling)


def visit_start_times(now: float, asked: float, started: Optional[float], idle: float, max_s: float,
                      here: bool = False) -> tuple[float, float, float]:
    """(asked, ceiling, planned end) for a visit starting now, or asked for again while going on (`started`: its
    start). `here`: a visitor's device is on the Wi-Fi."""
    ceiling = (started if started is not None else now) + max_s
    asked = min(asked, ceiling)
    return asked, ceiling, ceiling if here else visit_end(asked, now, idle, ceiling)
