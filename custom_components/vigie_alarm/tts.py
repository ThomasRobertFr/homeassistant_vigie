"""Vigie runtime: spoken messages.

One engine (`tts.entity`, with `tts.options`), no fallback. A message not said within `tts.timeout`
(10 s) is given up and logged. The fixed messages, and the night message for every contact, are
generated at startup, and again when a live setting changes their words (alarm.entry), so they play without
internet. Messages run in the background, one at a time per
speaker. While a speaker plays the alarm sound, a message to it is skipped and journalled (sirens.py).
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from typing import Optional

from homeassistant.components.tts import async_get_media_source_audio
from homeassistant.components.tts.media_source import generate_media_source_id

from .base import VigieBase
from .core.config import Config

_LOGGER = logging.getLogger(__package__)
PREPARE_CAP = 60  # s: one message generated in advance; an engine that hangs doesn't hold the next ones


class TtsMixin(VigieBase):
    """Spoken messages. Mixed into Vigie (vigie.py)."""

    async def _say(self, speaker_key: str, text: str, volume: Optional[float] = None) -> None:
        """On every speaker of `speaker_key` (a zone, or GARDEN_SPEAKER), together.
        `volume`: instead of the speakers' own (the panel's message test plays at 0.2)."""
        await asyncio.gather(*(self._say_one(speaker_key, spk, text, volume)
                               for spk in self.cfg.speakers_of(speaker_key)))

    async def _say_one(self, speaker_key: str, spk, text: str, volume: Optional[float]) -> None:
        if volume is not None:
            spk = dataclasses.replace(spk, volume=volume)
        if self.sirens.is_sounding(spk.entity):  # a camera speaker playing the alarm sound: a message would cut it
            await self._log(f"🔇 not said on {self.cfg.speaker_name(speaker_key)} (it plays the alarm sound): \"{text}\"")
            return
        await self._say_on(spk, text)  # a camera's own speaker too: its capture goes on

    async def _say_on(self, spk, text: str) -> None:
        try:
            await self.hass.services.async_call("media_player", "volume_set",
                                                {"volume_level": spk.volume},
                                                target={"entity_id": spk.entity}, blocking=True)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("vigie_alarm: volume_set on %s failed: %s", spk.entity, err)
        try:  # a slow or unreachable engine gives up rather than hold the speaker's queue
            async with asyncio.timeout(self.cfg.tts.timeout):
                await self.hass.services.async_call(
                    "tts", "speak", {"media_player_entity_id": spk.entity, "message": text, "cache": True,
                                     "options": self.cfg.tts.options},
                    target={"entity_id": self.cfg.tts.entity}, blocking=True)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("vigie_alarm: %s failed (%s): \"%s\" not said on %s", self.cfg.tts.entity, err, text, spk.entity)

    async def _say_to_visitor(self, cmds: list) -> None:
        """The visit's own messages (visit_start, visit_ending, visit_over): for whoever is in the house, so the
        visit's silence (no deterrent) doesn't hold them. A kind turned off never gets here (Config.say)."""
        for cmd in cmds:
            await self._safe(self._execute, cmd)

    @staticmethod
    def _known_texts(cfg: Config) -> list[str]:
        """What Vigie says with words known in advance."""
        fixed = cfg.fixed_messages()  # turned off ones left out
        fixed.pop("test", None)
        if not cfg.garden.speakers:
            fixed.pop("garden_warning", None)
        # "<contact> ouverte, alarme de nuit.": one per contact, so an opening at night or in home mode plays offline too
        return [*fixed.values(), *sorted({cfg.message(kind, label=label) for kind in ("night_door", "home_door")
                                          for label in [*cfg.main_doors.values(), *cfg.other_contacts.values()]}),
                *cfg.hazard_messages()]  # a fire must be said without internet, and at once

    async def _precache_tts(self, before: Optional[Config] = None) -> None:
        """Generate the fixed messages once, so they play without internet. `before`: the Config a save just
        replaced, only the texts it didn't have."""
        cfg = self.cfg
        had = set(self._known_texts(before)) if before is not None else set()
        texts = [t for t in self._known_texts(cfg) if t not in had]
        done = 0
        for text in texts:
            try:
                msid = generate_media_source_id(self.hass, text, engine=cfg.tts.entity, options=cfg.tts.options, cache=True)
                async with asyncio.timeout(PREPARE_CAP):
                    await async_get_media_source_audio(self.hass, msid)
                done += 1
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("vigie_alarm: pre-generating '%s' failed: %s", text, err or type(err).__name__)
        if texts:
            _LOGGER.info("vigie_alarm: %d of %d messages pre-generated", done, len(texts))
