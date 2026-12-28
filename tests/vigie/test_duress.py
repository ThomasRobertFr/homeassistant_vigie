"""A silent call for help: core/duress.py, the duress codes, their configuration."""

import json

import pytest
from test_hazards import WHATSAPP, conf
from vigie_core import CodeCheck, EVENT_TYPES
from vigie_core.commands import CancelTimer, ChatPost, Notify, StartTimer
from vigie_core.config import ConfigError, parse_config
from vigie_core.duress import AGAIN, NEAR, OUT_FOR, Duress, DuressClear, DuressRecord, surely_out

CODES = [{"name": "Alice", "type": "resident", "code": "1234", "duress_code": "9876"}, {"name": "Cleaner", "type": "visitor", "code": "5555"}]
FRIEND, CHAT = "notify.mobile_app_friend", "33600000000@c.us"


def cfg(codes=CODES, wa=True, **duress):
    top = {"access": codes, "duress": {"to": [FRIEND, CHAT] if wa else [FRIEND], **duress}}
    return parse_config(conf(**top, **({"whatsapp": WHATSAPP} if wa else {})))


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


def of(cmds, kind):
    return [c for c in cmds if isinstance(c, kind)]


@pytest.fixture
def clock():
    return Clock()


# ---- the messages and the recording
def test_told_at_once_then_again_then_it_ends(clock):
    d = Duress(cfg(record_for=1000, again=[60, 180]), clock)
    out = d.start("Alice")
    assert of(out, DuressRecord)[0].folder == d.record and d.record.startswith("incident_")
    assert of(out, Notify)[0].targets == (FRIEND,) and of(out, ChatPost)[0].chats == (CHAT,)
    assert "Alice" in of(out, Notify)[0].message and "Alice" in of(out, ChatPost)[0].text
    told, at = 1, []
    while d.record:
        clock.now += of(out, StartTimer)[0].seconds
        out = d.step()
        told += len(of(out, Notify))
        at += [clock.now - 1_000_000] * len(of(out, Notify))
    assert told == 3 and at == [60, 180] and clock.now == 1_001_000
    assert of(out, DuressRecord) == [DuressRecord(None)] and not of(out, Notify)
    assert d.spans() == [(1_000_000, 1_001_000)]


def test_it_carries_on_the_alarms_record(clock):
    d = Duress(cfg(), clock)
    assert of(d.start("Alice", folder="incident_20260101_000000"), DuressRecord)[0].folder == "incident_20260101_000000"


def test_asked_twice(clock):
    d = Duress(cfg(), clock)
    first = d.start("Alice") and d.record
    clock.now += AGAIN - 1
    assert d.start("Alice") == []  # the same code typed twice
    assert of(d.start(reason="button"), Notify)  # somebody else's call
    clock.now += AGAIN + 1
    out = d.start(reason="button")
    assert of(out, Notify) and not of(out, DuressRecord) and d.record == first and d.asked == clock.now


def test_no_reminder_after_the_end(clock):
    d = Duress(cfg(again=[60, 600], record_for=300), clock)
    out = d.start("Alice")
    clock.now += of(out, StartTimer)[0].seconds
    out = d.step()
    assert of(out, Notify) and of(out, StartTimer)[0].seconds == 240
    clock.now += 240
    assert not of(d.step(), Notify) and d.record is None


def test_no_repeat(clock):
    d = Duress(cfg(again=[], record_for=600), clock)
    assert of(d.start("Alice"), StartTimer)[0].seconds == 600


def test_someone_is_on_it(clock):
    d = Duress(cfg(again=[60, 180]), clock)
    note = of(d.start("Alice"), Notify)[0]
    button = note.data["actions"][0]["action"]
    out = d.handled(button, "Bob")
    assert "Bob" in of(out, Notify)[0].message and "Bob" in of(out, ChatPost)[0].text and not of(out, ChatPost)[0].pictures
    assert of(out, Notify)[0].data["tag"] != note.data["tag"] and "actions" not in of(out, Notify)[0].data
    assert d.record and of(out, StartTimer)[0].seconds == 1800  # no reminder left, the recording goes on
    assert d.handled(button, "Carol") == []  # already
    again = Duress(d.cfg, clock)
    again.restore(d.dump())
    assert again.handler == "Bob" and not of(again.resume(), Notify)
    clock.now += AGAIN + 1
    assert of(d.start("Alice"), Notify) and d.handled(button, "Bob") == []  # a new call: the old button is dead
    assert d.handled(d.button())  # by nobody known


