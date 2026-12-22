import pytest

from atc_fleet.codec import (
    CodecError, MTU_EXCHANGE, encode_bthome_bindkey, encode_comfort,
    encode_name, encode_xiaomi_keys, parse_bthome_bindkey, parse_comfort,
    parse_name, validate_name,
)
from tests.fixtures.atc_example import COMFORT_REPLY, NAME_REPLY


def test_comfort_fixture():
    assert parse_comfort(COMFORT_REPLY) == {
        "temp_lo_c": 21.0, "temp_hi_c": 26.0, "humi_lo_pct": 30.0, "humi_hi_pct": 60.0}


def test_comfort_roundtrip_with_overlay():
    cur = parse_comfort(COMFORT_REPLY)
    out = encode_comfort(cur, {"temp_hi_c": 25.5})
    assert parse_comfort(out)["temp_hi_c"] == 25.5
    assert encode_comfort(cur, {}) == COMFORT_REPLY


def test_name_fixture_and_encode():
    assert parse_name(NAME_REPLY) == "ATC_DDEEFF"
    assert encode_name("ATC_DDEEFF") == NAME_REPLY
    assert parse_name(b"\x01") == ""  # default name


def test_name_validation():
    validate_name("ATC_DDEEFF", 0x59)
    with pytest.raises(CodecError):
        validate_name("x" * 19, 0x59)
    with pytest.raises(CodecError):
        validate_name("", 0x59)


def test_bthome_bindkey():
    key = "00112233445566778899aabbccddeeff"
    out = encode_bthome_bindkey(key)
    assert out == b"\x18" + bytes.fromhex(key)
    assert parse_bthome_bindkey(bytes([0x18]) + bytes.fromhex(key)) == key
    with pytest.raises(CodecError):
        encode_bthome_bindkey("abcd")
    with pytest.raises(CodecError):
        encode_bthome_bindkey("00" * 16)  # all-zero = unset sentinel, never a usable key


def test_xiaomi_keys_block_and_mtu():
    token = "00112233445566778899aabb"
    bind = "00112233445566778899aabbccddeeff"
    out = encode_xiaomi_keys(token, bind)
    assert out[0] == 0x12 and len(out) == 29
    assert out[1:13] == bytes.fromhex(token) and out[13:] == bytes.fromhex(bind)
    assert MTU_EXCHANGE == b"\x71\x20"
    with pytest.raises(CodecError):
        encode_xiaomi_keys("abcd", bind)
