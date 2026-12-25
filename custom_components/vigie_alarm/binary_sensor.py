"""Vigie binary sensors.

- binary_sensor.vigie_presence_<room>: a 2 s pulse when the person check confirms a human.
  The engine counts the presence itself (away / vacation); the pulse is for the history.
- binary_sensor.vigie_sirens: the full alarm sirens should be on (even while muted).
- binary_sensor.vigie_garden_watch: the garden watch is running.
- binary_sensor.vigie_camera_<room>_unreachable: a monitored camera stopped answering pings.
- binary_sensor.vigie_siren_<key>_unreachable: a monitored NEO siren unavailable (Zigbee2MQTT availability).
- binary_sensor.vigie_silent_alarm: the silent alarm is on (visitor mode included); attributes `until` (ISO, or
  None: no end) and `visitor`.
  The keypad card (cards/vigie-alarm-cards.js) shows it.
- binary_sensor.vigie_lockdown: the house must not respond (an away or vacation alarm going off, not silent; a
  rehearsal counts): users' automations (wall buttons, scenes) gate on it. core/events.is_lockdown.
- binary_sensor.vigie_hazard_<key>: a detector of this hazard (fire, leak, the house's own) is on; attributes `labels`
  (their names), `warning` (nobody has seen it yet) and `name`.
- binary_sensor.vigie_problem: something Vigie depends on is failing now; attribute `issues`.
"""

from __future__ import annotations

import time

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .const import DOMAIN
from .core.const import PRESENCE_PREFIX
from .util import VigieEntity, iso

PULSE_SECONDS = 2


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    vigie = hass.data[DOMAIN]
    t = vigie.cfg.t
    presence = [PresenceSensor(room, t("entities.presence", zone=room)) for room, cam in vigie.cfg.cameras.items()
                if vigie.cfg.checked(room) and room != vigie.cfg.garden.zone]
    vigie.presence = {e.room: e for e in presence}
    others: list[BinarySensorEntity] = [
        EngineSensor(vigie, "vigie_sirens", t("entities.sirens"), "mdi:alarm-light",
                     BinarySensorDeviceClass.SOUND, lambda e: e.sirens_on),
        EngineSensor(vigie, "vigie_garden_watch", t("entities.garden_watch"), "mdi:tree",
                     BinarySensorDeviceClass.OCCUPANCY, lambda e: e.garden_first is not None),
    ]
    for room in vigie.cfg.cameras:
        if room in vigie.engine.watched:
            others.append(EngineSensor(vigie, f"vigie_camera_{room}_unreachable", t("entities.camera_lost", zone=room),
                                       "mdi:cctv-off", BinarySensorDeviceClass.PROBLEM,
                                       lambda e, r=room: r in e.lost))
    for key in vigie.cfg.sirens:
        others.append(EngineSensor(vigie, f"vigie_siren_{key}_unreachable", t("entities.siren_lost", key=key),
                                   "mdi:bell-off-outline", BinarySensorDeviceClass.PROBLEM,
                                   lambda e, k=key: k in e.sirens_lost))
    others.append(ContactsOpenSensor(vigie))
    others.append(SilentSensor(vigie))
    others.append(LockdownSensor(vigie))
    others.append(ProblemSensor(vigie))
    used = {d.hazard for d in vigie.cfg.detectors().values()}
    others += [HazardSensor(vigie, k) for k in vigie.cfg.hazards if k in used]
    async_add_entities([*presence, *others])


