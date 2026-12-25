"""The settings editor's websocket commands (Vigie tools › Settings), all admin-only. They work whether Vigie
runs or not: a configuration Vigie refused at startup is fixed here.

- `vigie_alarm/config`: the layout (core/schema.py), the saved values as the form shows them, the whole configuration
  as commented YAML, and the status (revision, history, startup error, what waits for a restart).
- `vigie_alarm/config_save` {revision, and one of: changes {path: value, None to unset; for a section: {} on, None
  removed, False off (a nullable one, set to null)}, yaml (the whole text),
  restore (an older revision)}: checked as a start would and more strictly (core/tolerance.py), and no secret newly written as a value (nothing
  saved if Vigie refuses it), saved (config_store.py), its live settings applied at once (core/settings.py). Answers
  what `vigie_alarm/config` does, plus `changed`, `applied` (live now) and `restart` (wait for the next restart).
- `vigie_alarm/config_check`: the same without saving (`changed`, `applied` and `restart` as a save would).
`panel.on_save`, when set, is called after a save with {message} (e.g. to commit a versioned copy)."""

from __future__ import annotations

import logging
from typing import Any, Optional

import probatio as vol  # HA's voluptuous (it installs probatio under that name too)
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from .config_store import ConfigStore, StaleRevision
from .const import DATA_CONFIG, DOMAIN
from .core import document
from .core.config import Config, ConfigError
from .core.panel_state import config_result
from .core.schema import LIVE, node_at
from .core.settings import apply_live

_LOGGER = logging.getLogger(__name__)


def async_setup_config_panel(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_config)
    websocket_api.async_register_command(hass, ws_config_save)
    websocket_api.async_register_command(hass, ws_config_check)


def _running_value(cfg: Config, path: str) -> Any:
    node = node_at(path)
    assert node is not None
    return getattr(getattr(cfg, path.split(".", 1)[0]), node.attr or node.key)


def _pending(hass: HomeAssistant, store: ConfigStore, saved: Optional[Config]) -> list[str]:
    """The saved settings Vigie doesn't run with yet: changed since the start, but the live ones it applied."""
    vigie = hass.data.get(DOMAIN)
    if vigie is None or saved is None:
        return []
    paths = document.changed_paths(store.started_doc, store.doc)
    if vigie.cfg.alarm.codes != saved.alarm.codes:  # a code changed in secrets.yaml too
        paths.add("alarm.codes")
    return sorted(p for p in paths if p not in LIVE or _running_value(vigie.cfg, p) != _running_value(saved, p))


def _result(hass: HomeAssistant) -> dict:
    store: ConfigStore = hass.data[DATA_CONFIG]
    return config_result(store.doc, DOMAIN in hass.data, store.status())


def _new_doc(store: ConfigStore, msg: dict) -> tuple[dict, str]:
    """The document a save or a check asks for, in the current shape (a pasted YAML may be an older export), its short
    forms written out, and its source. Raises ConfigError."""
    doc, source = _asked_doc(store, msg)
    return document.current(doc), source


def _asked_doc(store: ConfigStore, msg: dict) -> tuple[dict, str]:
    if "yaml" in msg:
        doc = document.load(msg["yaml"], "the YAML")
        if not isinstance(doc, dict):
            raise ConfigError("the YAML: expected a mapping of sections (alarm:, zones:…)")
        return doc, "panel (YAML)"
    if "restore" in msg:
        doc = store.version(msg["restore"])
        if doc is None:
            raise ConfigError(f"revision {msg['restore']}: not in the history")
        return doc, f"panel (back to revision {msg['restore']})"
    changes: dict[str, Any] = {}
    for path, value in (msg.get("changes") or {}).items():
        node = node_at(path)
        if node is None:
            raise ConfigError(f"{path}: not a setting")
        if node.kind == "section":  # None: removed (off, or its defaults); False: null (a nullable one off); else on
            if value is False and not node.nullable:
                raise ConfigError(f"{path}: can't be turned off (remove it instead)")
            if value is None or value is False or not isinstance(document.get(store.doc, path), dict):
                changes[path] = None if value is None else document.OFF if value is False else {}
            continue
        changes[path] = new = document.from_form(node, value)
        old = document.get(store.doc, path)
        if node.widget == "keyed" and isinstance(new, dict) and isinstance(old, dict) and node.item is not None:
            for k in new:  # an entry the form gave back as it showed it: kept as written (night: false, …)
                if k in old and new[k] == document.from_form(node.item, document.form_value(node.item, old[k])):
                    new[k] = old[k]
    return document.with_changes(store.doc, changes), "panel"


