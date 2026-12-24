"""The panel's live view of a camera.

- Its live images, pushed: every new camera image Vigie keeps in memory is announced to the panels subscribed
  (`vigie_alarm/live/subscribe`), so a card shows it at once instead of asking every 3 s (`LiveHub`).
- Its live video (`zones.<key>.camera.live`): the entity whose stream the panel plays instead (`live_stream`). The
  panel opens it itself, through Home Assistant's camera API; Vigie only says which one."""

from __future__ import annotations

import logging
from typing import Callable, Optional

__all__ = ["LiveHub", "live_stream"]

_LOGGER = logging.getLogger(__name__)

# (room, kind, epoch): a new image of that camera in memory
LiveListener = Callable[[str, str, float], None]


class LiveHub:
    """The listeners of new live images (one per subscribed panel). A listener that raises is
    logged and the others still get the image; one removed while an image is announced is skipped."""

    def __init__(self) -> None:
        self._listeners: list[LiveListener] = []

    def __len__(self) -> int:
        return len(self._listeners)

    def add(self, listener: LiveListener) -> Callable[[], None]:
        """Add a listener; returns the function that removes it (idempotent)."""
        self._listeners.append(listener)

        def remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return remove

    def notify(self, room: str, kind: str, t: float) -> None:
        for listener in list(self._listeners):
            if listener not in self._listeners:
                continue
            try:
                listener(room, kind, t)
            except Exception:  # noqa: BLE001 - one broken panel never stops the others (or the capture)
                _LOGGER.exception("vigie_alarm: live image listener failed")


def live_stream(mode: str, image: Optional[str], hd: Optional[str]) -> Optional[str]:
    """The camera entity whose live video the panel plays for `camera.live` = `mode`, or None: the captures (the
    default, or the entity it names isn't set)."""
    return {"image": image, "hd": hd}.get(mode) or None
