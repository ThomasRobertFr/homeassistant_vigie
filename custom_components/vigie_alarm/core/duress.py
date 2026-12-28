"""A silent call for help: a duress code typed at the keypad, or `vigie_alarm.duress` (a hidden button). Pure.

It is an incident of its own, beside the alarm (as core/hazards.py's): the alarm does exactly what was asked, a real
disarm with a duress code, so nothing in the house has to be disguised. `Duress` is fed `start`, `stop` and its timer, and
answers commands; `duress.py` (the HA layer) carries them out, apart from the alarm's and from its filters.

- Who is told is `duress.to` only, never `notify.targets`: those are the phones of the people in the house.
- `residents` in it: those who are surely out (`surely_out`), looked at before each message, and told not to come home.
  Never whoever typed the code: a phone may still say "away" a while after it came in. Someone who comes home has the
  message taken off their phone (`back`).
- They are told at once, then at each time of `again`, with new pictures, until one of them presses "I'm on it" (`handled`):
  the others are told who.
- The recording lasts `record_for`, then ends without a word. Asked for again meanwhile, it starts over.
- Nothing about it is written where someone in the house could read it: `hides` tells the journal which lines to drop."""

from __future__ import annotations

import time as _time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from .commands import CancelTimer, ChatPost, Notify, StartTimer
from .config import NOTIFY_GROUPS, NOTIFY_RESIDENTS, Config
from .const import ACTION_DURESS_ACK, INCIDENT_PREFIX, T_DURESS
from .whatsapp import home_name

__all__ = ["Duress", "DuressRecord", "surely_out"]

AGAIN = 60  # s: asked for again this soon (a code typed twice), nobody is told again
OUT_FOR = 600  # s: a resident out for less may be coming in with whoever forces the other one
NEAR = 1000  # m from home: a phone's position is late when it comes home
PAST = 50  # recordings remembered: their pictures are kept, their journal lines hidden


@dataclass(frozen=True)
class DuressRecord:
    """The recording: every watching camera into this folder; None: it ends."""
    folder: Optional[str]


def surely_out(present: Optional[bool], since: Optional[float], now: float, distance: Optional[float]) -> bool:
    """A resident who can be told without the message being seen in the house. `present`: presence.is_present of their
    state; `since`: they left then (None: not known); `distance`: m from home (None: not known). In doubt, no."""
    return present is False and since is not None and now - since >= OUT_FOR and (distance is None or distance > NEAR)


@dataclass(frozen=True)
class DuressClear:
    """Take the messages off this phone."""
    target: str


