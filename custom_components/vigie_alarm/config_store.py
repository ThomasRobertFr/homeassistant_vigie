"""Vigie's configuration, kept in its Store (`.storage/vigie_alarm.config`) and edited from the Vigie tools panel.

The Store holds the document (core/document.py: the configuration's YAML layout, `!secret` kept as
references), its revision, and the previous versions (HISTORY of them) to go back to.
Vigie is its only writer: every save goes through the check of a start (parse_config, secrets resolved), and more
strictly: what a public release accepted and Vigie now refuses only gives a warning at a start (core/tolerance.py),
so an update never stops an alarm. `warnings` holds them. An older shape is converted (document.current) when it comes in: at
load, the history included, and in a document to save (config_panel.py). A save also refuses a vision model's key
written as a value (it can cost money) and a new picture folder that already holds other files, as the Store is copied, backed up and maybe versioned; one already saved so still starts and
can stay. A save names the revision it started from, and one made from an older revision is refused (another tab, another user saved meanwhile)."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Optional

from annotatedyaml import YAMLException
from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util.yaml import Secrets

from .core import document
from .core.config import Config, ConfigError, Storage, parse_config
from .core.convert import settle
from .core.messages import deprecated
from .core.retention import foreign_file

_LOGGER = logging.getLogger(__name__)

STORE_KEY = "vigie_alarm.config"
STORE_VERSION = 1
DEFAULTS = 2  # which defaults the saved documents count on (the Store's `defaults`; none: up to 2.5.0): core/convert.py's settle
HISTORY = 20  # previous versions kept
WARNINGS_NOTE = "vigie_alarm_config_warnings"  # the notification that lists the warnings


class StaleRevision(Exception):
    """The configuration changed since the editor loaded it."""


class ConfigStore:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, STORE_VERSION, STORE_KEY)
        self.doc: dict = {}
        self.revision = 0  # 0: nothing saved yet
        self.saved_at: Optional[float] = None
        self.source = ""  # who saved the current version ("panel", "panel (YAML)"…)
        self.history: list[dict] = []  # older versions, newest first: {revision, saved_at, source, doc}
        self.startup_error = ""  # the configuration Vigie refused at startup ("": started)
        self.warnings: list[str] = []  # what to change in the configuration Vigie started with (it runs all the same)
        self.outdated = False  # the Store still holds old forms: a save writes the new ones, even with no other change
        self.pending: list[str] = []  # settings saved since Vigie started, not applied yet
        self.started_doc: dict = {}  # the document Vigie started with
        self._parsed: tuple[int, Optional[Config]] = (-1, None)  # (revision, its Config): async_saved_config
        self.lock = asyncio.Lock()  # one save at a time

    async def async_load(self) -> bool:
        """The Store's content, each document in the current shape (the next save writes them so); False when there is
        none yet. Raises ConfigError when the current one can't be converted: the start says why, and the editor has
        everything as saved, to fix it. Vigie's start (a reload too, on the same object): what the last one left is forgotten."""
        self.startup_error = ""
        self.warnings, self.outdated, self.pending = [], False, []
        data = await self._store.async_load()
        if not data:
            return False
        self.revision = int(data.get("revision") or 0)
        self.saved_at = data.get("saved_at")
        self.source = data.get("source") or ""
        older = int(data.get("defaults") or 1) < DEFAULTS
        self.history = []
        for h in data.get("history") or []:
            try:
                h = {**h, "doc": document.current(h["doc"], older)}
            except Exception:  # noqa: BLE001 - an old version must not stop the start: going back to it says what's wrong
                pass
            self.history.append(h)
        saved = data.get("doc") or {}
        self.doc = document.expand(saved)  # what the editor shows if document.current raises
        if older:
            settle(self.doc)
        self.doc = document.current(saved, older)
        try:
            self.warnings = deprecated(saved)
            self.outdated = bool(self.warnings)
        except Exception:  # noqa: BLE001 - a warning must not stop the start
            _LOGGER.exception("vigie_alarm: the configuration's old forms couldn't be listed")
        return True

    def _lookup(self, key: str) -> Any:
        """Executor: a secret's value from secrets.yaml (KeyError: not there)."""
        try:
            return Secrets(Path(self.hass.config.config_dir)).get(self.hass.config.path("secrets.yaml"), key)
        except YAMLException as err:  # not there, or the file can't be read: that error says so
            if str(err).endswith("not defined"):
                raise KeyError(key) from None
            raise

    def resolved(self, doc: dict) -> dict:
        """Executor: the document with its secrets' values."""
        return document.resolve(doc, self._lookup)

    def _parse_sync(self, doc: dict, tolerated: Optional[list[str]]) -> Config:
        return parse_config(document.resolve(doc, self._lookup), tolerated)

    async def async_parse(self, doc: Optional[dict] = None, tolerated: Optional[list[str]] = None) -> Config:
        """The Config of `doc` (default: the saved one). `tolerated`: a list, as at a start: what only a save refuses
        is added to it. Raises ConfigError."""
        try:
            return await self.hass.async_add_executor_job(self._parse_sync, self.doc if doc is None else doc, tolerated)
        except ConfigError:
            raise
        except Exception as err:  # noqa: BLE001 - an unreadable secrets.yaml…: the same refusal
            raise ConfigError(str(err)) from None

    async def async_saved_config(self) -> Optional[Config]:
        """The saved revision's Config (None if Vigie refuses it), parsed once per revision: what Vigie runs once
        it is applied (the Overview tab shows it meanwhile)."""
        if self._parsed[0] != self.revision:
            try:
                self._parsed = (self.revision, await self.async_parse(tolerated=[]))
            except ConfigError:
                self._parsed = (self.revision, None)
        return self._parsed[1]

    async def async_check(self, doc: dict) -> Config:
        """The Config of a document to save: every check, no secret newly written as a value, and no new picture folder that
        already holds someone's files (at a start, none is a reason to have no alarm). Raises ConfigError, without the value."""
        where = document.new_literal(self.doc, doc)
        if where is not None:
            raise ConfigError(f"{where}: a secret, not saved as a value: put it in secrets.yaml, and write "
                              "!secret <its key there> here")
        cfg = await self.async_parse(doc)
        root = cfg.storage.root
        if not self.revision or root != document.get(self.doc, "storage.root", Storage.root):
            uploads = [c.recordings for c in cfg.cameras.values() if c.recordings]
            found = await self.hass.async_add_executor_job(foreign_file, root, uploads)
            if found is not None:
                raise ConfigError(f"storage.root: {root} already holds files that aren't Vigie's (like {found[len(root) + 1:]}): "
                                  "choose a folder for Vigie alone, a new one for example")
        return cfg

    async def async_save(self, doc: dict, base_revision: int, source: str) -> Config:
        """Check `doc` (async_check), then save it as the next revision. Raises StaleRevision, ConfigError
        (nothing saved)."""
        if base_revision != self.revision:
            raise StaleRevision(f"the configuration was saved meanwhile (revision {self.revision}, this editor "
                                f"started from {base_revision}): reload it, then make the change again")
        cfg = await self.async_check(doc)
        await self._write(doc, source)
        said, self.warnings, self.outdated = self.warnings, [], False  # none is left in what was just checked
        if said != self.warnings:
            self.show_warnings()
        return cfg

    async def _write(self, doc: dict, source: str) -> None:
        if self.revision:
            self.history.insert(0, {"revision": self.revision, "saved_at": self.saved_at, "source": self.source,
                                    "doc": self.doc})
            del self.history[HISTORY:]
        self.doc, self.revision, self.saved_at, self.source = doc, self.revision + 1, time.time(), source
        await self._store.async_save({"doc": self.doc, "revision": self.revision, "saved_at": self.saved_at,
                                      "source": self.source, "history": self.history, "defaults": DEFAULTS})

    def version(self, revision: int) -> Optional[dict]:
        """An older version's document."""
        return next((h["doc"] for h in self.history if h["revision"] == revision), None)

    def show_warnings(self) -> None:
        """One notification with every warning, gone when there is none. Never an error: the alarm matters more."""
        try:
            if not self.warnings:
                persistent_notification.async_dismiss(self.hass, WARNINGS_NOTE)
                return
            lines = "\n".join(f"- {w}" for w in self.warnings)
            persistent_notification.async_create(
                self.hass, "The alarm is running. Some settings are to be changed in Vigie tools › Settings, before a later version "
                f"refuses them:\n\n{lines}", title="Vigie", notification_id=WARNINGS_NOTE)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("vigie_alarm: the configuration's warnings couldn't be shown")

    def status(self) -> dict:
        return {"revision": self.revision, "saved_at": self.saved_at, "source": self.source,
                "startup_error": self.startup_error, "warnings": self.warnings, "outdated": self.outdated, "pending": self.pending,
                "history": [{k: h[k] for k in ("revision", "saved_at", "source")} for h in self.history]}
