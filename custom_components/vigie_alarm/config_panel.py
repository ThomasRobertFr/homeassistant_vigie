"""The settings editor's websocket commands (Vigie tools › Settings), all admin-only. They work whether Vigie
runs or not: a configuration Vigie refused at startup is fixed here.

- `vigie_alarm/config`: the layout (core/schema.py), the saved values as the form shows them, the whole configuration
  as commented YAML, and the status (revision, history, startup error, `pending`: what is saved and not applied).
- `vigie_alarm/config_save` {revision, and one of: changes {path: value, None to unset; for a section: {} on, None
  removed, False off (a nullable one, set to null)}, yaml (the whole text),
  restore (an older revision)}: checked as a start would and more strictly (core/tolerance.py), and no secret newly written as a value (nothing
  saved if Vigie refuses it), saved (config_store.py). Vigie goes on with the settings it started with. Answers
  what `vigie_alarm/config` does, plus `changed`.
  With `changes`, or alone: parts {path: YAML text}, the sections, zones… edited as YAML (core/document.py with_part), put
  in after the changes, the inner ones first.
- `vigie_alarm/config_yaml` {path, changes, parts}: that part as YAML, with what is not saved yet. Nothing is checked.
- `vigie_alarm/config_check`: the same without saving (`changed` as a save would).
- `vigie_alarm/config_apply`: Vigie alone starts again (its config entry is reloaded) on the saved configuration, or starts if
  it wasn't running. There is no alarm for a moment and what runs in the background is cut, hence the refusals (REFUSALS, the
  error's code). Two can be passed over: `armed` with `armed: true` (the mode or the visit comes back after the reload), and
  `uploading` with `force: true`. Vigie goes on as it is when the configuration would be refused (a secret changed since).
`panel.on_save`, when set, is called after a save with {message} (e.g. to commit a versioned copy)."""

from __future__ import annotations

import logging
from typing import Any

import probatio as vol  # HA's voluptuous (it installs probatio under that name too)
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CoreState, HomeAssistant

from .config_store import ConfigStore, StaleRevision
from .const import DATA_CONFIG, DOMAIN
from .core import document
from .core.config import Config, ConfigError
from .core.panel_state import config_result
from .core.schema import node_at

_LOGGER = logging.getLogger(__name__)

REFUSALS = {  # why the settings can't be applied now: the error's code (the panel's words: www/js/config.js CFG_WAIT) and text
    "starting": "Home Assistant is still starting",
    "test_alarm": "A test alarm is running",
    "alarm": "A countdown or an alarm is going on",
    "hazard": "A fire, a leak or another hazard is going on",
    "detection": "Someone was just detected: Vigie is still checking, or watching the garden",
    "finishing": "Vigie is still carrying out what follows the last change",
    "uploading": "An incident's files are still being sent to Drive",
    "armed": "The alarm is armed: it would stop for a few seconds",
}


def async_setup_config_panel(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_config)
    websocket_api.async_register_command(hass, ws_config_save)
    websocket_api.async_register_command(hass, ws_config_check)
    websocket_api.async_register_command(hass, ws_config_yaml)
    websocket_api.async_register_command(hass, ws_config_apply)


def _pending(hass: HomeAssistant, store: ConfigStore, saved: Config) -> list[str]:
    """The saved settings Vigie doesn't run with yet: changed since it started."""
    vigie = hass.data.get(DOMAIN)
    if vigie is None:
        return []
    paths = document.changed_paths(store.started_doc, store.doc)
    if vigie.cfg.access != saved.access:  # a code changed in secrets.yaml too
        paths.add("access")
    return sorted(paths)


def _result(hass: HomeAssistant) -> dict:
    store: ConfigStore = hass.data[DATA_CONFIG]
    return config_result(store.doc, DOMAIN in hass.data, store.status())


def _new_doc(store: ConfigStore, msg: dict) -> tuple[dict, str]:
    """The document a save or a check asks for, in the current shape (a pasted YAML may be an older export), its short
    forms written out, and its source. Raises ConfigError."""
    doc, source = _asked_doc(store, msg)
    return document.current(doc), source