def test_stop(clock):
    d = Duress(cfg(), clock)
    assert d.stop() == []
    d.start("Alice")
    out = d.stop()
    assert of(out, CancelTimer) and of(out, DuressRecord) and not of(out, Notify) and not of(out, ChatPost)
    assert d.step() == []


def test_a_test_records_nothing(clock):
    d = Duress(cfg(), clock)
    out = d.test()
    assert d.record is None and [type(c) for c in out] == [Notify, ChatPost] and out[0].title.startswith("🧪")
    assert not out[1].pictures and of(d.start("Alice"), ChatPost)[0].pictures  # a test shows nothing of the house


def test_a_restart(clock):
    d = Duress(cfg(again=[60, 180, 600, 1200]), clock)
    d.start("Alice")
    clock.now += 950  # three of them were due while Home Assistant was stopped
    again = Duress(d.cfg, clock)
    again.restore(json.loads(json.dumps(d.dump())))
    out = again.resume()
    assert of(out, DuressRecord)[0].folder == d.record and len(of(out, Notify)) == 1
    assert of(out, StartTimer)[0].seconds == 250
    clock.now += 10_000
    late = Duress(d.cfg, clock)
    late.restore(again.dump())
    assert of(late.resume(), DuressRecord)[-1] == DuressRecord(None) and late.record is None


@pytest.mark.parametrize("bad", [None, [], {"record": "incident_x"}, {"past": [1]}, {"record": "x", "started": "y", "asked": 1, "told": 1}])
def test_an_unreadable_store(bad, clock):
    d = Duress(cfg(), clock)
    d.restore(bad)
    assert d.record is None and d.resume() == []


def test_the_journal_lines_it_hides(clock):
    d = Duress(cfg(), clock)
    assert not d.hides("🔓 disarming")
    d.start("Alice")
    name = d.record
    assert d.hides(f"🎞️ capture → {name}: 3 cameras") and not d.hides("🎞️ capture → incident_1")
    d.stop()
    assert d.hides(f"🎬 footage of {name} copied")  # written after its end


def test_its_event_is_not_listed():
    assert "duress" not in EVENT_TYPES


# ---- the residents who are out
ALICE, BOB = "notify.mobile_app_alice", "notify.mobile_app_bob"
HOME = [{"name": "Alice", "type": "resident", "presence": "person.alice", "notify": ALICE}, {"name": "Bob", "type": "resident", "presence": "person.bob", "notify": BOB},
        {"name": "Carol", "type": "resident", "presence": "person.carol"}]


def house(clock, out, to=("residents", FRIEND)):
    return Duress(parse_config(conf(access=[{**CODES[0], **HOME[0]}, CODES[1], *HOME[1:]], duress={"to": list(to)})), clock, out=lambda: out)


def phones(cmds):
    return [t for n in of(cmds, Notify) for t in n.targets]


def test_only_those_who_are_out_and_never_whose_code_it_is(clock):
    out = {"Alice", "Bob", "Carol"}  # Alice's phone still says away: she has just been brought in
    d = house(clock, out)
    told = d.start("Alice")
    assert phones(told) == [FRIEND, BOB]
    friend, bob = of(told, Notify)
    assert "Don't go home" in bob.message and "Don't go home" not in friend.message
    assert phones(house(clock, {"Alice"}).start("Alice")) == [FRIEND]
    assert phones(house(clock, set()).start(reason="desk")) == [FRIEND]
    assert phones(house(clock, {"Alice"}).start(reason="desk")) == [FRIEND, ALICE]  # nobody knows who pressed it


def test_looked_at_again_before_each_message(clock):
    out = {"Bob"}
    d = house(clock, out)
    d.start("Alice")
    assert d.back() == []
    out.clear()
    assert d.back() == [DuressClear(BOB)] and d.back() == []  # home: off his phone, once
    clock.now += 60
    assert phones(d.step()) == [FRIEND]
    out.add("Bob")
    assert phones(d.handled(d.button(), "Friend")) == [FRIEND, BOB]


def test_who_was_told_survives_a_restart(clock):
    d = house(clock, {"Bob"})
    d.start("Alice")
    again = house(clock, set())
    again.restore(json.loads(json.dumps(d.dump())))
    assert again.back() == [DuressClear(BOB)]