class PresenceSensor(BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.OCCUPANCY
    _attr_should_poll = False

    def __init__(self, room: str, name: str) -> None:
        self.room = room
        self._attr_name = name
        self._attr_unique_id = f"vigie_presence_{room}"
        self.entity_id = PRESENCE_PREFIX + room  # never from the name's language
        self._attr_is_on = False
        self._unsub = None

    @callback
    def pulse(self) -> None:
        if self._unsub:
            self._unsub()
        self._attr_is_on = True
        self.async_write_ha_state()
        self._unsub = async_call_later(self.hass, PULSE_SECONDS, self._off)

    @callback
    def _off(self, _now) -> None:
        self._unsub = None
        self._attr_is_on = False
        self.async_write_ha_state()


class EngineSensor(VigieEntity, BinarySensorEntity):
    """A boolean read from the engine, refreshed on every Vigie update."""

    def __init__(self, vigie, uid: str, name: str, icon: str, device_class, getter) -> None:
        super().__init__(vigie)
        self._getter = getter
        self._attr_unique_id = uid
        self.entity_id = f"binary_sensor.{uid}"  # whatever the name's language
        self._attr_name = name
        self._attr_icon = icon
        self._attr_device_class = device_class

    def _read(self) -> None:
        self._attr_is_on = bool(self._getter(self._vigie.engine))


class HazardSensor(VigieEntity, BinarySensorEntity):
    """A hazard's detectors (core/hazards.py): one of them is on."""

    def __init__(self, vigie, key: str) -> None:
        super().__init__(vigie)
        self._key = key
        self._name = vigie.cfg.hazards[key].name
        self._attr_unique_id = f"vigie_hazard_{key}"
        self.entity_id = f"binary_sensor.vigie_hazard_{key}"
        self._attr_name = vigie.cfg.t("hazards.entity", hazard=self._name)
        self._attr_device_class = {"fire": BinarySensorDeviceClass.SMOKE, "leak": BinarySensorDeviceClass.MOISTURE}.get(
            key, BinarySensorDeviceClass.SAFETY)

    def _read(self) -> None:
        h = self._vigie.hazards
        self._attr_is_on = h.on(self._key)
        self._attr_extra_state_attributes = {
            "name": self._name, "warning": self._key in h.warning(),
            "labels": [d.name for e, d in h.detectors.items() if d.hazard == self._key and h.known.get(e) == "on"]}


class ContactsOpenSensor(VigieEntity, BinarySensorEntity):
    """At least one of the alarm's door / window contacts (the configuration's `contacts`) is open. Attributes:
    `open` (their entity IDs) and `labels` (their names): the dashboard's "close it first" warning; `zones`:
    every zone with contacts, in the configuration's order, `{key, name, icon, contacts: [{entity, name, main}]}`, so
    the dashboard cards (www/vigie-alarm-cards.js) need no list of their own and work for non-admin users."""

    _attr_unique_id = "vigie_contacts_open"
    _attr_icon = "mdi:door-open"
    _attr_device_class = BinarySensorDeviceClass.OPENING

    def __init__(self, vigie) -> None:
        super().__init__(vigie)
        self.entity_id = "binary_sensor.vigie_contacts_open"
        self._attr_name = vigie.cfg.t("entities.contacts_open")

    def _read(self) -> None:
        e, cfg = self._vigie.engine, self._vigie.cfg
        opened = sorted(x for x in e.contacts_on if x in cfg.main_doors or x in cfg.other_contacts)
        self._attr_is_on = bool(opened)
        self._attr_extra_state_attributes = {"open": opened, "labels": [cfg.label(x) for x in opened],
                                             "zones": self._zones}

    @property
    def _zones(self) -> list[dict]:
        cfg = self._vigie.cfg
        return [{"key": z.key, "name": z.name, "icon": f"mdi:{z.icon}" if z.icon else "",
                 "contacts": [{"entity": c, "name": cfg.label(c), "main": c in cfg.main_doors} for c in z.contacts]}
                for z in cfg.zones.values() if z.contacts]


class SilentSensor(VigieEntity, BinarySensorEntity):
    """Silent alarm (Vigie's Store, not the engine), with its end and whether it is visitor mode."""

    _attr_unique_id = "vigie_silent_alarm"
    _attr_icon = "mdi:incognito"

    def __init__(self, vigie) -> None:
        super().__init__(vigie)
        self.entity_id = "binary_sensor.vigie_silent_alarm"
        self._attr_name = vigie.cfg.t("entities.silent")

    def _read(self) -> None:
        self._attr_is_on = bool(self._vigie.quiet.silent)
        self._attr_extra_state_attributes = {"until": iso(self._vigie.quiet.until),
                                             "visitor": bool(self._vigie.quiet.visit)}


class LockdownSensor(VigieEntity, BinarySensorEntity):
    """The house must not respond (core/events.is_lockdown), with when it started."""

    _attr_unique_id = "vigie_lockdown"
    _attr_icon = "mdi:home-lock"

    def __init__(self, vigie) -> None:
        super().__init__(vigie)
        self.entity_id = "binary_sensor.vigie_lockdown"
        self._attr_name = vigie.cfg.t("entities.lockdown")
        self._since: float | None = None

    def _read(self) -> None:
        on = bool(self._vigie.lockdown)
        if on and self._since is None:
            self._since = time.time()
        elif not on:
            self._since = None
        self._attr_is_on = on
        self._attr_extra_state_attributes = {"since": iso(self._since)}


class ProblemSensor(VigieEntity, BinarySensorEntity):
    """What Vigie depends on and is failing now: watched cameras or sirens lost, the internet lost while armed,
    WhatsApp's session down. `issues`: camera_lost:<zone>, siren_lost:<key>, internet, whatsapp,
    frigate (its images), blind:<zone> (no live image from anywhere), fallback:<zone> (its usual image fails)."""

    _attr_unique_id = "vigie_problem"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, vigie) -> None:
        super().__init__(vigie)
        self.entity_id = "binary_sensor.vigie_problem"
        self._attr_name = vigie.cfg.t("entities.problem")

    def _read(self) -> None:
        v, e = self._vigie, self._vigie.engine
        issues = [f"camera_lost:{r}" for r in sorted(e.lost)] + [f"siren_lost:{k}" for k in sorted(e.sirens_lost)]
        issues += [f"contact_lost:{c}" for c in sorted(e.contacts_lost)]
        issues += [f"detector_lost:{x}" for x in sorted(v.hazards.lost)]
        if e.internet_reported:
            issues.append("internet")
        if v.cfg.whatsapp.enabled and v.wa_stats.get("ok") is False:
            issues.append("whatsapp")
        issues += v.source_issues()
        self._attr_is_on = bool(issues)
        self._attr_extra_state_attributes = {"issues": issues}
