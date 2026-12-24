"""A saved configuration's changes: applying at once those that can.

A setting is "live" (core/schema.py, `apply="live"` in config.py) when every use reads it at the time it needs it,
from the running Config (`vigie.cfg` / `engine.cfg`, replaced at each save), never from a copy made at
startup: a change then applies at once, and a timer already running keeps its old length. Before marking one
live, check every reader (`sirens.Sirens` keeps the Config of the startup). Every other change waits for the next restart."""

from __future__ import annotations

import dataclasses
from typing import Any, Iterable, Optional

from .config import ConfigError, _validate
from .schema import LIVE, node_at

__all__ = ["apply_live"]


def apply_live(running: Any, parsed: Any, paths: Iterable[str]) -> Optional[Any]:
    """The running Config with the live settings among `paths` taken from `parsed` (the saved configuration),
    checked as a whole; None when that mix isn't a valid configuration (the saved one then waits for a
    restart, all of it)."""
    sections: dict[str, dict[str, Any]] = {}
    for path in paths:
        if path not in LIVE:
            continue
        node = node_at(path)
        assert node is not None
        section, name = path.split(".", 1)[0], node.attr or node.key
        sections.setdefault(section, {})[name] = getattr(getattr(parsed, section), name)
    if not sections:
        return running
    mixed = dataclasses.replace(running, **{sec: dataclasses.replace(getattr(running, sec), **vals)
                                            for sec, vals in sections.items()})
    try:
        return _validate(mixed)
    except ConfigError:
        return None
