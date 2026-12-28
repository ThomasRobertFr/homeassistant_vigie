"""Small helpers of the HA layer (file I/O run in the executor, event filters, the entities' base)."""

from __future__ import annotations

import json
import os
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.util import dt as dt_util

from .const import SIGNAL_UPDATE


# Set while a simulated event is handled (testing.py), and in all that follows from it: a task or a timer started there keeps it.
SIMULATED: ContextVar[bool] = ContextVar("vigie_alarm_simulated", default=False)


def contact_area(hass: Any, cfg: Any, entity: str) -> Any:
    """The zone an entity is in: a contact's own zone (the configuration), else the zone whose `area` is the
    entity's HA area (its own, else its device's): a light switched on during the alarm. The panel's
    camera headings and the door events' camera (doors.py)."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    if entity in cfg.contact_rooms:
        return cfg.contact_rooms[entity]
    ent = er.async_get(hass).async_get(entity)
    if ent is None:
        return None
    dev = dr.async_get(hass).async_get(ent.device_id) if ent.device_id else None
    return cfg.zone_of_area(ent.area_id or (dev.area_id if dev else None))


@callback
def _is_light_event(event_data: Any) -> bool:
    return str(event_data.get("entity_id", "")).startswith("light.")


def _list_recordings(base: str, subs: list[str]) -> list[tuple[str, str, float]]:
    """(sub-folder, file name, mtime) of the files in base/<sub> for each sub ("": base itself); a missing
    folder is empty."""
    out = []
    for sub in subs:
        try:
            with os.scandir(f"{base}/{sub}" if sub else base) as it:
                out += [(sub, e.name, e.stat().st_mtime) for e in it if e.is_file()]
        except OSError:
            continue
    return out


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _read_json(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _write_file(path: str, content: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(content)


def tile_images(paths: list[str], out: str) -> bool:
    """Up to 4 pictures tiled two by two into one JPEG (a model bills an image the same whatever its size).
    False if Pillow or a picture fails: the caller does without."""
    try:
        from PIL import Image  # shipped with Home Assistant

        w, h = 640, 360
        grid = Image.new("RGB", (2 * w, h * (2 if len(paths) > 2 else 1)))
        for i, p in enumerate(paths[:4]):
            with Image.open(p) as im:
                grid.paste(im.convert("RGB").resize((w, h)), ((i % 2) * w, (i // 2) * h))
        os.makedirs(os.path.dirname(out), exist_ok=True)
        grid.save(out, "JPEG", quality=88)
        return True
    except Exception:  # noqa: BLE001 - an optional picture: never costs the check
        return False


def iso(t: Any) -> Any:
    """An epoch time as an ISO UTC string for an entity attribute, or None."""
    return datetime.fromtimestamp(t, timezone.utc).isoformat() if t else None


class VigieEntity(Entity):
    """Vigie's entities (listed before the HA entity class): no polling, written again at every Vigie
    update (SIGNAL_UPDATE)."""

    _attr_should_poll = False

    def __init__(self, vigie: Any) -> None:
        self._vigie = vigie

    async def async_added_to_hass(self) -> None:
        self._read()  # before HA's first write
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL_UPDATE, self._updated))

    @callback
    def _updated(self) -> None:
        self._read()
        self.async_write_ha_state()

    def _read(self) -> None:
        """Set the entity's `_attr_` values from Vigie, before each write (HA's entity properties are cached:
        overriding them is what HA's typing forbids)."""


def media_url(path: str) -> str:
    """<storage.root>/x.jpg (under /media) -> the companion-app URL of HA's "media" media dir."""
    return f"/media{path}" if path else ""


def day_stats(stats: dict, **reset: Any) -> dict:
    """`stats` for today: its counters set to `reset` when the day changed."""
    day = dt_util.now().strftime("%Y-%m-%d")
    if stats.get("day") != day:
        stats.update({"day": day, **reset})
    return stats
