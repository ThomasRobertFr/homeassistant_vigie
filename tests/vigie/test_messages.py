"""The catalogue of spoken messages and notifications (core/messages.py): their settings, the migration of older
configurations, and every notification Vigie sends having a kind of the catalogue."""

import re
import ast
import copy
from pathlib import Path

import pytest

import vigie_core as E  # noqa: E402 - loaded by conftest.py
from vigie_core import document as D
from vigie_core import messages as M
from vigie_core.convert import RETURNS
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
    timers = [(c.name, c.seconds) for c in pending(eng, MAIN, delay=120) if isinstance(c, E.StartTimer)]
    assert timers[-2:] == [(E.T_WARNING_PREFIX + "1", 30), (E.T_WARNING_PREFIX + "2", 100)]
    assert eng.timer_fired(E.T_WARNING_PREFIX + "1")[0] == E.Say("living", "90 seconds left before the siren.")
    assert eng.timer_fired(E.T_WARNING_PREFIX + "2")[0] == E.Say("living", "Last call.")
    off = E.Engine(cfg_with(messages={"entry_warning": {"enabled": False}}))
    arm(off)
    assert not any(isinstance(c, E.StartTimer) and c.name.startswith(E.T_WARNING_PREFIX)
                   for c in pending(off, MAIN, delay=120))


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
    cfg = E.parse_config(migrated)
    eng = E.Engine(cfg)
    arm(eng)
    timers = [(c.name, c.seconds) for c in pending(eng, MAIN, delay=120) if isinstance(c, E.StartTimer)]
    assert (E.T_WARNING_PREFIX + "1", 55) in timers and (E.T_WARNING_PREFIX + "2", 85) in timers
    assert eng.timer_fired(E.T_WARNING_PREFIX + "2")[0] == E.Say("living", "Trente secondes. Vous êtes filmé.")
    assert cfg.say("intrusion", ["living"]) == [E.Say("living", "Intrusion. Quittez les lieux.")]
    assert M.migrate(migrated) == (migrated, False)  # once is enough


def test_no_warnings_stays_none():
    raw = copy.deepcopy(RAW)
    raw["entry"]["warnings"] = []
    assert M.migrate(raw)[0]["messages"] == {"entry_warning": {"enabled": False}}
    eng = E.Engine(E.parse_config(M.migrate(raw)[0]))
    arm(eng)
    assert not any(isinstance(c, E.StartTimer) and c.name.startswith(E.T_WARNING_PREFIX)
                   for c in pending(eng, MAIN, delay=120))


def test_old_default_texts_migrate():
    raw = copy.deepcopy(RAW)
    raw["messages"] = {"last60": "A minute."}
    migrated, _ = M.migrate(raw)
    assert migrated["messages"] == {"entry_warning": {"before": [{"before": 60, "text": "A minute."}, 30]}}
    cfg = E.parse_config(migrated)
    texts = [cfg.timing_message("entry_warning", t, t.before) for t in cfg.spoken("entry_warning").before]
    assert texts == ["A minute.", "Thirty seconds left before the siren."]


OLD_WARNINGS = [{"before": 65, "message": "Old, a minute."}, {"before": 35, "message": "Old, soon."}]
AS_NEW = [{"before": 65, "text": "Old, a minute."}, {"before": 35, "text": "Old, soon."}]


