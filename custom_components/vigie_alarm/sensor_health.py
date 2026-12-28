"""Vigie runtime: the sensors' health (core/sensor_health.py): it finds each sensor's battery, tamper switch and last_seen
on its device, follows them, and hands a contact's tamper switch to the engine.

The devices are looked at again every hour: a companion entity turned on in Home Assistant is then used. What a sensor
last said is in Vigie's Store (`sensor_life`), as is what the arming notification last told (`weak_told`)."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any, Callable, Optional

from homeassistant.core import Event, EventStateChangedData, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval

from .base import VigieBase
from .core import DISARMED, ARMING, ARMED_STATES
from .core.sensor_health import Companions, arming_note, find_companions, health_entities, problems

LOOK_EVERY = timedelta(hours=1)


class SensorHealthMixin(VigieBase):
    """Batteries, tamper switches, last signs of life. Mixed into Vigie (vigie.py)."""

    def _start_sensor_health(self) -> None:
        self.sensor_life.keep(health_entities(self.cfg))
        self._find_companions()
        self._unsubs.append(async_track_time_interval(self.hass, self._find_companions, LOOK_EVERY))

        @callback
        def _forget() -> None:
            if self._companions_unsub is not None:
                self._companions_unsub()
                self._companions_unsub = None

        self._unsubs.append(_forget)

    @callback
    def _find_companions(self, _now: Any = None) -> None:
        found = {e: comp for e in health_entities(self.cfg) if (comp := self._companions_of(e)).entities() or self._own_last_seen(e) is not None}
        if found == self.companions and self._companions_unsub is not None:
            return
        self.companions = found
        if self._companions_unsub is not None:
            self._companions_unsub()
        owners: dict[str, list[str]] = {}
        for sensor, comp in found.items():
            for e in (sensor, *comp.entities()):
                owners.setdefault(e, []).append(sensor)
        self._health_owners = owners
        now = time.time()
        for sensor in found:
            self._note_sensor(sensor, now)
            self._case(sensor)
        self._companions_unsub = async_track_state_change_event(self.hass, list(owners), self._on_health)

    def _companions_of(self, entity: str) -> Companions:
        reg = er.async_get(self.hass)
        entry = reg.async_get(entity)
        if entry is None or entry.device_id is None:
            return Companions()
        return find_companions(entity, [{"entity": e.entity_id, "device_class": e.device_class or e.original_device_class}
                                        for e in er.async_entries_for_device(reg, entry.device_id)])  # the disabled ones left out

    def _state_of(self, entity: str) -> Optional[str]:
        st = self.hass.states.get(entity)
        return st.state if st is not None else None

    def _own_last_seen(self, entity: str) -> Any:
        st = self.hass.states.get(entity)
        return st.attributes.get("last_seen") if st is not None else None

    def _note_sensor(self, sensor: str, now: float) -> None:
        if self.sensor_life.note(sensor, {e: self._state_of(e) for e in (sensor, *self.companions[sensor].values)}, now):
            self._save()

    @callback
    def _on_health(self, event: Event[EventStateChangedData]) -> None:
        entity = event.data["entity_id"]
        for sensor in self._health_owners.get(entity, ()):
            self._note_sensor(sensor, time.time())
            if entity == self.companions[sensor].tamper:
                self._case(sensor)

    def _case(self, sensor: str) -> None:
        """A contact's tamper switch, to the engine."""
        tamper = self.companions[sensor].tamper
        state = self._state_of(tamper) if tamper else None
        if state in ("on", "off") and sensor in self.cfg.contact_rooms:
            self._run(self.engine.contact_case(sensor, state == "on"))

    def sensor_looks(self) -> dict[str, dict]:
        """sensor -> its health now (core.sensor_health.SensorLife.look), those with something to tell."""
        out = {}
        for sensor, comp in self.companions.items():
            look = self.sensor_life.look(sensor, comp, self._state_of, self._own_last_seen(sensor))
            if any(look[k] is not None for k in ("battery", "low", "case_open", "last_seen")):
                out[sensor] = look
        return out

    def _sensor_name(self, entity: str) -> str:
        st = self.hass.states.get(entity)
        return health_entities(self.cfg).get(entity) or (st.attributes.get("friendly_name") if st else None) or entity

    def sensors_at_arming(self, old: Optional[str], new: str) -> None:
        """The house has just been armed: the sensors to look at are told (core.sensor_health.arming_note)."""
        if self.drill is not None or new not in ARMED_STATES or old not in (DISARMED, ARMING):
            return
        now = time.time()
        name: Callable[[str], str] = self._sensor_name
        note, self.weak_told = arming_note(self.cfg, problems(self.cfg, self.sensor_looks(), now), name, self.weak_told, now)
        if note is not None:
            self._spawn(self._notify(note.title, note.message, note.data, note.kind, note.fields), "notification")
