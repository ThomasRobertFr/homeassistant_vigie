"""States, timer names, notification tags and siren groups shared by the core modules."""

DISARMED = "disarmed"
ARMING = "arming"
PENDING = "pending"
TRIGGERED = "triggered"
ARMED_AWAY = "armed_away"
ARMED_HOME = "armed_home"
ARMED_NIGHT = "armed_night"
ARMED_VACATION = "armed_vacation"
ARMED_STATES = (ARMED_AWAY, ARMED_HOME, ARMED_NIGHT, ARMED_VACATION, "armed_custom_bypass")  # the last: the panel's visit
AWAY_MODES = (ARMED_AWAY, ARMED_VACATION)
NIGHT_MODES = (ARMED_NIGHT, ARMED_HOME)  # someone is home: asleep, or awake (Engine._awake)

# Timer names
T_WARNING_PREFIX = "entry_warning_"  # + n: messages.entry_warning.before[n - 1], before the end of an away countdown
T_ARMING_PREFIX = "arming_warning_"  # + n: messages.arming.before[n - 1], said before the end of the exit delay
T_TICK = "triggered_tick"  # every 30 s while the alarm goes off: the sirens' sustain
T_SIRENS = "sirens_again"  # the sirens switched on again before they stop by themselves (Config.siren_refresh)
T_RECHECK_PREFIX = "person_recheck_"  # + zone: a detection made during person_check.lock, checked when it ends
T_CHECK = "triggered_check"  # the camera check rounds (triggered.check_backoff)
T_MESSAGE = "triggered_message"  # intrusion message
T_NIGHT_STOP = "night_sirens_stop"
UNKNOWN_STATES = ("unknown", "unavailable")
T_GARDEN = "garden_check"
T_HELD_PREFIX = "sensor_held_"  # + sensor: still on after its rule's on_for (core/offline.py)
T_INTERNET = "internet_lost"
T_OFFLINE = "offline"  # no link reaches the internet since internet.lost_after
T_LEAVE = "person_left"
T_CONTACTS_LOST = "contacts_lost"  # contacts unavailable for tamper.lost_after while armed
T_GARDEN_WARN = "garden_warning"  # the garden message, repeated while someone is there
T_GROUP_START = "whatsapp_group_start"  # the alert groups are told, start_after s after the trigger
T_SUMMARY = "incident_summary"  # Gemini summary of the incident, while the alarm goes off (not the countdown)
# The alarm's own delays: one runs at a time, its end is Engine.deadline
T_EXIT = "alarm_exit"  # arming -> armed
T_ENTRY = "alarm_entry"  # pending -> triggered
T_TRIGGER_END = "alarm_trigger_end"  # triggered -> back to the armed mode
ARM_MODES = (ARMED_AWAY, ARMED_HOME, ARMED_NIGHT, ARMED_VACATION)  # the modes Vigie arms in
VIGIE_ALARM = "alarm_control_panel.vigie"  # Vigie's alarm entity
PRESENCE_PREFIX = "binary_sensor.vigie_presence_"  # + zone key: a confirmed presence, an alarm sensor when away
GARDEN_SPEAKER = "@garden"  # message target: the garden zone's speaker sirens (garden.warning_volume); not a zone (no zone key has a @), so no intrusion message outdoors
COUNTDOWN_TAG = "alarme_compte_a_rebours"
ACTION_DISARM = "ALARM_DISARM"
ACTION_ARM_AWAY = "ALARM_ARM_AWAY"
ACTION_VISIT_ALARM = "VIGIE_VISIT_ALARM"  # "Pas prévu → alarme" on the visit's start notification
ACTION_FALSE_ALARM = "VIGIE_FALSE_ALARM"  # the alarm's notifications: disarm, only while it counts down or goes off
ACTION_TELL_GROUPS = "VIGIE_TELL_GROUPS"  # the alarm's notifications: the alert groups told now (not start_after)
ACTION_TRIGGER = "VIGIE_TRIGGER"  # the countdown's notifications: the alarm now, without waiting for its end
ACTION_ITS_ME = "VIGIE_ITS_ME"  # a person detected during a countdown, and the alarm's notifications: it's a visitor, a visit starts
ACTION_HAZARD_SEEN = "VIGIE_HAZARD_SEEN"  # a hazard's notifications: seen, the voice and the sirens stop
ACTION_DURESS_ACK = "VIGIE_ON_IT_"  # + when it was asked for: a call for help's notification, "I'm on it"
HAZARD_PREFIX = "hazard_"  # a hazard's record: its capture folder (and Drive folder) hazard_<date>_<time>
T_HAZARD = "hazard_step"  # core/hazards.py's next step
T_DURESS = "guard_step"  # core/duress.py's next step
INCIDENT_PREFIX = "incident_"  # an incident's record: its capture folder (and Drive folder) incident_<date>_<time>
T_DETECTORS_LOST = "detectors_lost"  # a detector unavailable for hazards.LOST_AFTER
VISIT_PREFIX = "visit_"  # a visit's record: its capture folder (and Drive folder) visit_<date>_<time>
LOST_PREFIX = "camera_lost_"
SIREN_LOST_PREFIX = "siren_lost_"  # a siren unavailable in HA (e.g. Zigbee2MQTT availability)

# Siren groups
FULL_AWAY = "away"
FULL_NIGHT = "night"
