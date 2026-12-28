"""Diagnostics must not leak serial numbers or network settings: users attach them to public issues."""

from custom_components.rct_stream.diagnostics import REDACTED, redact_values


def test_private_values_are_redacted() -> None:
    private = [
        "inverter_sn",
        "android_description",
        "battery.bms_sn",
        "battery_placeholder[0].bms_sn",
        "battery.module_sn[0]",
        "battery.module_sn[6]",
        "wifi.ip",
        "wifi.gateway",
        "wifi.password",
        "wifi.connected_ap_ssid",
        "wifi.sockb_ip",
        "net.slave_data",
        "logger.error_log_time_stamp",
    ]
    public = ["battery.soc", "svnversion", "svnversion_factory", "battery.stack_cycles[0]", "parameter_file"]
    result = redact_values(dict.fromkeys(private + public, "secret"))
    assert {name for name, value in result.items() if value == REDACTED} == set(private)
    assert result["battery.soc"] == "'secret'"
