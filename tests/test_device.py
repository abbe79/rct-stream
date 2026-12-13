"""Device details from the serial number."""

from custom_components.rct_stream.device import hardware_revision, model_from_serial


def test_model_from_serial():
    assert model_from_serial("0065B4020000") == "Power Storage DC 10.0"
    assert model_from_serial("0066A2400000") == "Power Inverter 4.0"
    assert model_from_serial("0181A1900000") == "Power Battery Stack 1.9"
    # unknown series, known family
    assert model_from_serial("0065B9900000") == "Power Storage DC"
    assert model_from_serial("TEST") is None
    assert model_from_serial("") is None


def test_hardware_revision():
    assert hardware_revision("0065B4020000") == "B"
    assert hardware_revision("0065") is None
