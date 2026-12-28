"""Vigie switches.

- switch.vigie_privacy: house privacy (Vigie's Store), on by default. On: each camera watches after its
  `privacy.watch_during` and is private the rest of the time (privacy.py). Off: every camera watches, so they keep
  capturing while someone is home. Visitor mode doesn't touch it.
- switch.vigie_<zone>_privacy: one per camera without a shutter, which Vigie keeps private itself (privacy.py):
  it stands for the shutter's switch (on: private: Vigie takes and shows no image, Frigate doesn't record it).
- switch.vigie_test_mode: test mode (core/test_mode.py), as the panel's switch; attribute `noise`.

Test mode quiets the alarm: like Vigie's services, only an admin user or an automation (no user) may switch it; a
non-admin user's call (a wall tablet's dashboard) is refused.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.const import EntityCategory
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .util import VigieEntity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    vigie = hass.data[DOMAIN]
    cams = [CameraPrivacySwitch(vigie, c.key, c.switch) for c in vigie.cfg.privacy if c.logical]
    async_add_entities([HousePrivacySwitch(vigie), TestModeSwitch(vigie), *cams])


class HousePrivacySwitch(VigieEntity, SwitchEntity):
    _attr_unique_id = "vigie_privacy"

    def __init__(self, vigie) -> None:
        super().__init__(vigie)
        self.entity_id = "switch.vigie_privacy"
        self._attr_name = vigie.cfg.t("entities.privacy")
        self._read()

    def _read(self) -> None:
        self._attr_is_on = bool(self._vigie.house_privacy)
        self._attr_icon = "mdi:eye-off" if self._attr_is_on else "mdi:eye"

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._vigie.set_house_privacy(True, "Home Assistant")

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._vigie.set_house_privacy(False, "Home Assistant")


class CameraPrivacySwitch(VigieEntity, SwitchEntity):
    """A camera without a shutter, kept private by Vigie: its privacy, as a shutter's switch would show it."""

    def __init__(self, vigie, room: str, entity_id: str) -> None:
        super().__init__(vigie)
        self._room = room
        self._attr_unique_id = entity_id.split(".", 1)[1]
        self.entity_id = entity_id  # whatever the name's language
        self._attr_name = vigie.cfg.t("entities.camera_privacy", zone=room)
        self._read()

    def _read(self) -> None:
        self._attr_is_on = self._room in self._vigie.private_rooms
        self._attr_icon = "mdi:eye-off" if self._attr_is_on else "mdi:eye"

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._vigie.set_logical_privacy(self._room, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._vigie.set_logical_privacy(self._room, False)


class TestModeSwitch(VigieEntity, SwitchEntity):
    """Weakens the alarm: refused to a non-admin user (automations have no user). A config entity, so no voice
    assistant exposes it by default ("turn on test mode" must not work from a speaker)."""

    _attr_unique_id = "vigie_test_mode"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, vigie) -> None:
        super().__init__(vigie)
        self.entity_id = "switch.vigie_test_mode"
        self._attr_name = vigie.cfg.t("entities.test_mode")

    def _read(self) -> None:
        self._attr_is_on = self._vigie.test_mode.on
        self._attr_icon = "mdi:test-tube" if self._attr_is_on else "mdi:test-tube-off"
        self._attr_extra_state_attributes = {"noise": self._vigie.test_mode.noise}

    async def _source(self) -> str:
        ctx = self._context
        if ctx is None or not ctx.user_id:
            return "Home Assistant"
        user = await self.hass.auth.async_get_user(ctx.user_id)
        if user is None or not user.is_admin:
            raise Unauthorized(context=ctx)
        return user.name or "Home Assistant"

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._vigie.set_test_mode(True, source=await self._source())

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._vigie.set_test_mode(False, source=await self._source())
