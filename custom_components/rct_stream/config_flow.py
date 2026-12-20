"""Config flow: host and port, the serial number identifies the inverter."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT
from homeassistant.core import callback

from .client import MultipleInvertersError, async_probe
from .const import CONF_ALLOW_WRITE, DEFAULT_NAME, DEFAULT_PORT, DOMAIN

_LOGGER = logging.getLogger(__name__)


class RctStreamConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up an inverter."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> RctStreamOptionsFlow:
        return RctStreamOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                info = await async_probe(user_input[CONF_HOST], user_input[CONF_PORT])
            except MultipleInvertersError as ex:
                _LOGGER.warning(
                    "%s:%s answered with %d different serial numbers, not set up",
                    user_input[CONF_HOST],
                    user_input[CONF_PORT],
                    len(ex.serials),
                )
                errors["base"] = "multiple_inverters"
            except (OSError, TimeoutError) as ex:
                _LOGGER.debug("Probe of %s failed: %r", user_input[CONF_HOST], ex)
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(info["inverter_sn"])
                self._abort_if_unique_id_configured(
                    updates={CONF_HOST: user_input[CONF_HOST], CONF_PORT: user_input[CONF_PORT]}
                )
                return self.async_create_entry(
                    title=user_input[CONF_NAME],
                    data={CONF_HOST: user_input[CONF_HOST], CONF_PORT: user_input[CONF_PORT]},
                )

        defaults = user_input or {}
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, "")): str,
                vol.Required(CONF_PORT, default=defaults.get(CONF_PORT, DEFAULT_PORT)): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=65535)
                ),
                vol.Required(CONF_NAME, default=defaults.get(CONF_NAME, DEFAULT_NAME)): str,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)


class RctStreamOptionsFlow(OptionsFlowWithReload):
    """Options; the entry is reloaded after a change, so the entities follow at once."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        schema = vol.Schema(
            {
                vol.Required(CONF_ALLOW_WRITE, default=self.config_entry.options.get(CONF_ALLOW_WRITE, False)): bool,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
