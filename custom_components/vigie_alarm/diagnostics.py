"""The diagnostics download (Settings › Devices & services › Vigie › ⋮), made to be attached to a public report.

It has Vigie's saved configuration, what the Overview shows, the engine's state, the last losses and the entities' states. What
could say who or where is left out (core/diagnostics.py): secrets, codes, phones, chats, people, addresses, free texts.
A configuration Vigie refuses has its diagnostics too: that is when they matter most."""

from __future__ import annotations

import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from .const import DATA_CONFIG, DOMAIN
from .core.diagnostics import HIDDEN, Redactor


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    from .panel import overview

    vigie, store = hass.data.get(DOMAIN), hass.data.get(DATA_CONFIG)
    doc = store.doc if store is not None else {}
    try:
        resolved = await hass.async_add_executor_job(store.resolved, doc) if store is not None else None
    except Exception:  # noqa: BLE001 - a secret missing from secrets.yaml: a reason for a report, not for none
        resolved = None
    redactor = Redactor(doc, resolved)
    out: dict[str, Any] = {
        "version": str((await async_get_integration(hass, DOMAIN)).version),
        "running": vigie is not None,
        "configuration": redactor.document(),
        "configuration_status": {k: v for k, v in store.status().items() if k != "history"} if store is not None else {},
    }
    if vigie is not None:
        view, states = overview(hass, vigie.cfg, vigie)
        for z in view["zones"]:
            if z["camera"] and z["camera"]["pinged"]:
                z["camera"]["pinged"] = {**z["camera"]["pinged"], "host": HIDDEN}  # found by Vigie: not in the configuration
        out.update({
            "running_for": round(time.time() - vigie.loaded_at),
            "engine": vigie.engine.snapshot(),
            "flags": {"test_mode": vigie.test_mode.dump(), "house_privacy": vigie.house_privacy, "quiet": vigie.quiet.mode},
            "issues": view["issues"], "zones": view["zones"],
            "states": {e: {k: v for k, v in s.items() if k != "name"} for e, s in states.items()},
            "sensors": vigie.sensor_looks(), "siren_tests": vigie.siren_tests,
            "vision_model": vigie.llm_stats, "uploads": vigie.uploads, "storage": vigie.storage_stats,
            "tampering": [{k: e.get(k) for k in ("t", "event", "room", "siren", "alarm")}
                          for s in vigie.sessions.sessions for e in s.get("events", ()) if e.get("kind") == "tamper"][-50:],
        })
    return redactor.clean(out)
