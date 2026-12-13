"""Adding Vigie from Settings › Devices & services: one entry, with no data (the configuration is Vigie's own,
kept in its Store and edited in Vigie tools › Settings)."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import DOMAIN


class VigieConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="Vigie", data={})
        return self.async_show_form(step_id="user")
