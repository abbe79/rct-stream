"""Config flow tests."""

from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.rct_stream.client import MultipleInvertersError
from custom_components.rct_stream.const import DOMAIN

INPUT = {CONF_HOST: "192.0.2.1", CONF_PORT: 8899, CONF_NAME: "Inverter"}
PROBE = "custom_components.rct_stream.config_flow.async_probe"


async def test_success(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    with (
        patch(PROBE, return_value={"inverter_sn": "TEST000000000"}),
        patch("custom_components.rct_stream.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Inverter"
    assert result["data"] == {CONF_HOST: "192.0.2.1", CONF_PORT: 8899}
    assert result["result"].unique_id == "TEST000000000"


async def test_cannot_connect(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch(PROBE, side_effect=TimeoutError):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_already_configured_updates_host(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id="TEST000000000", data={CONF_HOST: "192.0.2.9", CONF_PORT: 8899})
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with (
        patch(PROBE, return_value={"inverter_sn": "TEST000000000"}),
        patch("custom_components.rct_stream.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_HOST] == "192.0.2.1"


@pytest.mark.parametrize("port", [0, 65536, 70000])
async def test_invalid_port_is_rejected_by_the_form(hass: HomeAssistant, port: int) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch(PROBE) as probe, pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(result["flow_id"], {**INPUT, CONF_PORT: port})
    probe.assert_not_called()


async def test_multiple_inverters(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    with patch(PROBE, side_effect=MultipleInvertersError({"TEST000000000", "TEST000000001"})):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "multiple_inverters"}