@pytest.mark.parametrize("new,old,out", [
    # the new key wins; the old one fills in what it doesn't say
    ({"before": [20]}, OLD_WARNINGS, {"before": [20]}),
    ({"before": []}, OLD_WARNINGS, {"before": []}),
    ({"volume": 0.4}, OLD_WARNINGS, {"volume": 0.4, "before": AS_NEW}),
    ({"enabled": False}, OLD_WARNINGS, {"enabled": False, "before": AS_NEW}),
    ("New.", OLD_WARNINGS, {"text": "New.", "before": [65, 35]}),  # its text, at the old times
    ({"text": "New."}, OLD_WARNINGS, {"text": "New.", "before": [65, 35]}),
    (None, OLD_WARNINGS, {"before": AS_NEW}),
    ({"!secret": "words"}, OLD_WARNINGS, {"text": {"!secret": "words"}, "before": [65, 35]}),
    # old: none said
    ({"before": [20]}, [], {"before": [20]}),
    ({"enabled": True}, [], {"enabled": True}),
    ({"volume": 0.4}, [], {"volume": 0.4, "enabled": False}),
])
def test_a_new_entry_warning_wins_over_the_old_keys(new, old, out):
    raw = {**copy.deepcopy(RAW), "messages": {"entry_warning": new}}
    raw["entry"]["warnings"] = old
    migrated, changed = M.migrate(raw)
    assert changed and migrated["messages"] == {"entry_warning": out} and "warnings" not in migrated["entry"]
    assert M.migrate(migrated) == (migrated, False)
    E.parse_config(D.resolve(migrated, lambda k: "Words."))


def test_a_new_entry_warning_wins_over_the_old_default_texts():
    for new, out in (({"before": [20]}, {"before": [20]}), ("New.", {"text": "New.", "before": [60, 30]}),
                     ({"volume": 0.4}, {"volume": 0.4, "before": [{"before": 60, "text": "A minute."}, 30]})):
        got, _ = M.migrate({"messages": {"last60": "A minute.", "entry_warning": new}})
        assert got == {"messages": {"entry_warning": out}}


def test_the_old_keys_a_new_one_replaces_are_named():
    privs = [{"drive": False, "auto": True}, {"normal_when": "away", "watch_during": ["night"]}, {"drive": False}, None]
    zones = {f"z{i}": {"camera": {"privacy": p}} for i, p in enumerate(privs)}
    raw = {"entry": {"warnings": OLD_WARNINGS}, "messages": {"last60": "A", "entry_warning": "New."}, "zones": zones}
    assert M.superseded(raw) == ["entry.warnings", "messages.last60", "zones.z0.camera.privacy.drive",
                                 "zones.z1.camera.privacy.normal_when"]
    for new in (None, {"volume": 0.4}, {"enabled": False}):  # all of the old one is kept
        assert M.superseded({"entry": {"warnings": OLD_WARNINGS}, "messages": {"entry_warning": new}}) == []
    assert M.superseded(M.migrate(raw)[0]) == [] and M.superseded({"zones": [1], "messages": "x"}) == M.superseded(None) == []


OLD = {"entry": {"warnings": OLD_WARNINGS}, "messages": {"last30": "Old, soon."}, "person_check": {"stuck_reset_after": 60},
       "sounds": {"alarm": {"speaker": {"loud": "/vigie_static/sounds/alarm_loud.wav", "quiet": "/local/q.wav"}}},
       "zones": {"a": {"camera": {"privacy": {"switch": "switch.a", "drive": False, "normal_when": "away"}}},
                 "b": {"camera": {"privacy": None}, "sensors": ["binary_sensor.x", {"entity": "binary_sensor.y", "stuck_reload": True}]}}}


def test_each_old_form_is_named_with_what_replaces_it():
    warnings = M.deprecated(OLD)
    replaced = {w.split(":")[0]: re.search("replaced by ([^ ]+)", w)[1].rstrip(".") for w in warnings if "replaced by" in w}
    assert replaced == {
        "entry.warnings": "messages.entry_warning", "messages.last30": "messages.entry_warning",
        "sounds.alarm.speaker.loud": "/vigie_alarm_static/sounds/…",
        "zones.a.camera.privacy.drive": "zones.a.camera.privacy.auto",
        "zones.a.camera.privacy.normal_when": "zones.a.camera.privacy.watch_during",
        "zones.b.camera.privacy": "zones.b.camera.privacy.watch_during"}
    assert all("next save" in w and "later major version" in w for w in warnings if "replaced by" in w)
    assert [w.split(":")[0] for w in warnings if "does nothing any more" in w] == ["person_check.stuck_reset_after", "zones.b.sensors[1].stuck_reload"]
    assert len(warnings) == 8 and "Old," not in str(warnings)
    # said once: nothing is left to say of the converted one, nor of one that isn't a configuration
    assert M.deprecated(M.migrate(OLD)[0]) == [] == M.deprecated(None) == M.deprecated({"zones": [1], "messages": "x", "entry": None})
    [w] = M.deprecated({"zones": {"a": {"camera": {"privacy": {"drive": False, "auto": True}}}}})
    assert "not used, as zones.a.camera.privacy.auto beside it says otherwise" in w and "replaced" not in w


