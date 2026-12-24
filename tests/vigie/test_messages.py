"""The catalogue of spoken messages and notifications (core/messages.py): their settings, the migration of older
configurations, and every notification Vigie sends having a kind of the catalogue."""

import re
import ast
import copy
from dataclasses import replace
from pathlib import Path

import pytest

import vigie_core as E  # noqa: E402 - loaded by conftest.py
from vigie_core import messages as M
from test_engine import MAIN, RAW, arm, pending

VIGIE = Path(__file__).resolve().parents[2] / "custom_components" / "vigie_alarm"


def cfg_with(**top):
    raw = copy.deepcopy(RAW)
    raw.update(top)
    return E.parse_config(raw)


# --------------------------------------------------------------------------- spoken messages

def test_defaults_say_what_vigie_said_before():
    cfg = E.parse_config(RAW)
    assert cfg.say("welcome", ["living"], seconds_left=120) == [E.Say("living", cfg.message("welcome", seconds_left=120))]
    assert [t.before for t in cfg.spoken("entry_warning").before] == [60, 30]
    assert cfg.fixed_messages()["entry_warning.60"] == "One minute left before the siren."
    assert cfg.fixed_messages()["entry_warning.30"] == "Thirty seconds left before the siren."
    # the welcome says the entry delay of the configuration, not a fixed time
    assert cfg.fixed_messages()["welcome"] == f"Hello, the alarm is on. You have {cfg.alarm.entry} seconds to turn it off."
    assert cfg.message("visit_start") == "Visit started."
    assert not cfg.spoken("armed").enabled and not cfg.spoken("night_armed").enabled  # new ones start off
    assert "armed" not in cfg.fixed_messages()
    # the visit's per-person and ending notifications start off (the spoken visit_ending stays on)
    assert not M.NOTIFY["visit_person"].enabled and not M.NOTIFY["visit_ending"].enabled and M.SPOKEN["visit_ending"].enabled


def test_a_message_turned_off_is_never_said():
    cfg = cfg_with(messages={"intrusion": {"enabled": False}, "lights_off": "Lights stay off."})
    assert cfg.say("intrusion", ["living", "bedroom"]) == []
    assert cfg.say("lights_off", ["living"]) == [E.Say("living", "Lights stay off.")]  # a bare text: its text


def test_speakers_and_volume():
    cfg = cfg_with(messages={"intrusion": {"speakers": ["bedroom"], "volume": 0.9}})
    assert cfg.say("intrusion", ["living", "bedroom"]) == [E.Say("bedroom", cfg.message("intrusion"), 0.9)]
    assert cfg.say("welcome", [""], seconds_left=120) == []  # no zone (no night zone): nothing


def test_entry_warnings_timed():
    cfg = cfg_with(messages={"entry_warning": {"before": [90, {"before": 20, "text": "Last call."}]}})
    eng = E.Engine(cfg)
    arm(eng)
    timers = [(c.name, c.seconds) for c in pending(eng, [MAIN], delay=120) if isinstance(c, E.StartTimer)]
    assert timers[-2:] == [(E.T_WARNING_PREFIX + "1", 30), (E.T_WARNING_PREFIX + "2", 100)]
    assert eng.timer_fired(E.T_WARNING_PREFIX + "1")[0] == E.Say("living", "90 seconds left before the siren.")
    assert eng.timer_fired(E.T_WARNING_PREFIX + "2")[0] == E.Say("living", "Last call.")
    off = E.Engine(cfg_with(messages={"entry_warning": {"enabled": False}}))
    arm(off)
    assert not any(isinstance(c, E.StartTimer) and c.name.startswith(E.T_WARNING_PREFIX)
                   for c in pending(off, [MAIN], delay=120))


def test_minutes_left():
    cfg = cfg_with(messages={"visit_ending": {"before": [300]}})
    t = cfg.spoken("visit_ending").before[0]
    assert cfg.timing_message("visit_ending", t, 300) == "The visit ends in 5 minutes."


# --------------------------------------------------------------------------- migration

