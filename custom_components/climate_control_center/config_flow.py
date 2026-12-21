"""Configuration-only setup flow."""

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import DOMAIN


class ClimateControlCenterConfigFlow(ConfigFlow, domain=DOMAIN):
    """Create the configuration-only entry."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create an entry without enabling control."""
        if user_input is not None:
            return self.async_create_entry(title="Climate Control Center", data={})
        return self.async_show_form(step_id="user")
