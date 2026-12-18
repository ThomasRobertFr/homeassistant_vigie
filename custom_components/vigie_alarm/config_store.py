"""Vigie's configuration, kept in its Store (`.storage/vigie_alarm.config`) and edited from the Vigie tools panel.

The Store holds the document (core/document.py: the configuration's YAML layout, `!secret` kept as
references, never a secret's value), its revision, and the previous versions (HISTORY of them) to go back to.
Vigie is its only writer: every save goes through the same check as a start (parse_config, secrets resolved),
so a configuration Vigie refuses is never saved; a save names the revision it started from, and one made from an
older revision is refused (another tab, another user saved meanwhile)."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, Optional

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util.yaml import Secrets

from .core import document
from .core.config import Config, ConfigError, parse_config
from .core.messages import MessageError, migrate

STORE_KEY = "vigie_alarm.config"
STORE_VERSION = 1
HISTORY = 20  # previous versions kept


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
        self.migrated = False  # the stored document was in an older shape (core/messages.py's migrate)
        self.startup_error = ""  # the configuration Vigie refused at startup ("": started)
        self.pending_restart: list[str] = []  # settings saved since the start that wait for a restart
        self.started_doc: dict = {}  # the document Vigie started with
        self._parsed: tuple[int, Optional[Config]] = (-1, None)  # (revision, its Config): async_saved_config
        self.lock = asyncio.Lock()  # one save at a time

    async def async_load(self) -> bool:
        """The Store's content; False when there is none yet."""
        data = await self._store.async_load()
        if not data:
            return False
        self.doc = data.get("doc") or {}
        try:  # an older shape (entry.warnings…) in the current one: the editor shows it, the next save writes it
            self.doc, self.migrated = migrate(self.doc)
        except MessageError:  # left as it is: the start reports the error
            self.migrated = False
        self.revision = int(data.get("revision") or 0)
        self.saved_at = data.get("saved_at")
        self.source = data.get("source") or ""
        self.history = list(data.get("history") or [])
        return True

    def _lookup(self, key: str) -> Any:
        """Executor: a secret's value from secrets.yaml (KeyError: not there)."""
        try:
            return Secrets(Path(self.hass.config.config_dir)).get(self.hass.config.path("secrets.yaml"), key)
        except HomeAssistantError:
            raise KeyError(key) from None

    def _parse_sync(self, doc: dict) -> Config:
        return parse_config(document.resolve(doc, self._lookup))

    async def async_parse(self, doc: Optional[dict] = None) -> Config:
        """The Config of `doc` (default: the saved one), checked as at a start. Raises ConfigError."""
        try:
            return await self.hass.async_add_executor_job(self._parse_sync, self.doc if doc is None else doc)
        except ConfigError:
            raise
        except Exception as err:  # noqa: BLE001 - an unreadable secrets.yaml…: the same refusal
            raise ConfigError(str(err)) from None

    async def async_saved_config(self) -> Optional[Config]:
        """The saved revision's Config (None if Vigie refuses it), parsed once per revision: what Vigie runs after
        the next restart (the Overview tab shows it while a change waits for one)."""
        if self._parsed[0] != self.revision:
            try:
                self._parsed = (self.revision, await self.async_parse())
            except ConfigError:
                self._parsed = (self.revision, None)
        return self._parsed[1]

    async def async_save(self, doc: dict, base_revision: int, source: str) -> Config:
        """Check `doc` as a start would, then save it as the next revision. Raises StaleRevision, ConfigError
        (nothing saved)."""
        if base_revision != self.revision:
            raise StaleRevision(f"the configuration was saved meanwhile (revision {self.revision}, this editor "
                                f"started from {base_revision}): reload it, then make the change again")
        cfg = await self.async_parse(doc)
        await self._write(doc, source)
        return cfg

    async def _write(self, doc: dict, source: str) -> None:
        if self.revision:
            self.history.insert(0, {"revision": self.revision, "saved_at": self.saved_at, "source": self.source,
                                    "doc": self.doc})
            del self.history[HISTORY:]
        self.doc, self.revision, self.saved_at, self.source = doc, self.revision + 1, time.time(), source
        await self._store.async_save({"doc": self.doc, "revision": self.revision, "saved_at": self.saved_at,
                                      "source": self.source, "history": self.history})

    def version(self, revision: int) -> Optional[dict]:
        """An older version's document."""
        return next((h["doc"] for h in self.history if h["revision"] == revision), None)

    def status(self) -> dict:
        return {"revision": self.revision, "saved_at": self.saved_at, "source": self.source,
                "startup_error": self.startup_error, "pending_restart": self.pending_restart,
                "history": [{k: h[k] for k in ("revision", "saved_at", "source")} for h in self.history]}
