import struct

import pytest

from atc_fleet.codec import (
    CodecError, encode_clock_delta, encode_trg, parse_clock_delta, parse_trg,
)


def trg_reply(ver_shape="37", thr=2100, hm=5000, hst=-55, hm_hst=0, rpint=3600, rds=0x11, flg=0):
    if ver_shape == "37":
        return bytes([0x44]) + struct.pack("<hhhhHB", thr, hm, hst, hm_hst, rpint, rds) + bytes([flg])
    if ver_shape == "26":
        return bytes([0x44]) + struct.pack("<hhhhB", thr, hm, hst, hm_hst, flg)
    # pre-0x26: hysteresis already in x0.1 units (i8)
    return bytes([0x44]) + struct.pack("<hhbbB", thr, hm, hst, hm_hst, flg)


def test_parse_trg_v37():
    d = parse_trg(trg_reply("37"), ver=0x40)
    assert d["temp_threshold_c"] == 21.0 and d["humidity_threshold_pct"] == 50.0
    assert d["temp_hysteresis_c"] == -0.55
    assert d["reed_report_s"] == 3600
    assert d["reed_mode"] == "switch"  # rds 0x11: mode1 + invert(0x10)
    assert d["reed_invert"] is True
    assert d["_flg"] == 0


def test_parse_trg_v26_no_reed_fields():
    d = parse_trg(trg_reply("26"), ver=0x30)
    assert d["temp_hysteresis_c"] == -0.55
    assert "reed_mode" not in d


def test_parse_trg_pre26_tenths():
    d = parse_trg(trg_reply("old", hst=-50, hm_hst=10), ver=0x20)
    assert d["temp_hysteresis_c"] == -5.0 and d["humidity_hysteresis_pct"] == 1.0


def test_encode_trg_v37_roundtrip():
    cur = parse_trg(trg_reply("37"), ver=0x40)
    out = encode_trg(cur, {}, ver=0x40)
    assert out == trg_reply("37")[:-1]  # set payload has no flg byte
    out2 = encode_trg(cur, {"temp_threshold_c": 22.5, "reed_mode": "counter",
                            "reed_invert": False}, ver=0x40)
    assert struct.unpack_from("<h", out2, 1)[0] == 2250
    assert out2[11] == 2  # mode counter, no invert


def test_encode_trg_v26_shape():
    cur = parse_trg(trg_reply("26"), ver=0x30)
    cur["_ver"] = 0x30
    out = encode_trg(cur, {}, ver=0x30)
    assert len(out) == 9 and out == trg_reply("26")[:-1]


def test_encode_trg_pre26_shape():
    cur = parse_trg(trg_reply("old", hst=-50, hm_hst=10), ver=0x20)
    out = encode_trg(cur, {}, ver=0x20)
    assert len(out) == 7


def test_encode_trg_preserves_unmodeled_rds_bits():
    # rds byte: mode1=1, mode2=2 (bits2-3), invert2 (0x20) set; overlay changes only mode1
    cur = parse_trg(trg_reply("37", rds=0x29), ver=0x40)
    assert cur["_rds_raw"] == 0x29
    out = encode_trg(cur, {"reed_mode": "counter"}, ver=0x40)
    assert out[11] == 0x2A  # mode1=2, mode2/invert2 preserved, invert1 stays 0


def test_encode_trg_out_of_range_raises_codec_error():
    cur = parse_trg(trg_reply("37"), ver=0x40)
    with pytest.raises(CodecError):
        encode_trg(cur, {"temp_threshold_c": 9999.0}, ver=0x40)


def test_clock_delta_roundtrip():
    reply = bytes([0x24]) + struct.pack("<I", 16000000 - 120)
    assert parse_clock_delta(reply) == -120
    assert encode_clock_delta(-120) == bytes([0x24]) + struct.pack("<h", -120)
    with pytest.raises(CodecError):
        parse_clock_delta(b"\x24\x01")