def _summary(old: dict, new: dict, paths: set[str]) -> str:
    """What changed, for the journal and the commit message: old -> new for a plain value, the path alone for a secret
    setting (one saved as a value must not leave the Store, even when it is removed)."""
    out = []
    for p in sorted(paths):
        node = node_at(p)
        a, b = document.get(old, p), document.get(new, p)
        plain = node is not None and node.kind not in ("yaml", "section", "longtext") and (
            not node.info.get("secret")) and all(v is None or isinstance(v, (int, float, str, bool)) for v in (a, b))
        out.append(f"{p} {a} → {b}" if plain else p)
    return ", ".join(out)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/config"})
@websocket_api.async_response
async def ws_config(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    connection.send_result(msg["id"], _result(hass))


_EDIT = {vol.Exclusive("changes", "what"): dict, vol.Exclusive("yaml", "what"): str,
         vol.Exclusive("restore", "what"): int}


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/config_check", **_EDIT})
@websocket_api.async_response
async def ws_config_check(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    store: ConfigStore = hass.data[DATA_CONFIG]
    try:
        doc, _ = _new_doc(store, msg)
        new = await store.async_check(doc)
    except ConfigError as err:
        connection.send_error(msg["id"], "invalid", str(err))
        return
    paths = document.changed_paths(store.doc, doc)
    vigie = hass.data.get(DOMAIN)
    live = apply_live(vigie.cfg, new, paths) if vigie is not None else None
    applied = sorted(p for p in paths if p in LIVE) if live is not None else []
    connection.send_result(msg["id"], {"changed": sorted(paths), "applied": applied,
                                       "restart": sorted(set(paths) - set(applied))})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/config_save", vol.Required("revision"): int, **_EDIT})
@websocket_api.async_response
async def ws_config_save(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    store: ConfigStore = hass.data[DATA_CONFIG]
    async with store.lock:
        old = store.doc
        try:
            doc, source = _new_doc(store, msg)
            paths = document.changed_paths(old, doc)
            if not paths and not store.outdated:  # else saved all the same, in the current forms
                connection.send_result(msg["id"], {**_result(hass), "changed": [], "applied": [], "restart": []})
                return
            new = await store.async_save(doc, msg["revision"], source)
        except StaleRevision as err:
            connection.send_error(msg["id"], "stale", str(err))
            return
        except ConfigError as err:
            connection.send_error(msg["id"], "invalid", str(err))
            return
        applied: list[str] = []
        vigie = hass.data.get(DOMAIN)
        if vigie is not None:
            live = apply_live(vigie.cfg, new, paths)
            if live is not None:
                applied = sorted(p for p in paths if p in LIVE)
                before, vigie.cfg = vigie.cfg, live
                vigie.engine.cfg = vigie.hazards.cfg = live
                # a new entry delay is said in new words: ready before the internet is cut. In the background: the
                # save never waits for the speech engine
                vigie._spawn(vigie._precache_tts(before), "messages")
        store.pending_restart = _pending(hass, store, new)
    txt = _summary(old, doc, paths) or "old forms replaced by the current ones"
    if vigie is not None:
        try:  # saved already: the answer must say so whatever happens to the journal
            await vigie._log(f"⚙️ settings (Vigie tools): {txt}", detail=False)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("vigie_alarm: settings saved, not journaled: %s", err)
        vigie.refresh()
        on_save = vigie.cfg.panel.on_save
        if on_save:  # e.g. commit a versioned copy
            domain, name = on_save.split(".", 1)
            hass.async_create_task(hass.services.async_call(
                domain, name, {"message": f"Vigie settings: {txt} (Vigie tools)"}, blocking=False))
    connection.send_result(msg["id"], {**_result(hass), "changed": sorted(paths), "applied": applied,
                                       "restart": sorted(set(paths) - set(applied))})