class Duress:
    """`out`: the names of the residents who are surely out, now."""

    def __init__(self, cfg: Config, clock: Optional[Callable[[], float]] = None,
                 out: Optional[Callable[[], set[str]]] = None) -> None:
        self.cfg, self.clock, self.out = cfg, clock or _time.time, out or (lambda: set())
        self.reached: set[str] = set()  # the residents told of this call
        self.record: Optional[str] = None  # its folder; set while it goes on
        self.started = 0.0
        self.asked = 0.0  # the last time it was asked for: the messages and the end count from it
        self.told = 0  # the messages sent since
        self.who = ""  # whose duress code ("": the service)
        self.reason = ""  # the service's
        self.handler = ""  # who said "I'm on it"
        self.past: list[tuple[str, float, float]] = []  # (folder, from, to) of those over

    # ---- inputs
    def start(self, who: str = "", reason: str = "", folder: str = "") -> list[Any]:
        """Help is asked for. `folder`: the alarm's incident going on, whose record it carries on."""
        now = self.clock()
        out: list[Any] = []
        if self.record is None:
            self.started = now
            self.record = folder or INCIDENT_PREFIX + _time.strftime("%Y%m%d_%H%M%S", _time.localtime(now))
            out.append(DuressRecord(self.record))
        elif now - self.asked < AGAIN and (who, reason) == (self.who, self.reason):
            return []
        self.asked, self.told, self.who, self.reason, self.handler = now, 0, who, reason, ""
        self.reached = set()
        return [*out, *self.step()]

    def back(self) -> list[Any]:
        """The residents' states changed: the message is taken off the phone of those who aren't surely out any more."""
        gone = self.reached - self.out()
        self.reached -= gone
        return [DuressClear(r.notify) for r in self.cfg.residents if r.name in gone]

    def button(self) -> str:
        """The action of this call's "I'm on it": an older call's button does nothing."""
        return f"{ACTION_DURESS_ACK}{int(self.asked)}"

    def handled(self, action: str, who: str = "") -> list[Any]:
        """Someone is on it: no more reminders, everyone is told who. The recording goes on."""
        if self.record is None or self.handler or action != self.button():
            return []
        t = self.cfg.t
        self.handler = who or t("duress.someone")
        return [*self.message(t("duress.title", home=home_name(self.cfg)), t("duress.handled", who=self.handler),
                              {"tag": "vigie_duress_handled", "level": "important"}), *self.step()]

    def stop(self) -> list[Any]:
        """Over: at the end of `record_for`, or asked for (the service)."""
        if self.record is None:
            return []
        self.past = [*self.past, (self.record, self.started, self.clock())][-PAST:]
        self.record = None
        return [CancelTimer(T_DURESS), DuressRecord(None)]

    def step(self) -> list[Any]:
        """What is due now, then the timer of what comes next."""
        if self.record is None:
            return []
        now, d = self.clock(), self.cfg.duress
        end = self.asked + d.record_for
        if now >= end:
            return self.stop()
        out: list[Any] = []
        times = [] if self.handler else [self.asked + x for x in (0, *d.again)]
        due = sum(t <= now for t in times)
        if due > self.told:  # those a stop of Home Assistant made late are one message
            out = self._tell(now)
            self.told = due
        following = next((t for t in times if t > now), end)
        return [*out, StartTimer(T_DURESS, max(0.5, min(following, end) - now))]

    # ---- who is told
    def _tell(self, now: float) -> list[Any]:
        t, at = self.cfg.t, _time.strftime("%H:%M", _time.localtime(self.asked))
        body = t("duress.code", who=self.who, time=at) if self.who else t("duress.asked", reason=self.reason, time=at)
        if self.told:
            body += " " + t("duress.still", minutes=round((now - self.asked) / 60))
        return self.message(t("duress.title", home=home_name(self.cfg)), f"{body} {t('duress.advice')}",
                            {"tag": "vigie_duress", "level": "alarm",
                             "actions": [{"action": self.button(), "title": t("duress.button")}]})

    def test(self) -> list[Any]:
        """The message its recipients would get, marked as a test: nothing is recorded."""
        t = self.cfg.t
        return self.message("🧪 " + t("duress.title", home=home_name(self.cfg)), t("duress.test"),
                            {"tag": "vigie_duress", "level": "alarm"}, test=True)

    def _residents(self) -> list[Any]:
        """The residents to tell now: surely out, and not whose code it is."""
        out = self.out()
        return [r for r in self.cfg.residents if r.notify and r.name in out and r.name != self.who]

    def message(self, title: str, body: str, data: dict, test: bool = False) -> list[Any]:
        """To everyone of `duress.to`; a `test`, to every resident with a phone, home or not."""
        phones, chats = [], []
        residents: list[Any] = []
        for to in self.cfg.duress.to:
            if to == NOTIFY_RESIDENTS:
                residents = [r for r in self.cfg.residents if r.notify] if test else self._residents()
            elif to == NOTIFY_GROUPS:
                chats += self.cfg.whatsapp.alert_chats
            else:
                (chats if "@" in to else phones).append(to)
        out: list[Any] = []
        if phones:  # no kind: it can't be turned off, reworded or sent elsewhere, and opens no page of the panel
            out.append(Notify(title, body, data, targets=tuple(phones)))
        if residents:
            if not test:
                self.reached.update(r.name for r in residents)
                body_out = f"{body} {self.cfg.t('duress.stay_away')}"
            else:
                body_out = body
            out.append(Notify(title, body_out, data, targets=tuple(r.notify for r in residents)))
        if chats:
            out.append(ChatPost(tuple(dict.fromkeys(chats)), f"{title}\n{body}",
                                pictures=bool(data.get("actions"))))  # the call itself, not a test nor "I'm on it"
        return out

    # ---- what stays hidden, what is kept
    def hides(self, line: str) -> bool:
        """A journal line that would give it away: one that names its recording."""
        return any(f in line for f in (self.record, *(p[0] for p in self.past)) if f)

    def spans(self) -> list[tuple[float, float]]:
        """When the recordings that are over ran: their pictures are kept as an incident's."""
        return [(t0, t1) for _, t0, t1 in self.past]

    # ---- a restart
    def dump(self) -> dict:
        return {"record": self.record, "started": self.started, "asked": self.asked, "told": self.told, "who": self.who,
                "reason": self.reason, "handler": self.handler, "reached": sorted(self.reached), "past": [list(p) for p in self.past]}

    def restore(self, saved: Any) -> None:
        """What `dump` gave; anything unreadable is a fresh start. `resume()` carries on."""
        if not isinstance(saved, dict):
            return
        try:
            self.past = [(str(f), float(a), float(b)) for f, a, b in saved.get("past") or ()]
            if not saved.get("record"):
                return
            started, asked, told = float(saved["started"]), float(saved["asked"]), int(saved["told"])
        except (TypeError, ValueError, KeyError):
            return
        self.record, self.started, self.asked, self.told = str(saved["record"]), started, asked, told
        self.who, self.reason = str(saved.get("who") or ""), str(saved.get("reason") or "")
        self.handler = str(saved.get("handler") or "")
        self.reached = {r.name for r in self.cfg.residents} & set(map(str, saved.get("reached") or ()))

    def resume(self) -> list[Any]:
        """After a restart: the recording goes on into the same folder, the messages where they were."""
        return [DuressRecord(self.record), *self.step()] if self.record is not None else []
