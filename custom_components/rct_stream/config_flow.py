"""Config flow: host and port, the serial number identifies the inverter."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT

from .client import MultipleInvertersError, async_probe
from .const import DEFAULT_NAME, DEFAULT_PORT, DOMAIN

_LOGGER = logging.getLogger(__name__)


class RctStreamConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up an inverter."""

    VERSION = 1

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
