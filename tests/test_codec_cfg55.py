import pytest

from atc_fleet.codec import CodecError, decode_hw_id, encode_cfg55, parse_cfg55, rf_code, rf_label
from tests.fixtures.atc_example import CFG55_REPLY


def test_parse_fw59_fixture():
    cfg = parse_cfg55(CFG55_REPLY)
    assert cfg["_ver"] == 0x59
    assert cfg["_hw_id"] == 4
    assert cfg["advertising_type"] == "bthome"
    assert cfg["advertising_interval_ms"] == 2500
    assert cfg["measure_interval"] == 4
    assert cfg["rf_tx_power_dbm"] == 0.04
    assert cfg["rf_tx_supply"] == "vant"
    assert cfg["connect_latency_ms"] == 1000
    assert cfg["lcd_min_step_s"] == pytest.approx(49 * 0.05)
    assert cfg["memo_averaging"] == 180
    assert cfg["adv_interval_delay"] == 10  # flg3 low nibble of byte 4 (0x0a)
    assert cfg["event_adv_cnt"] == 6  # byte 5


def test_roundtrip_no_overlay_is_byte_identical():
    # Set payload = cmd + cfg struct WITHOUT the version byte that only
    # the get-reply carries (firmware: memcpy(&cfg, &req->dat[1], len)).
    cfg = parse_cfg55(CFG55_REPLY)
    assert encode_cfg55(cfg, {}) == CFG55_REPLY[:1] + CFG55_REPLY[2:]


def test_set_payload_has_no_version_byte():
    cfg = parse_cfg55(CFG55_REPLY)
    out = encode_cfg55(cfg, {})
    assert out[0] == 0x55
    assert out[1] == CFG55_REPLY[2]  # flg, not ver (0x59)


def test_overlay_rf_power_changes_only_byte8():
    cfg = parse_cfg55(CFG55_REPLY)
    out = encode_cfg55(cfg, {"rf_tx_power_dbm": -5.03, "rf_tx_supply": "vant"})
    assert out[7] == 150  # rf byte in set payload (no version byte)
    assert out[:7] == (CFG55_REPLY[:1] + CFG55_REPLY[2:])[:7]
    assert out[8:] == (CFG55_REPLY[:1] + CFG55_REPLY[2:])[8:]


def test_temp_offset_rejected_on_fw_ge_0x47():
    cfg = parse_cfg55(CFG55_REPLY)
    with pytest.raises(CodecError):
        encode_cfg55(cfg, {"temp_offset_c": -0.4})


def test_pre_0x47_offsets_parse_and_encode():
    # ver 0x46, flg=0x87, flg2=0x10, temp_off=-4 (0xfc), humi_off=6, adv=40, meas=4,
    # rf=169, lat=49, lcd=49, hver=4, memo=60
    reply = bytes([0x55, 0x46, 0x87, 0x10, 0xFC, 6, 40, 4, 169, 49, 49, 4, 60])
    cfg = parse_cfg55(reply)
    assert cfg["temp_offset_c"] == pytest.approx(-0.4)
    assert cfg["humi_offset_c"] == pytest.approx(0.6)
    assert encode_cfg55(cfg, {}) == reply[:1] + reply[2:]
    out = encode_cfg55(cfg, {"temp_offset_c": 0.5})
    assert out[3] == 5


def test_pre_0x20_short_layout_roundtrips_without_hw_memo():
    # ver 0x19: flg, flg2, offs, adv, meas, rf, lat, lcd  (10 bytes total incl cmd+ver)
    reply = bytes([0x55, 0x19, 0x83, 0x00, 0xFF, 0x02, 80, 4, 191, 9])
    cfg = parse_cfg55(reply)
    assert "memo_averaging" not in cfg
    assert encode_cfg55(cfg, {}) == reply[:1] + reply[2:]


def test_truncated_and_wrong_cmd_raise():
    with pytest.raises(CodecError):
        parse_cfg55(b"\x55\x59\x01")
    with pytest.raises(CodecError):
        parse_cfg55(b"\x20" + CFG55_REPLY[1:])


def test_rf_table_exact_match_only():
    assert rf_code("vant", 0.04) == 169
    assert rf_code("vbat", 3.23) == 23
    assert rf_label(191) == ("vant", 3.01)
    with pytest.raises(ValueError):
        rf_code("vant", 0.05)
    with pytest.raises(ValueError):
        rf_label(42)


def test_decode_hw_id_variants():
    assert decode_hw_id(0x59, 0x31, 0x04) == 4
    assert decode_hw_id(0x40, 0x83, 0x0F) == 16 + 3  # old extended id (ble_ota selftest vector)
    assert decode_hw_id(0x40, None, None) is None


def test_advertising_interval_validation():
    cfg = parse_cfg55(CFG55_REPLY)
    with pytest.raises(CodecError):
        encode_cfg55(cfg, {"advertising_interval_ms": 99999})


def test_unknown_advertising_type_value_rejected():
    cfg = parse_cfg55(CFG55_REPLY)
    with pytest.raises(CodecError, match="advertising_type"):
        encode_cfg55(cfg, {"advertising_type": "bthomee"})


def test_screen_off_overlay_rejected_below_0x43():
    reply = bytes([0x55, 0x40, 0x87, 0x10, 0, 0, 40, 4, 169, 49, 49, 4, 60])
    cfg = parse_cfg55(reply)
    with pytest.raises(CodecError):
        encode_cfg55(cfg, {"screen_off": True})
    # but bit preserved when overlay is empty
    assert encode_cfg55(cfg, {}) == reply[:1] + reply[2:]
