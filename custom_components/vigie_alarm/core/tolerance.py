"""Checks stricter than a public release's: refused in a save, a warning at a start.

A configuration a release started with must still start after an update: refused, there would be no alarm. So a check
that refuses what the last release accepted calls `stricter`: it raises its error, except while parse_config is given a
list (`tolerated`, at a start), where it adds a warning and lets its caller go on as that release did (or safely, where
that release got it wrong). A warning reaches the log, a notification and the panel: it names the setting and says how
to fix it, never the value (it may come from secrets.yaml). docs/upgrading.md lists them, tests/vigie/test_releases.py checks them."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator, Optional

_found: ContextVar[Optional[list[str]]] = ContextVar("tolerated", default=None)  # None: every check refuses


@contextmanager
def tolerating(found: Optional[list[str]]) -> Iterator[None]:
    token = _found.set(found)
    try:
        yield
    finally:
        _found.reset(token)


def stricter(err: Exception, warning: str) -> None:
    """Raise `err`; while tolerating, add `warning` instead (once)."""
    found = _found.get()
    if found is None:
        raise err
    if warning not in found:
        found.append(warning)
