import struct

import pytest

from atc_fleet.codec import (
    CodecError, parse_devinfo, parse_flash_id, parse_i2c_scan,
    parse_internal_addrs, parse_sensor_id, service_names,
)
from atc_fleet.commands import REGISTRY


def devinfo_reply(hw=4, sw=0x5900, s1=1, s2=0, services=0xB0, bsensors=0, revision=0):
    return bytes([0x00, revision]) + struct.pack("<HHHI", hw, sw, (s2 << 8) | s1, services) + struct.pack("<I", bsensors)


def test_parse_devinfo():
    d = parse_devinfo(devinfo_reply())
    assert d["revision"] == 0
    assert d["hw_version"] == 4
    assert d["sw_version"] == 0x5900
    assert d["sensor1"] == 1 and d["sensor2"] == 0
    assert d["services"] == 0xB0
    assert d["services_named"] == ["history", "screen", "ths"]
    assert d["bsensors"] == 0


def test_parse_devinfo_short_bsensors_absent():
    data = bytes([0x00, 0]) + struct.pack("<HHHI", 4, 0x5100, 2, 0x80)
    d = parse_devinfo(data)
    assert d["bsensors"] is None
    assert d["services_named"] == ["ths"]


def test_parse_devinfo_too_short_raises():
    with pytest.raises(CodecError):
        parse_devinfo(b"\x00\x00\x04")


def test_service_names_order():
    assert service_names(0) == []
    assert service_names(1 << 14) == ["th_trg"]


def test_parse_internal_addrs():
    # sensor SHT addr 0x70<<1, lcd 0x3C<<1, rtc 0
    d = parse_internal_addrs(bytes([0x02, 0xE0, 0x78, 0x00]))
    assert d == {"sensor_i2c": 0x70, "lcd_i2c": 0x3C, "rtc_i2c": None}
    d2 = parse_internal_addrs(bytes([0x02, 0x00, 0x00]))
    assert d2 == {"sensor_i2c": None, "lcd_i2c": None, "rtc_i2c": None}


def test_parse_sensor_and_flash_ids():
    assert parse_sensor_id(bytes([0x05]) + struct.pack("<I", 0x12345678)) == 0x12345678
    assert parse_flash_id(bytes([0x06, 0xEF, 0x40, 0x18])) == "ef4018"


def test_parse_i2c_scan():
    # wire bytes are left-shifted addresses (0x70<<1, 0x3C<<1)
    assert parse_i2c_scan(bytes([0x03, 0xE0, 0x78, 0x00])) == [0x70, 0x3C]


def test_registry_info_sections():
    for sec in ("devinfo", "internal_addrs", "sensor_id", "flash_id", "i2c_scan"):
        assert sec in REGISTRY
    assert REGISTRY["devinfo"].cmd_id == 0x00