def test_whatever_migrate_changes_is_named():
    """A conversion without its warning would be dropped one day without anyone told."""
    for part in ({k: v} for k, v in OLD.items()):
        assert M.migrate(part)[1] and M.deprecated(part), part
    assert M.migrate(OLD)[0]["sounds"]["alarm"]["speaker"] == {"loud": "/vigie_alarm_static/sounds/alarm_loud.wav", "quiet": "/local/q.wav"}
    assert E.SOUNDS_URL + "/" == M._SOUNDS


def test_an_old_value_keeps_its_meaning():
    for empty in (None, 0, ""):  # read as false
        got, _ = M.migrate({"zones": {"a": {"camera": {"privacy": {"switch": "switch.a", "drive": empty}}}}})
        assert got["zones"]["a"]["camera"]["privacy"] == {"switch": "switch.a", "auto": False}
    got, _ = M.migrate({"entry": {"warnings": [{"before": "60", "message": "A"}]}})  # 1.0.0 took it as a number
    assert got["messages"]["entry_warning"]["before"] == [{"before": 60, "text": "A"}]


def test_an_old_text_kept_as_a_secret_stays_a_reference():
    ref = {"!secret": "words"}
    got, _ = M.migrate({"entry": {"warnings": [{"before": 30, "message": ref}]}})
    assert got["messages"]["entry_warning"]["before"] == [{"before": 30, "text": ref}]
    got, _ = M.migrate({"messages": {"last60": ref}})
    assert got["messages"]["entry_warning"]["before"] == [{"before": 60, "text": ref}, 30]


@pytest.mark.parametrize("change,match", [
    ({"entry": {"warnings": [{"before": 30}]}}, r"entry.warnings\[0\].message"),
    ({"entry": {"warnings": {"before": 30}}}, "entry.warnings: a list"),
    ({"entry": {"warnings": OLD_WARNINGS}, "messages": {"entry_warning": 3}}, "messages.entry_warning: a text"),
    ({"entry": {"warnings": OLD_WARNINGS}, "messages": {"entry_warning": [1]}}, "messages.entry_warning: a text"),
])
def test_an_old_key_that_cant_be_converted_is_a_clear_refusal(change, match):
    with pytest.raises(E.ConfigError, match=match):
        D.current(change)


def test_current_converts_first_then_writes_the_short_forms_out():
    doc = {"notify": ["notify.a"], "zones": {"a": {"camera": {"privacy": None, "frigate": True}}, "b": {"camera": {"privacy": True}}}}
    out = D.current(doc)
    assert out["notify"] == {"targets": ["notify.a"]} and out["zones"]["b"] == {"camera": {}}
    assert out["zones"]["a"]["camera"]["frigate"] == {}
    assert "disarmed" in out["zones"]["a"]["camera"]["privacy"]["watch_during"]  # never private, still
    assert D.current(out) == out and doc["notify"] == ["notify.a"]


# --------------------------------------------------------------------------- notifications

def test_notification_settings():
    cfg = cfg_with(notifications={
        "summary": {"enabled": False},
        "changes_seen": {"level": "low", "targets": ["notify.mobile_app_other"]},
        "armed_problems": {"title": "To check: {problems}", "message": "Careful."},
    })
    s, d = cfg.notifications, cfg.notify.targets
    assert M.apply_notify(s, d, "summary", "t", "m", {}, {}) is None
    out = M.apply_notify(s, d, "changes_seen", "t", "m", {"level": "alarm", "tag": "x"}, {})
    assert out.data == {"level": "low", "tag": "x"} and out.targets == ("notify.mobile_app_other",)
    out = M.apply_notify(s, d, "armed_problems", "t", "m", {}, {"problems": "Back door"})
    assert (out.title, out.message, out.targets) == ("To check: Back door", "Careful.", d)
    out = M.apply_notify(s, d, "", "Test", "m", {"level": "info"}, {})  # a test's: as it is
    assert (out.title, out.targets) == ("Test", d)
    assert M.apply_notify(s, d, "armed_problems", "t", "m", {}, {}).title == "To check: {problems}"  # a value missing: left
    assert M.all_targets(s, d) == (*d, "notify.mobile_app_other")


