"""event.vigie: Vigie's public events (core/events.py, bus.py) as an HA event entity, for the UI automation editor
("Vigie: event type is countdown") and the history. The same payload as the `vigie_alarm_event` bus event."""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, SIGNAL_EVENT
from .core import EVENT_TYPES


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([VigieEvent(hass.data[DOMAIN])])


class VigieEvent(EventEntity):
    _attr_unique_id = "vigie_event"
    _attr_should_poll = False
    _attr_icon = "mdi:shield-sync-outline"
    _attr_event_types = list(EVENT_TYPES)

    def __init__(self, vigie) -> None:
        self.entity_id = "event.vigie"
        self._attr_name = vigie.cfg.t("entities.event")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_EVENT, self._fired))

    @callback
    def _fired(self, etype: str, payload: dict) -> None:
        self._trigger_event(etype, {k: v for k, v in payload.items() if k != "type"})
        self.async_write_ha_state()