def test_the_house_shape_migrates_without_a_change():
    """entry.warnings with texts of their own, two reworded messages: said exactly as before."""
    raw = copy.deepcopy(RAW)
    raw["language"] = "fr"
    raw["entry"]["warnings"] = [{"before": 65, "message": "Plus qu'une minute."},
                                {"before": 35, "message": "Trente secondes. Vous êtes filmé."}]
    raw["messages"] = {"intrusion": "Intrusion. Quittez les lieux.", "lights_off": "Les lumières restent éteintes."}
    migrated, changed = M.migrate(raw)
    assert changed and "warnings" not in migrated["entry"]
    assert migrated["messages"]["entry_warning"] == {"before": [{"before": 65, "text": "Plus qu'une minute."},
                                                                {"before": 35, "text": "Trente secondes. Vous êtes filmé."}]}
    assert migrated["messages"]["intrusion"] == "Intrusion. Quittez les lieux."  # a bare text stays bare
    assert raw["entry"]["warnings"]  # the input is left as it was
    for cfg in (E.parse_config(raw), E.parse_config(migrated)):  # the old shape still parses: the same
        eng = E.Engine(cfg)
        arm(eng)
        timers = [(c.name, c.seconds) for c in pending(eng, [MAIN], delay=120) if isinstance(c, E.StartTimer)]
        assert (E.T_WARNING_PREFIX + "1", 55) in timers and (E.T_WARNING_PREFIX + "2", 85) in timers
        assert eng.timer_fired(E.T_WARNING_PREFIX + "2")[0] == E.Say("living", "Trente secondes. Vous êtes filmé.")
        assert cfg.say("intrusion", ["living"]) == [E.Say("living", "Intrusion. Quittez les lieux.")]
    assert M.migrate(migrated) == (migrated, False)  # once is enough


def test_no_warnings_stays_none():
    raw = copy.deepcopy(RAW)
    raw["entry"]["warnings"] = []
    assert M.migrate(raw)[0]["messages"] == {"entry_warning": {"enabled": False}}
    eng = E.Engine(E.parse_config(raw))
    arm(eng)
    assert not any(isinstance(c, E.StartTimer) and c.name.startswith(E.T_WARNING_PREFIX)
                   for c in pending(eng, [MAIN], delay=120))


def test_old_default_texts_migrate():
    raw = copy.deepcopy(RAW)
    raw["messages"] = {"last60": "A minute."}
    migrated, _ = M.migrate(raw)
    assert migrated["messages"] == {"entry_warning": {"before": [{"before": 60, "text": "A minute."}, 30]}}
    cfg = E.parse_config(raw)
    texts = [cfg.timing_message("entry_warning", t, t.before) for t in cfg.spoken("entry_warning").before]
    assert texts == ["A minute.", "Thirty seconds left before the siren."]


# --------------------------------------------------------------------------- notifications

def test_notification_settings():
    cfg = cfg_with(notifications={
        "summary": {"enabled": False},
        "changes_seen": {"level": "low", "targets": ["notify.mobile_app_other"]},
        "bypassed": {"title": "Open: {labels}", "message": "Careful."},
    })
    s, d = cfg.notifications, cfg.notify.targets
    assert M.apply_notify(s, d, "summary", "t", "m", {}, {}) is None
    out = M.apply_notify(s, d, "changes_seen", "t", "m", {"level": "alarm", "tag": "x"}, {})
    assert out.data == {"level": "low", "tag": "x"} and out.targets == ("notify.mobile_app_other",)
    out = M.apply_notify(s, d, "bypassed", "t", "m", {}, {"labels": "Back door"})
    assert (out.title, out.message, out.targets) == ("Open: Back door", "Careful.", d)
    out = M.apply_notify(s, d, "", "Test", "m", {"level": "info"}, {})  # a test's: as it is
    assert (out.title, out.targets) == ("Test", d)
    assert M.apply_notify(s, d, "bypassed", "t", "m", {}, {}).title == "Open: {labels}"  # a value missing: left
    assert M.all_targets(s, d) == (*d, "notify.mobile_app_other")


def test_every_kind_can_be_turned_off(monkeypatch):
    for kinds in (M.SPOKEN, M.NOTIFY):
        for k in kinds.values():
            assert not k.locked
            assert bool(k.before) <= k.timed
    c = cfg_with(messages={"welcome": {"enabled": False}, "night_door": {"enabled": False}},
                 notifications={"countdown": {"enabled": False}, "triggered": {"enabled": False}})
    assert c.say("welcome", ["living"]) == [] and not c.notifying("triggered")
    # the lock itself still works, should a kind need one
    monkeypatch.setitem(M.SPOKEN, "welcome", replace(M.SPOKEN["welcome"], locked=True))
    monkeypatch.setitem(M.NOTIFY, "triggered", replace(M.NOTIFY["triggered"], locked=True))
    with pytest.raises(E.ConfigError, match="messages.welcome.enabled: this message can't be turned off"):
        cfg_with(messages={"welcome": {"enabled": False}})
    with pytest.raises(E.ConfigError, match="notifications.triggered.enabled: this notification can't"):
        cfg_with(notifications={"triggered": {"enabled": False}})


