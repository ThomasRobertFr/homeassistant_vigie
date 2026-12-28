"""The cameras' and sirens' losses in one notification (tamper.group_for), the cameras' restart window
(tamper.camera_restarts), and the contacts' own tamper switches."""

import copy
import time

import pytest
import vigie_core as E
from test_engine import MAIN, RAW3, Clock, arm, disarm, entry_over, kinds, pending, trigger

LIVING = E.LOST_PREFIX + "living"


def at(hhmm):
    """Today at this time, on this machine's clock (as the engine reads it)."""
    lt = time.localtime()
    h, m = map(int, hhmm.split(":"))
    return time.mktime((lt.tm_year, 6, 15, h, m, 0, 0, 0, -1))


def house(clk, **tamper):
    raw = copy.deepcopy(RAW3)
    raw["tamper"] = {**(raw.get("tamper") or {}), **tamper}
    e = E.Engine(E.parse_config(raw), clock=clk)
    for r in e.watched:
        e.camera_ping(r, True)
    return e


@pytest.fixture
def clk():
    c = Clock()
    c.t = at("12:00")
    return c


def lose(e, clk, room, after=60):
    e.camera_ping(room, False)
    clk.t += after
    return e.timer_fired(E.LOST_PREFIX + room)


def note(out):
    return next(c for c in out if isinstance(c, E.Notify))


def test_losses_share_a_notification(clk):
    e = house(clk)
    arm(e)
    first = note(lose(e, clk, "living"))
    assert first.data == {"tag": "vigie_cam_lost", "level": "important"} and first.title == e.cfg.t("engine.camera_lost_title", name="living")
    clk.t += 60
    second = note(lose(e, clk, "garden"))  # another camera: an alert too, both named
    assert second.data == first.data and "living, garden" in second.title
    back = note(e.camera_ping("living", True))
    assert "garden" in back.title and "living" not in back.title  # still told: garden is gone
    assert back.data == {"tag": "vigie_cam_lost", "level": "low", "alert_once": True} and back.kind == "camera_back"
    assert "living" in back.message and "12:00" in back.message
    both = note(e.camera_ping("garden", True))
    assert "living, garden" in both.title or "garden, living" in both.title


def test_a_camera_that_comes_and_goes_only_updates_it_until_it_stays_gone(clk):
    e = house(clk)
    arm(e)
    lose(e, clk, "living")
    e.camera_ping("living", True)
    clk.t += 60
    out = lose(e, clk, "living")
    assert note(out).data["level"] == "low" and kinds(out)[0] == "RecordEvent"  # in the journal all the same
    again = next(c for c in out if isinstance(c, E.StartTimer))
    assert again.name == LIVING
    clk.t += again.seconds
    loud = e.timer_fired(LIVING)
    assert kinds(loud) == ["Notify"] and loud[0].data["level"] == "important"
    e.camera_ping("living", True)
    clk.t += 1800  # quiet for tamper.group_for: a new notification, an alert again
    assert note(lose(e, clk, "living")).data["level"] == "important"


def test_every_loss_is_an_alert_once_the_alarm_goes_off(clk):
    e = house(clk)
    arm(e)
    lose(e, clk, "living")
    e.camera_ping("living", True)
    pending(e, MAIN)
    entry_over(e)
    assert note(lose(e, clk, "living")).data["level"] == "important"


def test_not_grouped(clk):
    e = house(clk, group_for=0)
    arm(e)
    assert note(lose(e, clk, "living")).data["tag"] == "vigie_cam_living"
    out = note(lose(e, clk, "garden"))
    assert out.data["tag"] == "vigie_cam_garden" and "living" not in out.title + out.message
    back = note(e.camera_ping("living", True))
    assert back.data == {"tag": "vigie_cam_living"} and "garden" not in back.title
    assert note(lose(e, clk, "living")).data["level"] == "important"