def _asked_doc(store: ConfigStore, msg: dict) -> tuple[dict, str]:
    parts = msg.get("parts") or {}
    if parts and ("yaml" in msg or "restore" in msg):
        raise ConfigError("parts go with changes only")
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
    doc = document.with_changes(store.doc, changes)
    for path in sorted(parts, key=lambda p: -p.count(".")):
        doc = document.with_part(doc, path, parts[path])
    return doc, "panel"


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


_PARTS = {vol.Optional("parts"): {str: str}}
_EDIT = {**_PARTS, vol.Exclusive("changes", "what"): dict, vol.Exclusive("yaml", "what"): str,
         vol.Exclusive("restore", "what"): int}


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/config_check", **_EDIT})
@websocket_api.async_response
async def ws_config_check(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    store: ConfigStore = hass.data[DATA_CONFIG]
    try:
        doc, _ = _new_doc(store, msg)
        await store.async_check(doc)
    except ConfigError as err:
        connection.send_error(msg["id"], "invalid", str(err))
        return
    connection.send_result(msg["id"], {"changed": sorted(document.changed_paths(store.doc, doc))})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/config_yaml", vol.Required("path"): str,
                                  vol.Optional("changes"): dict, **_PARTS})
@websocket_api.async_response
async def ws_config_yaml(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    try:
        text = document.render_part(_new_doc(hass.data[DATA_CONFIG], msg)[0], msg["path"])
    except ConfigError as err:
        connection.send_error(msg["id"], "invalid", str(err))
        return
    connection.send_result(msg["id"], {"yaml": text})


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
                connection.send_result(msg["id"], {**_result(hass), "changed": []})
                return
            new = await store.async_save(doc, msg["revision"], source)
        except StaleRevision as err:
            connection.send_error(msg["id"], "stale", str(err))
            return
        except ConfigError as err:
            connection.send_error(msg["id"], "invalid", str(err))
            return
        store.pending = _pending(hass, store, new)
        vigie = hass.data.get(DOMAIN)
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
    connection.send_result(msg["id"], {**_result(hass), "changed": sorted(paths)})


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "vigie_alarm/config_apply", vol.Optional("force", default=False): bool,
                                  vol.Optional("armed", default=False): bool})
@websocket_api.async_response
async def ws_config_apply(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    store: ConfigStore = hass.data[DATA_CONFIG]
    async with store.lock:  # no save meanwhile
        try:  # as a start reads it: one it would refuse must not stop the Vigie that runs
            await store.async_parse(tolerated=[])
        except ConfigError as err:
            connection.send_error(msg["id"], "invalid", str(err))
            return
        entry = next(iter(hass.config_entries.async_entries(DOMAIN)), None)
        if entry is None:
            connection.send_error(msg["id"], "not_loaded", "Vigie isn't in Settings › Devices & services any more: add it")
            return
        vigie, pending = hass.data.get(DOMAIN), store.pending
        why = "starting" if hass.state is not CoreState.running else vigie.busy() if vigie is not None else None
        if vigie is not None and why == "uploading" and msg["force"]:
            why = vigie.busy(sending=True)
        if why is not None and not (why == "armed" and msg["armed"]):
            connection.send_error(msg["id"], why, REFUSALS[why])
            return
        try:  # nothing awaited since busy()
            await hass.config_entries.async_reload(entry.entry_id)
        except Exception:  # noqa: BLE001 - said below
            _LOGGER.exception("vigie_alarm: not reloaded")
        new = hass.data.get(DOMAIN)
        if new is None or new is vigie or entry.state is not ConfigEntryState.LOADED:
            connection.send_error(msg["id"], "not_started", "Vigie didn't start again, the alarm may be off: restart Home "
                                  "Assistant. " + (store.startup_error or "Its log says why"))
            return
    try:
        await new._log("⚙️ settings applied (Vigie tools)" + (f": {', '.join(pending)}" if pending else ""), detail=False)
    except Exception as err:  # noqa: BLE001 - applied already
        _LOGGER.warning("vigie_alarm: settings applied, not journaled: %s", err)
    connection.send_result(msg["id"], _result(hass))
