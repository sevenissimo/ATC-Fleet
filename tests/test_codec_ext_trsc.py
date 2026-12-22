import struct

import pytest

from atc_fleet.codec import (
    CodecError, encode_extdata, encode_trsc, parse_extdata, parse_trsc,
)


def test_trsc_roundtrip():
    reply = bytes([0x21]) + struct.pack("<I", 3600) + bytes.fromhex("ffeeddccbbaa")
    d = parse_trsc(reply)
    assert d["interval_s"] == 3600
    assert d["mac"] == "AA:BB:CC:DD:EE:FF"  # wire bytes are reversed
    assert encode_trsc(3600, "AA:BB:CC:DD:EE:FF") == reply


def test_extdata_lywsd03_format():
    reply = bytes([0x22]) + struct.pack("<hhHB", 235, 7, 60, 0)
    d = parse_extdata(reply, hw_id=0)
    assert d == {"big": 23.5, "small": 7, "valid_s": 60, "flags": 0}
    assert encode_extdata(23.5, 7, 60, 0) == reply


def test_extdata_range_validation():
    with pytest.raises(CodecError):
        encode_extdata(99999.0, 0, 60)
    with pytest.raises(CodecError):
        parse_extdata(bytes([0x22]) + struct.pack("<hhHB", 1, 2, 3, 4), hw_id=9)  # MJWSD05 class refused