def test_sirens_have_their_own(clk):
    e = house(clk)
    arm(e)
    e.siren_link("living", False)
    e.siren_link("bedroom", False)
    clk.t += 60
    e.timer_fired(E.SIREN_LOST_PREFIX + "living")
    n = note(e.timer_fired(E.SIREN_LOST_PREFIX + "bedroom"))
    assert n.data["tag"] == "vigie_siren_lost" and "living" in n.title and "bedroom" in n.title


def test_a_restart_in_its_window_says_nothing(clk):
    e = house(clk, camera_restarts=["05:30-06:05"])
    clk.t = at("05:40")
    arm(e)
    out = lose(e, clk, "living")
    assert out == [E.StartTimer(LIVING, 24 * 60 + 60)]  # until 06:05, then lost_after
    assert not e.lost and e.restarting == {"living"}
    assert kinds(e.camera_ping("living", True)) == ["CancelTimer"] and not e.restarting


def test_still_gone_after_the_window_is_told(clk):
    e = house(clk, camera_restarts=["05:30-06:05"])
    clk.t = at("05:40")
    arm(e)
    left = lose(e, clk, "living")[0].seconds
    clk.t += left
    out = e.timer_fired(LIVING)
    assert note(out).data["level"] == "important" and e.lost == {"living"} and not e.restarting


def test_a_countdown_ends_the_wait(clk):
    """A camera cut in the window by someone who then comes in: it counts at once."""
    e = house(clk, camera_restarts=["05:30-06:05"])
    clk.t = at("05:40")
    arm(e)
    lose(e, clk, "living")
    assert E.StartTimer(LIVING, 1) in pending(e, MAIN)
    entry_over(e)
    assert note(e.timer_fired(LIVING)).data["level"] == "important" and e.strong_until > clk.t


def test_the_window_covers_cameras_only_and_passes_midnight(clk):
    e = house(clk, camera_restarts=["23:50-00:10"])
    clk.t = at("23:55")
    arm(e)
    assert e._restart_left() == 15 * 60
    clk.t = at("00:05")
    assert e._restart_left() == 5 * 60
    e.siren_link("living", False)
    clk.t += 60
    assert note(e.timer_fired(E.SIREN_LOST_PREFIX + "living"))
    clk.t = at("00:10")
    assert e._restart_left() == 0


def test_disarming_forgets_the_wait(clk):
    e = house(clk, camera_restarts=["05:30-06:05"])
    clk.t = at("05:40")
    arm(e)
    lose(e, clk, "living")
    disarm(e)
    assert not e.restarting


@pytest.mark.parametrize("bad", ["05:30", "05:30-05:30", "25:00-26:00", "a-b", 530, {"from": "05:30"}])
def test_a_bad_window_is_refused(clk, bad):
    with pytest.raises(E.ConfigError, match="tamper.camera_restarts"):
        house(clk, camera_restarts=[bad])


# ------------------------------------------------------------------ the contacts' tamper switches
def test_a_case_opened_while_armed(clk):
    e = house(clk)
    assert e.contact_case(MAIN, False) == []
    arm(e)
    e.drain_events()
    out = e.contact_case(MAIN, True)
    assert kinds(out) == ["RecordEvent", "Notify"] and out[1].kind == "contact_tampered" and out[1].data["level"] == "important"
    assert e.state == E.ARMED_AWAY  # never the alarm by itself
    assert e.drain_events() == [("tamper", {"what": "case", "key": MAIN, "lost": True})]
    assert kinds(e.contact_case(MAIN, False)) == ["RecordEvent"]


def test_a_case_open_from_the_start_or_disarmed_is_no_alert(clk):
    e = house(clk)
    arm(e)
    assert e.contact_case(MAIN, True) == []  # its first word: a restart
    disarm(e)
    e.contact_case(MAIN, False)
    assert e.contact_case(MAIN, True) == []


def test_a_case_opened_during_the_alarm_is_a_strong_sign(clk):
    e = house(clk)
    e.contact_case(MAIN, False)
    trigger(e)
    e.contact_case(MAIN, True)
    assert e.strong_until > clk.t
