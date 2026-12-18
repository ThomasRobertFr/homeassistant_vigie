"""tools/vigie_ui: the demo week generates with this checkout's core, and the fake Home Assistant answers every
message the panel sends (a new one in www/js must get its answer in web/fake_ha.js)."""

import re
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "tools" / "vigie_ui"
WWW = ROOT / "custom_components" / "vigie_alarm" / "www"


@pytest.fixture(scope="module")
def demos():
    sys.path.insert(0, str(UI))
    import generate
    return generate.generate()


def test_fake_ha_answers_every_message_the_panel_sends():
    sent = {m for f in (WWW / "js").glob("*.js") for m in re.findall(r'type: *"([a-z_/]+)"', f.read_text())}
    fake = (UI / "web" / "fake_ha.js").read_text()
    answered = set(re.findall(r'^\s*"([a-z_/]+)": ', fake, re.M)) | {"vigie_alarm/live/subscribe"}  # the subscription
    assert "vigie_alarm/live/subscribe" in fake
    assert sent <= answered, f"no answer in web/fake_ha.js for {sorted(sent - answered)}"


def test_moments(demos):
    assert set(demos) == {"", "alarm"}
    end, alarm = demos[""], demos["alarm"]
    assert end["state"]["alarm"]["state"] == "armed_night"
    assert alarm["state"]["alarm"]["state"] == "triggered"
    assert alarm["state"]["engine"]["lost"] == ["living_room"]  # the unplugged camera
    assert alarm["offline"]["living_room"][0][1] is None


def test_nothing_after_its_moment(demos):
    """The alarm moment's data: no event, call or motion later than it (the engine's deadlines may be)."""
    d = demos["alarm"]
    now = d["now"]
    later = [e["t"] for c in d["state"]["cameras"] for e in c["history"] if e["t"] > now + 60]
    later += [c["t"] for c in d["llm_calls"]["calls"] if c["t"] > now]
    later += [r["lu"] for rows in d["history"].values() for r in rows if r["lu"] > now]
    assert not later


def test_events_tell_apart(demos):
    """The panel steps through a zone's events by their time: no two of a zone at the same time."""
    for d in demos.values():
        for c in d["state"]["cameras"]:
            twins = [t for t, n in Counter(e["t"] for e in c["history"]).items() if n > 1]
            assert not twins, (c["room"], twins)


def test_pictures_exist(demos):
    pics = {p for r in demos[""]["pool"].values() for ps in r.values() for p in ps}
    for f in pics:
        assert (UI / "house" / "pictures" / f.removeprefix("/media/demo/")).is_file()
    for d in demos.values():
        named = set(re.findall(r'"(/media/[^"]+\.jpg)"', repr(d).replace("'", '"')))
        assert named <= pics, sorted(named - pics)[:5]


def test_motion_generated(demos):
    rows = demos[""]["history"]
    assert all(rows.values()), [e for e, r in rows.items() if not r]  # every sensor pulses in the week
    for e, r in rows.items():
        assert [x["lu"] for x in r] == sorted(x["lu"] for x in r), e