def test_a_test_reaches_every_phone(clock):
    d = house(clock, set())
    assert phones(d.test()) == [FRIEND, ALICE, BOB] and d.back() == []


@pytest.mark.parametrize("present, since, distance, out", [
    (False, OUT_FOR, None, True), (False, OUT_FOR, NEAR + 1, True), (False, OUT_FOR, NEAR, False),
    (False, OUT_FOR - 1, NEAR + 1, False), (False, None, None, False), (True, OUT_FOR, NEAR + 1, False), (None, OUT_FOR, None, False)])
def test_surely_out(present, since, distance, out):
    assert surely_out(present, None if since is None else 1_000_000 - since, 1_000_000, distance) is out


@pytest.mark.parametrize("top, match", [
    ({"access": [{**HOME[2], "code": "1234"}], "duress": {"to": ["residents"]}}, "needs the `notify` and the `presence`"),
    ({"access": [CODES[0], {**HOME[1], "presence": None, "code": "4444"}], "duress": {"to": ["residents"]}}, "needs the `notify` and the `presence`"),
    ({"access": [CODES[0], HOME[1]], "duress": {"to": [BOB]}}, "resident's phone"),
    ({"access": [HOME[0], HOME[0]]}, "same name"),
    ({"access": [HOME[0], {**HOME[0], "name": "B", "presence": "person.b"}]}, "same notify"),
    ({"access": [{**HOME[2], "notify": "light.x"}]}, "not a notify"),
    ({"access": [{**HOME[2], "duress_code": "1234"}]}, "beside a code"),
])
def test_refused_residents(top, match):
    with pytest.raises(ConfigError, match=match):
        parse_config(conf(**top))


def test_the_overview_warns_when_only_residents_are_told():
    from vigie_core.setup import setup_view
    codes = lambda to: {i["code"] for i in setup_view(house(lambda: 0, set(), to).cfg, {})["issues"]}  # noqa: E731
    assert "duress_residents_only" in codes(["residents"]) and "duress_residents_only" not in codes(["residents", FRIEND])


# ---- the codes
def test_a_duress_code_is_its_owners(clock):
    c = CodeCheck(cfg().access, clock)
    plain, forced = c.check("1234"), c.check("9876")
    assert plain.ok and not plain.duress
    assert forced.ok and forced.name == plain.name == "Alice" and forced.duress == "Alice" and forced.visitor is None
    assert not c.check("9876", via_google=True).duress


def test_a_duress_code_asks_for_help_while_the_codes_are_locked(clock):
    c = CodeCheck(cfg().access, clock)
    for _ in range(5):
        c.check("0000")
    res = c.check("9876")
    assert not res.ok and res.reason == "locked" and res.duress == "Alice"


# ---- the configuration
@pytest.mark.parametrize("codes, match", [
    ([{"name": "Alice", "type": "resident", "code": "1234", "duress_code": "1234"}], "the same code twice"),
    ([{"name": "Alice", "type": "resident", "code": "1234", "duress_code": "12"}], "4 to 8 digits"),
    ([*CODES, {"name": "Bob", "type": "resident", "code": "9876"}], "the same code twice"),
    ([CODES[0], {"name": "Cleaner", "type": "visitor", "code": "5555", "duress_code": "4444"}], "duress_code: not for a visitor"),
])
def test_refused_codes(codes, match):
    with pytest.raises(ConfigError, match=match) as err:
        cfg(codes)
    assert "9876" not in str(err.value) and "1234" not in str(err.value)


def test_a_duress_code_needs_someone_to_tell():
    with pytest.raises(ConfigError, match=r"duress\.to"):
        parse_config(conf(access=CODES))


def test_the_phones_of_the_house_are_refused():
    with pytest.raises(ConfigError, match="not phones"):
        cfg(to=["phones"])


@pytest.mark.parametrize("again", [60, [60, 60], [180, 60], [5]])
def test_refused_reminders(again):
    with pytest.raises(ConfigError, match=r"duress\.again"):
        cfg(again=again)


def test_chats_need_whatsapp():
    with pytest.raises(ConfigError, match="needs whatsapp"):
        cfg(wa=False, to=[CHAT])
    with pytest.raises(ConfigError, match="needs whatsapp.alert_chats"):
        cfg(wa=False, to=["groups"])
    assert cfg(to=["groups"]).duress.to == ("groups",)
