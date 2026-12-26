"""What is told once the internet is back (core/outage.py)."""

import time
from functools import partial

import pytest

import vigie_core as E  # noqa: E402 - loaded by conftest.py
from vigie_core.lang import tr
from vigie_core.outage import to_check

DAY = time.mktime((2027, 1, 12, 14, 0, 0, 0, 0, -1))
NAMES = {"living": "Living room", "kitchen": "Kitchen"}
SAW, CAT = ({"human": True, "confidence": 0.9, "description": "A man with a bag."}, {"human": False, "confidence": 0.0, "description": "A cat."})


def seen(room, at, verdict=None, **kw):
    e = {"room": room, "t": DAY + at, "mode": "evidence", "sensor": f"binary_sensor.{room}", "frames": [f"/media/{room}{at}.jpg"], **kw}
    if verdict:
        e.update(mode="llm", verdict=verdict, status="human" if verdict["human"] else "pet")
    return e


def alarm(milestone, at, **kw):
    return {"kind": "alarm", "milestone": milestone, "t": DAY + at, **kw}


def tell(entries=(), alarms=(), state=E.ARMED_AWAY, checked=True, until=900, lang="en"):
    return E.recap(partial(tr, lang), NAMES, DAY, DAY + until, sorted(entries, key=lambda e: -e["t"]), list(alarms), state,
                   state in E.ARMED_STATES, checked, lambda p: "url:" + p)


def test_which_detections_are_still_to_check():
    history = {"living": [seen("living", -100), seen("living", -60), seen("living", 30, CAT), seen("living", 60, pending=True),
                          seen("living", 90, frames=[]), seen("living", 120, mode="visit"), seen("living", 950)],
               "kitchen": [seen("kitchen", 100, mode="trusted"), seen("kitchen", 110, mode="check"), seen("kitchen", 130, sensor="")],
               "bowls": [seen("bowls", 50)]}
    got = E.unchecked(history, DAY, DAY + 900, skip=["binary_sensor.bowls"])
    assert [(e["room"], round(e["t"] - DAY)) for e in got] == [("kitchen", 100), ("living", -60)]


def test_a_moment_is_checked_once_and_the_latest_first():
    entries = [seen("living", 20), seen("kitchen", 18), seen("living", 15), seen("living", 5)]
    assert [round(e["t"] - DAY) for e in to_check(entries)] == [20, 18, 5]
    many = [seen("living", 2000 - 20 * i) for i in range(50)]
    assert to_check(many) == many[:E.LATE_CHECKS]


def test_nothing_happened_nothing_is_said():
    assert tell() is None


def test_only_cats():
    n = tell([seen("living", 60, CAT), seen("living", 65), seen("kitchen", 300, CAT)])
    assert n.title == "🌐 Internet back: nobody was seen" and n.data["level"] == "info" and "image" not in n.data
    assert n.message == "Down from 14:00 to 14:15. Detections: 3 (Living room, Kitchen). Nobody on the pictures."
    assert n.fields == {"minutes": 15, "detections": 3, "zones": "", "reason": ""} and n.kind == "internet_recap"


def test_someone_was_seen_once_per_zone_the_surest_picture():
    sure = {**SAW, "confidence": 1.0, "description": "A man."}
    n = tell([seen("living", 60, SAW), seen("living", 90, sure, hd="/media/hd.jpg"), seen("kitchen", 120, SAW)])
    assert n.title == "🚨 Internet back: someone was seen" and n.data["level"] == "alarm"
    assert "Seen at 14:01, Living room: A man. Seen at 14:02, Kitchen: A man with a bag." in n.message
    assert n.data["image"] == "url:/media/hd.jpg" and n.fields["zones"] == "Living room, Kitchen"
    assert tell([seen("living", 60, SAW)], state=E.DISARMED).data["level"] == "important"  # home since


def test_the_alarm_went_off():
    n = tell([seen("living", 60)], [alarm("pending", 60), alarm("triggered", 80, reason="Window opened"), alarm("disarmed", 200, by="Alex")],
             E.DISARMED, checked=False)
    assert n.title == "🚨 Internet back: the alarm went off" and n.fields["reason"] == "Window opened"
    assert n.message == ("Down from 14:00 to 14:15. The alarm went off at 14:01: Window opened. Disarmed at 14:03 (Alex). "
                         "Detections: 1 (Living room). Checking the pictures.")


@pytest.mark.parametrize("state, title", [(E.TRIGGERED, "is going off at home"), (E.PENDING, "a countdown is running")])
def test_what_goes_on_now_comes_first(state, title):
    n = tell([], [alarm("pending", 890)], state)
    assert title in n.title and n.data["level"] == "alarm"


def test_what_the_model_never_answered_is_said():
    n = tell([seen("living", 60), seen("kitchen", 90, CAT)])
    assert n.title.endswith("detections not checked") and n.message.endswith("Not checked: 1.")


def test_an_outage_over_midnight_says_the_day_and_french():
    n = tell([seen("living", 60, SAW)], until=86400, lang="fr")
    assert n.message.startswith("Coupure de 12/01 14:00 à 14:00.") and "Quelqu'un vu, Living room, 12/01 14:01 : A man" in n.message


def test_the_alarm_s_events_of_the_outage():
    sessions = [{"events": [alarm("armed", 10), alarm("pending", 50), alarm("disarmed", -5)]}, {"events": [alarm("triggered", 40), {"kind": "contact", "t": DAY + 30}]}]
    assert [e["milestone"] for e in E.alarm_events(sessions, DAY, DAY + 900)] == ["triggered", "pending"]
