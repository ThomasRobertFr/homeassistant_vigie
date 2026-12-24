"""Whether Google Drive answers (no I/O, no Home Assistant): the uploads' outage logic, carried out by cloud.py and
resend.py.

An upload that gets no answer (network, timeout, Google's servers) DOWN_AFTER times in a row, none succeeding in between,
means Drive is out of reach: the next files are held at once instead of each trying for 45 s and filling the slots, so
the newest pictures leave first once it answers again. Any answer, a refusal included, means it is back."""

from __future__ import annotations

from typing import Optional

from .clients import ApiError

__all__ = ["Uplink", "no_answer", "resend_pause", "SENT", "HELD", "FAILED"]

DOWN_AFTER = 3
# What became of an upload: SENT; HELD, worth sending again later (Drive out of reach, or its rate limit); FAILED, for good.
SENT, HELD, FAILED = "sent", "held", "failed"
PROBE_PAUSES = (10, 15, 30)  # s between two looks at a Drive that doesn't answer (the last one repeated)
SEND_PAUSE_MAX = 300  # s between two sendings of what is held, when Drive answers but the sending fails


def no_answer(err: ApiError) -> bool:
    """Nobody at the other end, or a server in trouble; not a refusal nor a rate limit (Drive is there)."""
    return err.kind in ("network", "timeout", "overloaded") or err.status == 408


def resend_pause(looks: int, sendings: int) -> float:
    """The pause before the next look at Drive: `looks` without an answer so far, `sendings` failed although it answered."""
    pause = PROBE_PAUSES[min(looks, len(PROBE_PAUSES) - 1)]
    return min(SEND_PAUSE_MAX, max(pause, PROBE_PAUSES[-1] * 2 ** (sendings - 1))) if sendings else pause


class Uplink:
    def __init__(self) -> None:
        self.fails = 0  # without an answer, in a row
        self.down_since: Optional[float] = None

    @property
    def down(self) -> bool:
        return self.down_since is not None

    def failed(self, err: ApiError, now: float) -> bool:
        """A request failed. True: Drive is out of reach from now on."""
        if not no_answer(err):
            self.fails = 0
            return False
        self.fails += 1
        if self.down or self.fails < DOWN_AFTER:
            return False
        self.down_since = now
        return True

    def answered(self, now: float) -> Optional[float]:
        """Drive answered. How long it was out of reach (s), when it was."""
        since, self.down_since, self.fails = self.down_since, None, 0
        return None if since is None else now - since
