"""What Google is told about the alarm (pure: no Home Assistant).

Google compares the state in HA's reply with the command it just sent. HA answers before anything has
changed, so the mirror entity shows the requested state at once (`override`) and Google's "arm" and
"disarm" don't read as errors.

Google only knows one arm level, `armed_away` (the entity's only arm feature): every armed state shows
as that. HA's reply for a disarmed panel names "the first supported arm level" and fails with
`notSupported` ("ce mode n'est pas disponible") when there is none, so there must be exactly one.
Visitor mode shows as "disarmed": for Google, "disarm" turns it on and "arm" turns it off."""

from __future__ import annotations

from .const import ARMED_STATES, ARMING

GOOGLE_ARMED = "armed_away"


def mirror_state(source: str | None, override: str | None, visitor: bool = False) -> str | None:
    """The state to show, from the alarm's state; `override` is the state a
    command just asked for, until things follow; `visitor`: Vigie's visitor mode is on. None means
    unavailable or unknown."""
    if override:
        return override
    if source in (None, "unknown", "unavailable"):
        return None
    if source == "disarming":
        return "disarmed"
    if source in ARMED_STATES or source == ARMING:  # the exit delay: Google already wants "armed"
        return "disarmed" if visitor else GOOGLE_ARMED
    return source  # disarmed, pending (entry delay), triggered
