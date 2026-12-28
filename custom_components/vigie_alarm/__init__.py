"""Vigie: an alarm for Home Assistant, with its deterrence layer.

Enabled by adding the Vigie integration (Settings › Devices & services; config_flow.py); its configuration is in Vigie's Store, edited in Vigie tools ›
Settings (config_store.py). The logic is in `core/` (pure,
unit-tested); the runtime (HA events -> engine -> commands executed) is `vigie.py` and its mixins. This file only
loads the configuration, creates Vigie and registers the services (`services.py`). The panels and the settings
editor are set up first, whatever the configuration: a configuration Vigie refuses is fixed from there.
Behaviour: docs/how-it-works.md; code layout: docs/development.md. Code changes need a restart; a changed
configuration, a reload of the entry (config_panel.py `vigie_alarm/config_apply`).
"""

from __future__ import annotations

import copy
import hashlib
import logging
from pathlib import Path

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.config_entries import ConfigEntry
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig

from .config_store import STORE_KEY, ConfigStore
from .const import DATA_CONFIG, DOMAIN, STORAGE_KEY
from .core.config import SOUNDS_URL, ConfigError

CARDS_URL = "/vigie_alarm_static/cards"
CARDS_FILE = "vigie-alarm-cards.js"
from .services import async_register_services
from .vigie import Vigie

_LOGGER = logging.getLogger(__name__)


PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR, Platform.ALARM_CONTROL_PANEL, Platform.SWITCH, Platform.EVENT,
             Platform.BUTTON]
DATA_PANELS = "vigie_alarm_panels"  # hass.data: the panels, websocket commands and files are registered (once per run)
REFUSED_NOTE = "vigie_alarm_config"  # the notification of a refused configuration
# Stores written by the integration under its first domain, `vigie`: taken over, under their current names, at the
# first start without a Store of that name (the configuration and the journal are kept).
OLD_STORES = {"vigie.config": STORE_KEY, "vigie.journal": STORAGE_KEY}


async def _adopt_old_stores(hass: HomeAssistant) -> None:
    for old, new in OLD_STORES.items():  # through Store, whose file cache was filled before this start
        if await Store(hass, 1, new).async_load() is not None:
            continue
        data = await Store(hass, 1, old).async_load()
        if data is None:
            continue
        await Store(hass, 1, new).async_save(data)
        await Store(hass, 1, old).async_remove()
        _LOGGER.warning("vigie_alarm: .storage/%s taken over as .storage/%s", old, new)


async def _serve_files(hass: HomeAssistant) -> None:
    # The alarm sound files the speakers play (sounds.alarm.speaker's defaults): public, as /local/ is.
    await hass.http.async_register_static_paths(
        [StaticPathConfig(SOUNDS_URL, str(Path(__file__).parent / "sounds"), cache_headers=True)])
    # The dashboard cards (cards/vigie-alarm-cards.js: custom:vigie-alarm-keypad-card, custom:vigie-alarm-sensors-card), loaded
    # on every dashboard; the file's hash in the URL, so a changed file is fetched again after the restart.
    cards = Path(__file__).parent / "cards" / CARDS_FILE
    stamp = hashlib.sha1(await hass.async_add_executor_job(cards.read_bytes)).hexdigest()[:10]
    await hass.http.async_register_static_paths([StaticPathConfig(CARDS_URL, str(cards.parent), cache_headers=False)])
    add_extra_js_url(hass, f"{CARDS_URL}/{CARDS_FILE}?v={stamp}")


def _forget_entities(hass: HomeAssistant) -> None:
    """Out of the registry: the entities an earlier version had, which would stay there as unavailable."""
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    for domain, unique_id in (("switch", "vigie_sounds"), ("switch", "vigie_silent_alarm"), ("binary_sensor", "vigie_silent_alarm")):
        entity_id = registry.async_get_entity_id(domain, DOMAIN, unique_id)
        if entity_id is not None:
            registry.async_remove(entity_id)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    await _adopt_old_stores(hass)
    store = hass.data.setdefault(DATA_CONFIG, ConfigStore(hass))  # one per run, a reload keeps it: a save waiting for its lock
    # goes on in the right one, and the settings editor works while nothing runs
    if not hass.data.get(DATA_PANELS):
        from .config_panel import async_setup_config_panel
        from .panel import async_setup_panel
        async_setup_panel(hass)
        async_setup_config_panel(hass)
        await _serve_files(hass)
        hass.data[DATA_PANELS] = True
    from homeassistant.components import persistent_notification
    from .repairs import show_refused
    try:
        if not await store.async_load():
            raise ConfigError("no configuration yet")
        cfg = await store.async_parse(tolerated=store.warnings)
    except Exception as err:  # noqa: BLE001 - ConfigError, an unreadable Store
        store.startup_error, store.warnings = str(err), []
        _LOGGER.error("vigie_alarm: configuration refused, the alarm is not running: %s", err)
        persistent_notification.async_create(
            hass, f"Configuration refused, the alarm is not running: {err}. Fix it in Vigie tools › Settings, "
            "then press Start Vigie there.", title="Vigie", notification_id=REFUSED_NOTE)
        show_refused(hass, str(err))
        return True  # the panels stay, to fix it
    persistent_notification.async_dismiss(hass, REFUSED_NOTE)
    show_refused(hass, None)
    store.started_doc = copy.deepcopy(store.doc)
    for warning in store.warnings:
        _LOGGER.warning("vigie_alarm: configuration: %s", warning)

    vigie = Vigie(hass, cfg)
    hass.data[DOMAIN] = vigie
    await vigie.load_journal()
    await vigie.setup_clients()
    vigie.start()
    _forget_entities(hass)

    # the alarm (alarm_control_panel.vigie), and with a `google` in access: its Google mirror
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_register_services(hass, vigie)
    store.show_warnings()  # last: Google Home's PIN was read by its entity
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
    return True



async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    from .repairs import show_repairs
    show_repairs(hass, {})
