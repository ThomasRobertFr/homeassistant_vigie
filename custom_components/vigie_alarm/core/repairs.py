"""What Vigie puts in Home Assistant's Repairs (repairs.py): what is wrong and stays so until someone acts. Pure.

From the Overview's problems (core/setup.py), those worth a visit: a door open, a camera in privacy or an entity unavailable for a moment
have no place there. Each has its words in translations/*.json, `issues` (test_repairs checks it)."""

from __future__ import annotations

from typing import Any, Mapping, Optional

__all__ = ["REPAIRS", "UNAVAILABLE_FOR", "repairs"]

UNAVAILABLE_FOR = 86400  # s: an entity unavailable this long needs someone
# the Overview's code -> (the Repairs text, is it an error: else a warning)
REPAIRS: dict[str, tuple[str, bool]] = {
    "missing": ("entity_missing", True), "unavailable": ("entity_unavailable", False),
    "ping_failing": ("ping_failing", False), "no_ping": ("no_ping", False),
    "frigate_no_frigate": ("frigate_not_found", False), "frigate_not_frigate": ("frigate_not_found", False),
    "frigate_which_frigate": ("frigate_not_found", False),
    "frigate_no_url": ("frigate_no_url", False), "frigate_other_url": ("frigate_no_url", False),
    "clips_kept": ("clips_kept", False),
    "battery": ("battery_low", False), "battery_low": ("battery_low", False),
    "case_open": ("case_open", False), "unheard": ("unheard", False),
}


def repairs(view: Mapping[str, Any], states: Mapping[str, Mapping[str, Any]], now: float) -> dict[str, dict]:
    """issue id -> {key, error, placeholders}. `view`: setup_view's answer; `states`: the entity states it was given."""
    zones = {z["key"]: z["name"] for z in view["zones"]}
    out: dict[str, dict] = {}
    for i in view["issues"]:
        found: Optional[tuple[str, bool]] = REPAIRS.get(i["code"])
        entity = i.get("entity")
        if found is None:
            continue
        if i["code"] == "unavailable" and now - float((states.get(entity) or {}).get("since") or now) < UNAVAILABLE_FOR:
            continue
        key, error = found
        name = i.get("label") or (states.get(entity) or {}).get("name") or entity or ""
        about = entity or i.get("zone") or ""
        out[f"{key}_{about}" if about else key] = {
            "key": key, "error": error,
            "placeholders": {"entity": entity or "", "name": str(name), "zone": zones.get(i.get("zone"), ""), "days": str(i.get("value") or "")}}
    return out
