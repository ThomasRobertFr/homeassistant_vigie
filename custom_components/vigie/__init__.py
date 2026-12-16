"""Vigie: an alarm for Home Assistant, with its deterrence layer.

Enabled by adding the Vigie integration (Settings › Devices & services; config_flow.py); its configuration is in Vigie's Store, edited in Vigie tools ›
Settings (config_store.py). The logic is in `core/` (pure,
unit-tested); the runtime (HA events -> engine -> commands executed) is `vigie.py` and its mixins. This file only
loads the configuration, creates Vigie and registers the services (`services.py`). The panels and the settings
editor are set up first, whatever the configuration: a configuration Vigie refuses is fixed from there.
Behaviour: docs/how-it-works.md; code layout: docs/development.md. Code changes need a restart.
"""

from __future__ import annotations

import copy
import hashlib
import logging
from pathlib import Path

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.config_entries import ConfigEntry
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig

from .config_store import ConfigStore
from .const import DATA_CONFIG, DOMAIN
from .core.config import SOUNDS_URL, ConfigError

CARDS_URL = "/vigie_static/cards"
CARDS_FILE = "vigie-cards.js"
from .services import async_register_services
from .vigie import Vigie

_LOGGER = logging.getLogger(__name__)


PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR, Platform.ALARM_CONTROL_PANEL, Platform.SWITCH, Platform.EVENT]
DATA_PANELS = "vigie_panels"  # hass.data: the panels and websocket commands are registered (once per run)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    store = ConfigStore(hass)
    hass.data[DATA_CONFIG] = store
    if not hass.data.get(DATA_PANELS):
        from .config_panel import async_setup_config_panel
        from .panel import async_setup_panel
        async_setup_panel(hass)
        async_setup_config_panel(hass)
        hass.data[DATA_PANELS] = True
    try:
        if not await store.async_load():
            raise ConfigError("no configuration yet")
        cfg = await store.async_parse()
    except Exception as err:  # noqa: BLE001 - ConfigError, an unreadable Store
        store.startup_error = str(err)
        _LOGGER.error("vigie: configuration refused, the alarm is not running: %s", err)
        from homeassistant.components import persistent_notification
        persistent_notification.async_create(
            hass, f"Configuration refused, the alarm is not running: {err}. Fix it in Vigie tools › Settings, "
            "then restart.", title="Vigie", notification_id="vigie_config")
        return True  # the panels stay, to fix it
    store.started_doc = copy.deepcopy(store.doc)

    # The alarm sound files the speakers play (sounds.alarm.speaker's defaults): public, as /local/ is.
    await hass.http.async_register_static_paths(
        [StaticPathConfig(SOUNDS_URL, str(Path(__file__).parent / "sounds"), cache_headers=True)])
    # The dashboard cards (cards/vigie-cards.js: custom:vigie-keypad-card, custom:vigie-sensors-card), loaded
    # on every dashboard; the file's hash in the URL, so a changed file is fetched again after the restart.
    cards = Path(__file__).parent / "cards" / CARDS_FILE
    stamp = hashlib.sha1(await hass.async_add_executor_job(cards.read_bytes)).hexdigest()[:10]
    await hass.http.async_register_static_paths([StaticPathConfig(CARDS_URL, str(cards.parent), cache_headers=False)])
    add_extra_js_url(hass, f"{CARDS_URL}/{CARDS_FILE}?v={stamp}")

    vigie = Vigie(hass, cfg)
    hass.data[DOMAIN] = vigie
    await vigie.load_journal()
    await vigie.setup_clients()
    vigie.start()

    # the alarm (alarm_control_panel.vigie), and with google_assistant: its Google mirror
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_register_services(hass, vigie)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    vigie = hass.data.get(DOMAIN)
    if vigie is not None:  # None: the configuration was refused, nothing runs
        if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
            return False
        for name in list(hass.services.async_services_for_domain(DOMAIN)):
            hass.services.async_remove(DOMAIN, name)
        vigie.stop()
        await vigie.async_flush()  # on disk before the next Vigie loads it; nothing written after
        hass.data.pop(DOMAIN)
    hass.data.pop(DATA_CONFIG, None)
    return True

