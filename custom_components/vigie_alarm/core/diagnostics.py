"""What the diagnostics download hides (diagnostics.py). Pure.

The configuration is a document (core/document.py) whose secrets are references. Left out of it: a secret written as a value,
and what says who lives there or how to reach them (PRIVATE). A value left out is then looked for everywhere else in the
download, texts included: an error message or an entity's state may quote it."""

from __future__ import annotations

import re
from typing import Any, Iterator

from .document import _literals, get, secret_key
from .schema import SCHEMA

__all__ = ["HIDDEN", "Redactor"]

HIDDEN = "**REDACTED**"
# keys whose whole value is private, wherever they are in the configuration
PRIVATE = frozenset(("code", "codes", "access", "api_key", "username", "password", "targets", "without_panel", "residents", "devices", "alert_chats", "visitor_chats",
                     "test_chat", "folder", "credentials", "host", "url", "home", "to", "note", "prompts", "messages",
                     "notifications", "on_save"))
KEEP_WORDS = frozenset(("true", "false", "none", "on", "off", "home", "phones", "groups"))
SHORT = 3  # characters: a shorter private value isn't looked for elsewhere (it would hide half of the download)


def _strings(v: Any) -> Iterator[str]:
    if isinstance(v, dict):
        if secret_key(v) is None:
            for k, x in v.items():
                yield str(k)
                yield from _strings(x)
    elif isinstance(v, (list, tuple)):
        for x in v:
            yield from _strings(x)
    elif v is not None and not isinstance(v, bool):
        yield str(v)


class Redactor:
    """`doc`: the configuration as saved; `resolved`: the same with its secrets' values, to look for them (None: unreadable)."""

    def __init__(self, doc: Any, resolved: Any = None) -> None:
        self.doc = doc if isinstance(doc, dict) else {}
        found: set[str] = set()
        for d in (self.doc, resolved if isinstance(resolved, dict) else {}):
            found |= {str(v) for n in SCHEMA for _, _, v in _literals(n, get(d, n.key), n.key)}
            self._collect(d, found)
        values = {v for v in found if len(v) > SHORT and v.lower() not in KEEP_WORDS}
        # whole words only: a code 1234 isn't the 1234 in 512345
        self._quoted = re.compile("|".join(rf"(?<!\w){re.escape(v)}(?!\w)" for v in sorted(values, key=len, reverse=True))) if values else None

    def _collect(self, v: Any, found: set[str]) -> None:
        if isinstance(v, dict) and secret_key(v) is None:
            for k, x in v.items():
                if k in ("messages", "notifications", "prompts"):
                    continue  # words, not values to look for
                if self._private(k, x):
                    found.update(_strings(self._names(k, x)))
                else:
                    self._collect(x, found)
        elif isinstance(v, list):
            for x in v:
                self._collect(x, found)

    @staticmethod
    def _private(key: str, v: Any) -> bool:
        return key in PRIVATE and not (key == "home" and not isinstance(v, str))  # whatsapp.home, not alarm.exit.home

    @staticmethod
    def _names(key: str, v: Any) -> Any:
        """Of who can come in (and the older codes and residents), only the values: their keys and types are Vigie's words."""
        if key == "access" and isinstance(v, list):
            return [[x for k, x in a.items() if k not in ("type", "stay")] for a in v if isinstance(a, dict)]
        if key == "codes" and isinstance(v, list):
            return [[c.get("name"), c.get("code")] for c in v if isinstance(c, dict)]
        if key == "residents" and isinstance(v, list):
            return [list(r.values()) if isinstance(r, dict) else r for r in v]
        return v

    def document(self) -> Any:
        def walk(v: Any) -> Any:
            if isinstance(v, dict):
                key = secret_key(v)
                if key is not None:
                    return f"!secret {HIDDEN}"
                return {k: (HIDDEN if x not in (None, "", [], {}) else x) if self._private(k, x) else walk(x) for k, x in v.items()}
            return [walk(x) for x in v] if isinstance(v, list) else v
        return walk(self.doc)

    def clean(self, v: Any) -> Any:
        """The download without the private values it quotes; JSON-friendly."""
        if isinstance(v, dict):
            return {self.clean(str(k)): self.clean(x) for k, x in v.items()}
        if isinstance(v, (list, tuple, set, frozenset)):
            return [self.clean(x) for x in v]
        if isinstance(v, str):
            return self._quoted.sub(HIDDEN, v) if self._quoted is not None else v
        return v if v is None or isinstance(v, (bool, int, float)) else self.clean(str(v))