def test_every_kind_can_be_turned_off():
    for kinds in (M.SPOKEN, M.NOTIFY):
        for k in kinds.values():
            assert bool(k.before) <= k.timed
    c = cfg_with(messages={"welcome": {"enabled": False}, "night_door": {"enabled": False}},
                 notifications={"countdown": {"enabled": False}, "triggered": {"enabled": False}})
    assert c.say("welcome", ["living"]) == [] and not c.notifying("triggered")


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
    unknown = [(line, k) for line, k in found if k and k != "*" and k not in M.NOTIFY and k not in RETURNS]  # a return follows its loss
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


def test_home_mode_speaks_in_the_entry_zone_without_the_night():
    eng = E.Engine(cfg_with(messages={"armed": {"enabled": True}, "night_armed": {"enabled": True}}))
    entry = eng.cfg.entry.zone
    eng.contacts_on = {WINDOW}
    assert says(eng.arm(E.ARMED_HOME)) == [
        (entry, "Warning: Kitchen window open. It will be ignored until the alarm is turned off."), (entry, "Alarm on.")]
    eng.contact_changed(WINDOW, "on", "off")
    out = eng.contact_changed(WINDOW, "off", "on")
    assert says(out) == [(entry, "Kitchen window open, the alarm is about to go off.")]
    assert says(eng.timer_fired(E.T_ENTRY)) == [(entry, "Intrusion: alarm triggered.")]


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
    assert says(out) == [(z, "You have been filmed. The pictures are already online.") for z in ("living", "bedroom")]


def test_timings_due():
    t = (M.Timing(600), M.Timing(300), M.Timing(120))
    assert [(i, w) for i, _, w in M.timings_due(t, 400)] == [(2, 100), (3, 280)]
    assert [(i, w) for i, _, w in M.timings_due(t, 1200, done={600, 300})] == [(3, 1080)]  # extended: not again


# --------------------------------------------------------------------------- the new notifications

def test_armed_notification_only_when_turned_on():
    eng = E.Engine(E.parse_config(RAW))
    assert not any(isinstance(c, E.Notify) and c.kind == "armed" for c in arm(eng))
    eng = E.Engine(cfg_with(notifications={"armed": {"enabled": True}, "armed_problems": {"enabled": False}}))
    eng.contacts_on = {WINDOW}
    eng.arm(E.ARMED_AWAY)
    n = next(c for c in eng.timer_fired(E.T_EXIT) if isinstance(c, E.Notify) and c.kind == "armed")
    assert n.message == "Bypassed sensors: Kitchen window." and n.data["level"] == "low"


def test_what_is_wrong_at_arming_is_one_notification():
    eng = E.Engine(cfg_with(notifications={"armed": {"enabled": True}}))
    eng.sensors_to_check = lambda: ["Sensors to check: Front door"]
    eng.contacts_on = {WINDOW}
    eng.contact_changed(MAIN, "off", "unavailable")
    eng.arm(E.ARMED_AWAY)
    n, = [c for c in eng.timer_fired(E.T_EXIT) if isinstance(c, E.Notify) and c.kind.startswith(("armed", "contacts"))]
    assert (n.kind, n.data["tag"], n.data["level"]) == ("armed_problems", "vigie_armed", "important")
    lines = n.message.split("\n")
    assert len(lines) == 3 and "Kitchen window" in lines[0] and "Front door" in lines[1] and lines[2].startswith("Sensors")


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
    from test_engine import RAW2, trigger, trigger_over
    eng = E.Engine(E.parse_config(RAW2))
    trigger(eng)
    eng.human_seen(["living"])
    incident = eng.incident
    trigger_over(eng)
    assert eng.last_incident["id"] == incident and eng.last_incident["zones"] == ["living"]


