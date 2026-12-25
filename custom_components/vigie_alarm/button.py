"""Vigie's button: button.vigie_hazard_seen, "I've seen it": a fire's or a leak's voice and sirens stop, its recording
goes on. For anyone in the house, without a code (the dashboard cards show it). Only there with a detector."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    vigie = hass.data[DOMAIN]
    if vigie.cfg.detectors():
        async_add_entities([HazardSeenButton(vigie)])


class HazardSeenButton(ButtonEntity):
    _attr_unique_id = "vigie_hazard_seen"
    _attr_icon = "mdi:eye-check"
    _attr_should_poll = False

    def __init__(self, vigie) -> None:
        self._vigie = vigie
        self.entity_id = "button.vigie_hazard_seen"
        self._attr_name = vigie.cfg.t("hazards.entity_seen")

    async def async_press(self) -> None:
        user = await self.hass.auth.async_get_user(self._context.user_id) if self._context and self._context.user_id else None
        self._vigie.hazard_seen((user.name if user else None) or "")
