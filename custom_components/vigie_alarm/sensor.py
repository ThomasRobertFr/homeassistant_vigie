"""Vigie sensors.

- sensor.vigie_level: the deterrence level (0 quiet, 1 countdown, 2 garden, 3 alarm).
- sensor.vigie_burglary_likelihood: the last incident summary's burglary likelihood (%), while its incident runs;
  attributes `text`, `image`, `at`, `incident`.
"""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .util import VigieEntity, iso, media_url



async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    vigie = hass.data[DOMAIN]
    async_add_entities([LevelSensor(vigie), LikelihoodSensor(vigie)])


class LevelSensor(VigieEntity, SensorEntity):
    _attr_unique_id = "vigie_level"
    _attr_icon = "mdi:shield-alert-outline"

    def __init__(self, vigie) -> None:
        super().__init__(vigie)
        self.entity_id = "sensor.vigie_level"
        self._attr_name = vigie.cfg.t("entities.level")

    def _read(self) -> None:
        self._attr_native_value = self._vigie.engine.level()
        snap = self._vigie.engine.snapshot()
        self._attr_extra_state_attributes = {
            "label": self._vigie.cfg.t(f"entities.level_{snap['level']}"),
            "incident": snap["incident"],
            "sirens_on": snap["sirens_on"],
            "sustain_until": iso(snap["sustain_until"]),
            "garden_level": snap["garden"]["level"],
            "cameras_lost": snap["lost"],
            "sirens_lost": snap["sirens_lost"],
            "internet_up": snap["internet_up"],
            "online": snap["online"],
            "sounds_on": self._vigie.sounds_on,
            "test_mode": self._vigie.test_mode.on,
        }


class LikelihoodSensor(VigieEntity, SensorEntity):
    _attr_unique_id = "vigie_burglary_likelihood"
    _attr_icon = "mdi:robber"
    _attr_native_unit_of_measurement = "%"

    def __init__(self, vigie) -> None:
        super().__init__(vigie)
        self.entity_id = "sensor.vigie_burglary_likelihood"
        self._attr_name = vigie.cfg.t("entities.likelihood")

    def _read(self) -> None:
        v = self._vigie
        last = v.last_summary or {}
        running = bool(last) and v.engine.capture is not None and last.get("incident") == v.engine.capture
        self._attr_native_value = round(float(last["likelihood"]) * 100) if running else None
        self._attr_extra_state_attributes = (
            {"text": last.get("text"), "image": media_url(last.get("image") or ""), "at": iso(last.get("t")),
             "incident": last.get("incident")} if running else {})