def _kinds_in(path: Path) -> list[tuple[int, str]]:
    """The kinds given to Notify(…) (4th argument) and _notify(…) (4th) in a module: literal, f-string with
    {kind} expanded to camera/siren, or a conditional of literals."""
    out = []

    def values(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return [node.value]
        if isinstance(node, ast.IfExp):
            return values(node.body) + values(node.orelse)
        if isinstance(node, ast.JoinedStr):
            text = "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
            return [text.format(k) for k in ("camera", "siren")]
        return ["*"]  # passed along (n.kind): checked where it is built

    for node in ast.walk(ast.parse(path.read_text())):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        if name not in ("Notify", "_notify"):
            continue
        if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "":
            continue  # clearing a tag
        kind = node.args[3] if len(node.args) > 3 else next((k.value for k in node.keywords if k.arg == "kind"), None)
        out += [(node.lineno, v) for v in (values(kind) if kind is not None else [""])]
    return out


@pytest.mark.parametrize("module", ["core/engine.py", "journal.py", "cloud.py", "alarm_control_panel.py",
                                    "whatsapp.py", "incident.py", "vigie.py"])
def test_every_notification_has_a_kind_of_the_catalogue(module):
    # the ones left without a kind are tests and rehearsals (always sent as they are)
    allowed_without = {"vigie.py": 2, "whatsapp.py": 1, "cloud.py": 2, "incident.py": 1}
    found = _kinds_in(VIGIE / module)
    unknown = [(line, k) for line, k in found if k and k != "*" and k not in M.NOTIFY]
    assert not unknown, unknown
    missing = [line for line, k in found if not k]
    assert len(missing) <= allowed_without.get(module, 0), (module, missing)


# --------------------------------------------------------------------------- the new spoken messages

WINDOW = "binary_sensor.kitchen_window"


def says(cmds):
    return [(c.speaker, c.text) for c in cmds if isinstance(c, E.Say)]


def test_arming_messages():
    eng = E.Engine(cfg_with(messages={"arming": {"before": [30]}, "armed": {"enabled": True}}))
    eng.contacts_on = {WINDOW}
    out = eng.arm(E.ARMED_AWAY)
    assert says(out) == [("living", "Alarm arming: 90 seconds to leave."),
                         ("living", "Warning: Kitchen window open. It will be ignored until the alarm is turned off.")]
    assert E.StartTimer(E.T_ARMING_PREFIX + "1", 60) in out
    assert says(eng.timer_fired(E.T_ARMING_PREFIX + "1")) == [("living", "Alarm arming: 30 seconds to leave.")]
    out = eng.timer_fired(E.T_EXIT)
    assert ("living", "Alarm on.") in says(out)
    assert E.CancelTimer(E.T_ARMING_PREFIX + "1") in out
    assert eng.timer_fired(E.T_ARMING_PREFIX + "1") == []  # armed: too late


def test_new_messages_off_by_default_stay_quiet():
    eng = E.Engine(E.parse_config(RAW))
    eng.arm(E.ARMED_AWAY)
    assert not any(t == "Alarm on." for _, t in says(eng.timer_fired(E.T_EXIT)))
    eng = E.Engine(E.parse_config(RAW))
    assert not any("Night alarm" in t for _, t in says(eng.arm(E.ARMED_NIGHT)))


def test_night_arming_says_what_is_open_in_the_night_zone():
    eng = E.Engine(cfg_with(messages={"night_armed": {"enabled": True}}))
    eng.contacts_on = {WINDOW}
    assert says(eng.arm(E.ARMED_NIGHT)) == [
        ("bedroom", "Warning: Kitchen window open. It will be ignored until the alarm is turned off."),
        ("bedroom", "Night alarm on.")]


def test_arming_message_turned_off():
    eng = E.Engine(cfg_with(messages={"arming": {"enabled": False, "before": [30]}}))
    out = eng.arm(E.ARMED_AWAY)
    assert says(out) == [] and not any(isinstance(c, E.StartTimer) and c.name.startswith(E.T_ARMING_PREFIX) for c in out)


def test_tamper_message_during_the_alarm():
    from test_engine import RAW2, trigger
    eng = E.Engine(E.parse_config(RAW2))
    trigger(eng)
    eng.monitored, eng.cam_up = {"living"}, {"living": False}
    out = eng._gone("camera", "living")
    assert says(out) == [("living", "Tampering detected and reported."), ("bedroom", "Tampering detected and reported.")]


def test_timings_due():
    t = (M.Timing(600), M.Timing(300), M.Timing(120))
    assert [(i, w) for i, _, w in M.timings_due(t, 400)] == [(2, 100), (3, 280)]
    assert [(i, w) for i, _, w in M.timings_due(t, 1200, done={600, 300})] == [(3, 1080)]  # extended: not again


# --------------------------------------------------------------------------- the new notifications

def test_armed_notification_only_when_turned_on():
    eng = E.Engine(E.parse_config(RAW))
    assert not any(isinstance(c, E.Notify) and c.kind == "armed" for c in arm(eng))
    eng = E.Engine(cfg_with(notifications={"armed": {"enabled": True}}))
    eng.contacts_on = {WINDOW}
    eng.arm(E.ARMED_AWAY)
    n = next(c for c in eng.timer_fired(E.T_EXIT) if isinstance(c, E.Notify) and c.kind == "armed")
    assert n.message == "Bypassed sensors: Kitchen window." and n.data["level"] == "low"


def test_armed_quiet():
    from vigie_core.notify import armed_quiet
    t = E.parse_config(RAW).t
    assert armed_quiet(t, True, False, False) is None
    n = armed_quiet(t, False, True, False)
    assert n.kind == "armed_quiet" and n.fields["why"] == "sounds off, silent alarm"
    assert armed_quiet(t, True, True, True).fields["why"] == "a visit going on"  # a visit is silent too: said once


def test_incident_over():
    from vigie_core.notify import incident_over
    t = E.parse_config(RAW).t
    n = incident_over(t, {"id": "x", "minutes": 30, "zones": ["living"]}, {"living": "Living room"},
                      {"likelihood": 0.8}, "likely burglary", "https://drive.google.com/drive/folders/abc")
    assert n.title == "✅ Alarm over — likely burglary"
    assert n.message == "Back to armed after 30 min. Person seen: Living room. Pictures on Drive."
    assert n.data["url"].endswith("/abc") and n.kind == "incident_over"
    n = incident_over(t, {"id": "x", "minutes": 30, "zones": []}, {}, None, "", "")
    assert n.title == "✅ Alarm over" and n.data["url"] == "/vigie_alarm" and "none" in n.message


def test_trigger_time_over_keeps_what_the_incident_saw():
    from test_engine import RAW2, trigger
    eng = E.Engine(E.parse_config(RAW2))
    trigger(eng)
    eng.human_seen(["living"])
    incident = eng.incident
    eng.alarm_changed(E.TRIGGERED, E.ARMED_AWAY, {"arm_mode": E.ARMED_AWAY})
    assert eng.last_incident["id"] == incident and eng.last_incident["zones"] == ["living"]


# --------------------------------------------------------------------------- the notification buttons

def test_alarm_buttons():
    from test_engine import RAW2
    raw = copy.deepcopy(RAW2)
    raw["whatsapp"] = {"url": "http://waha:3000", "api_key": "K", "webhook_id": "hook", "hmac_key": "s", "alert_chats": ["120363000000000001@g.us"]}
    eng = E.Engine(E.parse_config(raw))
    arm(eng)
    pending(eng, [MAIN])
    out = eng.trigger("Front door")
    n = next(c for c in out if isinstance(c, E.Notify) and c.kind == "triggered")
    assert [a["action"] for a in n.data["actions"]] == [E.ACTION_FALSE_ALARM, E.ACTION_SILENCE, E.ACTION_TELL_GROUPS]
    told = eng.notification_action(E.ACTION_TELL_GROUPS)
    assert told[0] == E.CancelTimer(E.T_GROUP_START) and isinstance(told[1], E.GroupPost)
    assert eng.notification_action(E.ACTION_TELL_GROUPS) == [E.CancelTimer(E.T_GROUP_START)]  # told once
    assert [a["action"] for a in eng.alarm_buttons()] == [E.ACTION_FALSE_ALARM, E.ACTION_SILENCE]
    assert eng.notification_action(E.ACTION_FALSE_ALARM) == [E.Disarm("notification")]


def test_an_old_alarm_button_never_disarms_an_armed_house():
    eng = E.Engine(E.parse_config(RAW))
    arm(eng)
    assert eng.notification_action(E.ACTION_FALSE_ALARM) == []
    assert eng.notification_action(E.ACTION_TELL_GROUPS) == []


def test_its_me_on_a_person_detected_during_the_countdown():
    from test_engine import RAW2
    eng = E.Engine(E.parse_config(RAW2))
    arm(eng)
    pending(eng, [MAIN])
    n = next(c for c in eng.person_result("living", "trusted", None, 1) if isinstance(c, E.Notify))
    assert n.data["actions"] == [{"action": E.ACTION_ITS_ME, "title": "It's me / a visitor"},
                                 {"action": E.ACTION_TRIGGER, "title": "Alarm now"}]


# --------------------------------------------------------------------------- the panel's catalogue

@pytest.mark.parametrize("kinds, groups", [(M.SPOKEN, M.SPOKEN_GROUPS), (M.NOTIFY, M.NOTIFY_GROUPS)])
def test_every_kind_is_in_one_group(kinds, groups):
    listed = [k for _, keys in groups for k in keys]
    assert sorted(listed) == sorted(kinds) and len(listed) == len(set(listed))


def test_spoken_kinds_name_their_default_speakers():
    assert {k.to for k in M.SPOKEN.values()} <= set(M.SPEAKERS_DEFAULT)
    for k in M.SPOKEN.values():  # the words (docs) and the panel's value agree
        assert ("night" in k.where) == (k.to in ("night", "entry_night", "all_night")), k.key
        assert ("every zone" in k.where) == (k.to in ("all", "all_night")), k.key


def test_no_door_is_pre_generated():
    assert "about to go off" in cfg_with().fixed_messages()["no_door"]  # said even with the internet cut


# ----------------------------------------------------------------------- the levels: one source, the catalogue

ROOT = Path(__file__).resolve().parents[2] / "custom_components" / "vigie_alarm"


def _sent():
    """(kind, its level: a string, None when not said, "?" when computed, where) of every notification in the code whose
    data is written in the call."""
    for path in [*ROOT.glob("*.py"), *(ROOT / "core").glob("*.py")]:
        for call in (n for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, ast.Call)):
            name = getattr(call.func, "attr", getattr(call.func, "id", ""))
            if name not in ("Notify", "_notify") or len(call.args) < 4 or not isinstance(call.args[3], ast.Constant):
                continue
            data, kind, level = call.args[2], call.args[3].value, None
            if isinstance(data, ast.Dict):
                for k, v in zip(data.keys, data.values):
                    if k is None:  # **data
                        level = "?"
                    elif isinstance(k, ast.Constant) and k.value == "level":
                        level = v.value if isinstance(v, ast.Constant) else "?"
            elif not isinstance(data, ast.Constant):
                level = "?"
            yield kind, level, f"{path.name}:{call.lineno}"


def test_notifications_are_sent_at_the_level_the_settings_show():
    sent = [x for x in _sent() if x[0] in M.NOTIFY]
    assert len(sent) > 30
    for kind, level, where in sent:
        if kind in M.VARYING:
            assert level is not None, f"{where}: {kind} varies, its level must be said"
        else:
            assert level in (None, "?", M.NOTIFY[kind].level), f"{where}: {kind} sent at {level}"


def test_a_notification_without_a_level_takes_its_kinds():
    s, d = E.parse_config(RAW).notifications, ("notify.a",)
    assert M.apply_notify(s, d, "internet_lost", "t", "m", {"tag": "x"}, {}).data["level"] == "important"
    assert M.apply_notify(s, d, "disarmed", "t", "m", {"level": "info"}, {}).data["level"] == "info"


def test_the_docs_show_the_catalogues_levels():
    text = (ROOT / "docs" / "configuration.md").read_text().split("\n### Notifications\n")[1]
    rows = dict(re.findall(r"^\| `(\w+)` \|.*\| (alarm|important|info|low) \|", text, re.M))
    assert rows == {k: n.level for k, n in M.NOTIFY.items()}