# --------------------------------------------------------------------------- the notification buttons

def test_alarm_buttons():
    from test_engine import RAW2
    raw = copy.deepcopy(RAW2)
    raw["whatsapp"] = {"url": "http://waha:3000", "api_key": "K", "webhook_id": "hook", "hmac_key": "s", "alert_chats": ["120363000000000001@g.us"]}
    eng = E.Engine(E.parse_config(raw))
    arm(eng)
    pending(eng, MAIN)
    out = eng.trigger("Front door")
    n = next(c for c in out if isinstance(c, E.Notify) and c.kind == "triggered")
    assert [a["action"] for a in n.data["actions"]] == [E.ACTION_FALSE_ALARM, E.ACTION_ITS_ME, E.ACTION_TELL_GROUPS]
    told = eng.notification_action(E.ACTION_TELL_GROUPS)
    assert told[0] == E.CancelTimer(E.T_GROUP_START) and isinstance(told[1], E.GroupPost)
    assert eng.notification_action(E.ACTION_TELL_GROUPS) == [E.CancelTimer(E.T_GROUP_START)]  # told once
    assert [a["action"] for a in eng.alarm_buttons()] == [E.ACTION_FALSE_ALARM, E.ACTION_ITS_ME]
    assert eng.notification_action(E.ACTION_FALSE_ALARM) == [E.Disarm("notification")]


def test_no_visitor_button_when_the_house_was_disarmed():
    """A visit would leave it armed (visit_can_start)."""
    from test_engine import RAW2
    from test_arming import run
    eng = E.Engine(E.parse_config(RAW2))
    eng.restore_alarm(None)
    run(eng, eng.trigger("Panic button", anytime=True))
    assert eng.unarmed_alarm and [a["action"] for a in eng.alarm_buttons()] == [E.ACTION_FALSE_ALARM]


def test_an_old_alarm_button_never_disarms_an_armed_house():
    eng = E.Engine(E.parse_config(RAW))
    arm(eng)
    assert eng.notification_action(E.ACTION_FALSE_ALARM) == []
    assert eng.notification_action(E.ACTION_TELL_GROUPS) == []


def test_its_me_on_a_person_detected_during_the_countdown():
    from test_engine import RAW2
    eng = E.Engine(E.parse_config(RAW2))
    arm(eng)
    pending(eng, MAIN)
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


@pytest.mark.parametrize("text", ["{seconds_left:d} s", "{seconds_left!r} s", "{seconds_left.real} s", "{seconds_left[0]} s",
                                  "{seconds_left:{seconds_left}} s"])
def test_a_spoken_placeholder_is_its_name_alone(text):
    for messages in ({"welcome": text}, {"welcome": {"enabled": False, "text": text}},
                     {"entry_warning": {"before": [{"before": 30, "text": text}]}}):
        with pytest.raises(E.ConfigError, match=r"a placeholder is its name alone, like \{seconds_left\}"):
            cfg_with(messages=messages)


def test_a_notification_may_format_its_placeholders():
    cfg_with(notifications={"summary": {"title": "{likelihood:.0%}"}})
    with pytest.raises(E.ConfigError, match="name alone, like {label}"):
        cfg_with(notifications={"summary": {"title": "{label.x}"}})
    with pytest.raises(E.ConfigError, match="name alone, like {until}"):  # said as is: no text to fall back on
        cfg_with(notifications={"visit_ending": {"before": [{"before": 30, "text": "{until:>9}"}]}})


def test_a_message_turned_off_has_a_sample_too():
    cfg = cfg_with(messages={"welcome": {"enabled": False, "text": "Hello, {seconds_left} s"}})
    assert cfg.sample_messages()["welcome"] == "Hello, 30 s"  # the Tests tab says it all the same
