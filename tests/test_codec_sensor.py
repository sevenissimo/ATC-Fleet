import struct

import pytest

from atc_fleet.codec import (
    CodecError, encode_sensor_cfg, parse_sensor_cfg, sensor_defaults_match,
)


def sensor_reply(temp_k=65536, humi_k=65536, temp_z=0, humi_z=0, sid=0x1234, addr=0xE0, sentype=1):
    # [25][temp_k u32][humi_k u32][temp_z i16][humi_z i16][id u32][i2c addr][sentype]
    return (bytes([0x25]) + struct.pack("<IIhhI", temp_k, humi_k, temp_z, humi_z, sid)
            + bytes([addr, sentype]))


def test_parse_sensor_cfg_display_units():
    d = parse_sensor_cfg(sensor_reply())
    assert d["temp_k_stored"] == 65536 and d["humi_k_stored"] == 65536
    assert d["temp_k"] == 655.36 and d["humi_k"] == 655.36
    assert d["temp_z_c"] == 0.0 and d["humi_z_pct"] == 0.0
    assert d["_id"] == 0x1234 and d["_i2c_addr"] == 0xE0 and d["_sentype"] == 1


def test_parse_sensor_cfg_short_reply_no_sentype():
    data = bytes([0x25]) + struct.pack("<IIhhI", 65536, 65536, -40, 60, 0) + bytes([0x88])
    d = parse_sensor_cfg(data)
    assert d["temp_z_c"] == -0.4 and d["humi_z_pct"] == 0.6
    assert d["_sentype"] is None


def test_parse_sensor_cfg_too_short_raises():
    with pytest.raises(CodecError):
        parse_sensor_cfg(b"\x25\x01\x02")


def test_encode_sensor_cfg_no_overlay_exact_set_payload():
    cur = parse_sensor_cfg(sensor_reply())
    out = encode_sensor_cfg(cur, {})
    expected = bytes([0x25]) + struct.pack("<IIhh", 65536, 65536, 0, 0)
    assert out == expected  # set payload: cmd + 12 coef bytes, no id/addr


def test_encode_sensor_cfg_overlay_roundtrip():
    cur = parse_sensor_cfg(sensor_reply())
    out = encode_sensor_cfg(cur, {"temp_z_c": -0.4, "humi_z_pct": 1.25})
    again = parse_sensor_cfg(out + struct.pack("<I", 0x1234) + bytes([0xE0, 1]))
    assert again["temp_z_c"] == -0.4 and again["humi_z_pct"] == 1.25
    assert again["temp_k_stored"] == 65536  # undeclared fields preserved


def test_parse_sensor_cfg_accepts_026_headed_reply():
    # 0x26 (reset-to-default) replies carry the same coef layout headed 0x26
    data = bytes([0x26]) + sensor_reply()[1:]
    d = parse_sensor_cfg(data)
    assert d["temp_k_stored"] == 65536


def test_encode_sensor_cfg_out_of_range_raises_codec_error():
    cur = parse_sensor_cfg(sensor_reply())
    with pytest.raises(CodecError):
        encode_sensor_cfg(cur, {"temp_k": 999999999.0})
    with pytest.raises(CodecError):
        encode_sensor_cfg(cur, {"temp_z_c": 9999.0})


def test_sensor_defaults_match():
    stored = {"temp_k_stored": 65536, "humi_k_stored": 65536, "temp_z_stored": 0, "humi_z_stored": 0}
    assert sensor_defaults_match(stored, dict(stored)) is True
    other = dict(stored, temp_z_stored=10)
    assert sensor_defaults_match(stored, other) is False
