"""Identity codecs. Staged Mi-key framing pinned by the Task 1 read-only spike:
frames headed by block id 0x10..0x14, byte1 of first frame = total block
length, data from byte2, later chunks append until accumulated == total;
completion = end marker [0x14][0x00].
"""

import pytest

from atc_fleet.codec import (
    CodecError, MiBlockAccumulator, encode_mac_clean, encode_mac_set,
    encode_pin, parse_mac_reply, validate_pin_str,
)

MAC = "AA:BB:CC:DD:EE:FF"


def test_mac_reply_and_set_roundtrip():
    # reply: [0x10][08][mac reversed][rand2]
    reply = bytes([0x10, 8]) + bytes.fromhex("ffeeddccbbaa") + bytes([0x11, 0x22])
    d = parse_mac_reply(reply)
    assert d == {"mac": MAC, "rand": "1122"}
    assert encode_mac_set(MAC, "1122") == bytes([0x10, 8]) + bytes.fromhex("ffeeddccbbaa1122")
    assert encode_mac_set(MAC) == bytes([0x10, 6]) + bytes.fromhex("ffeeddccbbaa")


def test_mac_clean_and_validation():
    assert encode_mac_clean() == b"\x10\x00"
    with pytest.raises(CodecError):
        encode_mac_set("AA:BB:CC")
    with pytest.raises(CodecError):
        encode_mac_set("A:BB:CC:DD:EE:FF")  # single-digit group rejected
    with pytest.raises(CodecError):
        encode_mac_set(MAC, "zz")
    with pytest.raises(CodecError):
        parse_mac_reply(b"\x10\x08\x01")


def test_pin_codec_and_validation():
    assert encode_pin(123456) == bytes.fromhex("7040e20100")
    assert validate_pin_str("012345") == 12345
    assert validate_pin_str("000000") == 0
    for bad in ("12345", "1234567", "12a456", ""):
        with pytest.raises(CodecError):
            validate_pin_str(bad)


def _chunk(cmd, total, data):
    return bytes([cmd, total]) + data


def test_mi_accumulator_spike_sequence():
    acc = MiBlockAccumulator()
    frames = [
        _chunk(0x10, 8, b"\xaa" * 8),
        _chunk(0x11, 20, b"A" * 18), _chunk(0x11, 2, b"BC"),
        _chunk(0x12, 28, b"T" * 18), _chunk(0x12, 10, b"U" * 10),
        _chunk(0x13, 4, b"CFG!"),
        _chunk(0x14, 28, b"D" * 18), _chunk(0x14, 10, b"E" * 10),
        _chunk(0x14, 4, b"F" * 4),
    ]
    for f in frames:
        assert acc.feed(f) is False
    assert acc.feed(bytes([0x14, 0x00])) is True  # end marker
    assert acc.blocks[0x10] == b"\xaa" * 8
    assert acc.blocks[0x11] == b"A" * 18 + b"BC"
    assert acc.blocks[0x12] == b"T" * 18 + b"U" * 10
    assert acc.blocks[0x13] == b"CFG!"
    # deleted-keys blocks (0x14): last complete block wins in `blocks`, all kept in `all_blocks`
    assert acc.all_blocks[0x14][0] == b"D" * 18 + b"E" * 10
    assert len(acc.all_blocks[0x14]) == 2


def test_mi_accumulator_garbage_raises():
    acc = MiBlockAccumulator()
    with pytest.raises(CodecError):
        acc.feed(b"\x99\x01\x02")
