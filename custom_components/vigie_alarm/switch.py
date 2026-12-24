"""Vigie switches.

- switch.vigie_privacy: house privacy (Vigie's Store), on by default. On: each camera watches after its
  `privacy.watch_during` and is private the rest of the time (privacy.py). Off: every camera watches, so they keep
  capturing while someone is home. Visitor mode doesn't touch it.
- switch.vigie_<zone>_privacy: one per camera without a shutter, which Vigie keeps private itself (privacy.py):
  it stands for the shutter's switch (on: private: Vigie takes and shows no image, Frigate doesn't record it).
- switch.vigie_sounds: the sirens really sound (off: only journalled and notified), as the panel's switch.
- switch.vigie_silent_alarm: the silent alarm, with no end (`vigie_alarm.silent` sets one). Off during a visit, which
  it never ends or replaces.

The last two silence the alarm: like Vigie's services, only an admin user or an automation (no user) may switch
them; a non-admin user's call (a wall tablet's dashboard) is refused.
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
from .core import QUIET_OFF, QUIET_SILENT
from .util import VigieEntity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    vigie = hass.data[DOMAIN]
    cams = [CameraPrivacySwitch(vigie, c.key, c.switch) for c in vigie.cfg.privacy if c.logical]
    async_add_entities([HousePrivacySwitch(vigie), SoundsSwitch(vigie), SilentSwitch(vigie), *cams])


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


class _AdminSwitch(VigieEntity, SwitchEntity):
    """A switch that weakens the alarm: refused to a non-admin user (automations have no user). A config entity, so
    no voice assistant exposes it by default ("turn on the silent alarm" must not work from a speaker)."""

    _attr_entity_category = EntityCategory.CONFIG

    async def _source(self) -> str:
        ctx = self._context
        if ctx is None or not ctx.user_id:
            return "Home Assistant"
        user = await self.hass.auth.async_get_user(ctx.user_id)
        if user is None or not user.is_admin:
            raise Unauthorized(context=ctx)
        return user.name or "Home Assistant"


class SoundsSwitch(_AdminSwitch):
    _attr_unique_id = "vigie_sounds"

    def __init__(self, vigie) -> None:
        super().__init__(vigie)
        self.entity_id = "switch.vigie_sounds"
        self._attr_name = vigie.cfg.t("entities.sounds")

    def _read(self) -> None:
        self._attr_is_on = bool(self._vigie.sounds_on)
        self._attr_icon = "mdi:volume-high" if self._attr_is_on else "mdi:volume-off"

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._vigie.switch_sounds(True, await self._source())

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._vigie.switch_sounds(False, await self._source())


class SilentSwitch(_AdminSwitch):
    _attr_unique_id = "vigie_silent_alarm"
    _attr_icon = "mdi:incognito"

    def __init__(self, vigie) -> None:
        super().__init__(vigie)
        self.entity_id = "switch.vigie_silent_alarm"
        self._attr_name = vigie.cfg.t("entities.silent")

    def _read(self) -> None:
        self._attr_is_on = self._vigie.quiet.mode == QUIET_SILENT

    async def async_turn_on(self, **kwargs: Any) -> None:
        source = await self._source()
        if self._vigie.quiet.visit:
            await self._vigie._log(f"🤫 silent alarm asked by {source} during a visit: the visit goes on", detail=False)
            return
        await self._vigie.set_quiet(QUIET_SILENT, source=source)

    async def async_turn_off(self, **kwargs: Any) -> None:
        source = await self._source()
        if self._vigie.quiet.mode == QUIET_SILENT:
            await self._vigie.set_quiet(QUIET_OFF, source=source)
