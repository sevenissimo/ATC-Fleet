"""Pure encode/decode for pvvx ATC_MiThermometer GATT commands (0x55/0x20/0x01/0x18/0x12).

Wire formats follow the firmware structs (src/inc/app.h, cmd_parser.h) and
TelinkMiFlasher.html (CustomBlkParse / SendCustomConfig). Dicts use the YAML
inventory's human units; private ``_`` keys carry raw device state so
round-trips preserve bytes this tool does not model.
"""

from __future__ import annotations


class CodecError(ValueError):
    pass


# (code, supply, dBm) — transcribed from the TelinkMiFlasher RF TX power select.
RF_TABLE: list[tuple[int, str, float]] = [
    (63, "vbat", 10.46), (61, "vbat", 10.29), (58, "vbat", 10.01), (56, "vbat", 9.81),
    (53, "vbat", 9.48), (51, "vbat", 9.24), (49, "vbat", 8.97), (47, "vbat", 8.73),
    (45, "vbat", 8.44), (43, "vbat", 8.13), (41, "vbat", 7.79), (39, "vbat", 7.41),
    (37, "vbat", 7.02), (35, "vbat", 6.6), (33, "vbat", 6.14), (31, "vbat", 5.65),
    (29, "vbat", 5.13), (27, "vbat", 4.57), (25, "vbat", 3.94), (23, "vbat", 3.23),
    (191, "vant", 3.01), (189, "vant", 2.81), (187, "vant", 2.61), (185, "vant", 2.39),
    (182, "vant", 1.99), (180, "vant", 1.73), (178, "vant", 1.45), (176, "vant", 1.17),
    (174, "vant", 0.9), (172, "vant", 0.58), (169, "vant", 0.04), (168, "vant", -0.14),
    (164, "vant", -0.97), (162, "vant", -1.42), (160, "vant", -1.89), (158, "vant", -2.48),
    (156, "vant", -3.03), (154, "vant", -3.61), (152, "vant", -4.26), (150, "vant", -5.03),
    (148, "vant", -5.81), (146, "vant", -6.67), (144, "vant", -7.65), (142, "vant", -8.65),
    (140, "vant", -9.89), (138, "vant", -11.4), (136, "vant", -13.29), (134, "vant", -15.88),
    (132, "vant", -19.27), (130, "vant", -25.18),
]
_RF_BY_CODE = {code: (supply, dbm) for code, supply, dbm in RF_TABLE}
_RF_BY_LABEL = {(supply, dbm): code for code, supply, dbm in RF_TABLE}


def rf_code(supply: str, dbm: float) -> int:
    key = (supply.lower(), round(float(dbm), 2))
    try:
        return _RF_BY_LABEL[key]
    except KeyError:
        raise ValueError(f"no RF TX power code for {supply} {dbm} dBm (exact table value required)") from None


def rf_label(code: int) -> tuple[str, float]:
    try:
        return _RF_BY_CODE[code]
    except KeyError:
        raise ValueError(f"unknown RF TX power code {code}") from None


def decode_hw_id(ver: int, b10: int | None, b11: int | None) -> int | None:
    """Port of ble_ota.parse_cfg / CustomBlkParse HW-id decoding."""
    if b11 is None:
        return None
    if ver >= 0x48:
        return b11
    hver = b11 & 0x87 if ver < 0x36 else b11
    hw = hver & 0x0F
    if hw == 0x0F:
        if b10 is None:
            return None
        return 16 + (b10 & 0x7F)
    return hw


ADV_TYPES = {0: "atc1441", 1: "custom", 2: "mijia", 3: "bthome"}
_ADV_CODES = {v: k for k, v in ADV_TYPES.items()}

_FLG_BITS = {
    "comfort_smiley": 0x04,
    "show_clock": 0x08,
    "temp_unit_fahrenheit": 0x10,
    "show_battery": 0x20,
    "tx_measures": 0x40,
    "lp_measures": 0x80,
}
_FLG2_BITS = {
    "adv_crypto": 0x08,
    "adv_flags": 0x10,
    "bt5phy": 0x20,
    "longrange": 0x40,
    "screen_off": 0x80,
}
_CFG55_KEYS = (
    set(_FLG_BITS) | set(_FLG2_BITS)
    | {"advertising_type", "smiley", "temp_offset_c", "humi_offset_c",
       "adv_interval_delay", "event_adv_cnt", "advertising_interval_ms",
       "measure_interval", "rf_tx_power_dbm", "rf_tx_supply",
       "connect_latency_ms", "lcd_min_step_s", "memo_averaging"}
)


def _s8(b: int) -> int:
    return b - 256 if b >= 128 else b


def parse_cfg55(data: bytes) -> dict:
    if len(data) < 10 or data[0] != 0x55:
        raise CodecError(f"bad 0x55 reply (len={len(data)})")
    ver, flg, flg2, b4, b5 = data[1], data[2], data[3], data[4], data[5]
    if ver < 0x05:
        raise CodecError(f"firmware version {ver:#x} too old / unknown layout")
    try:
        supply, dbm = rf_label(data[8])
    except ValueError as e:
        raise CodecError(str(e)) from e
    cfg: dict = {
        "_ver": ver,
        "_hw_id": decode_hw_id(ver, data[10] if len(data) >= 11 else None,
                               data[11] if len(data) >= 12 else None),
        "_flg": flg, "_flg2": flg2, "_b4": b4, "_b5": b5,
        "_b10": data[10] if len(data) >= 11 else None,
        "_b11": data[11] if len(data) >= 12 else None,
        "_trailing": bytes(data[13:]) if len(data) > 13 else b"",
        "_reply_len": len(data),
        "_adv_type_code": flg & 0x03,
        "advertising_type": ADV_TYPES[flg & 0x03],
        "smiley": flg2 & 0x07,
        "advertising_interval_ms": data[6] * 62.5,
        "measure_interval": data[7],
        "rf_tx_power_dbm": dbm,
        "rf_tx_supply": supply,
        "connect_latency_ms": (data[9] + 1) * 20,
    }
    for name, bit in _FLG_BITS.items():
        cfg[name] = bool(flg & bit)
    for name, bit in _FLG2_BITS.items():
        if name == "screen_off" and ver < 0x43:
            continue
        cfg[name] = bool(flg2 & bit)
    if ver < 0x47:
        cfg["temp_offset_c"] = _s8(b4) / 10.0
        cfg["humi_offset_c"] = _s8(b5) / 10.0
    else:
        cfg["adv_interval_delay"] = b4 & 0x0F
        cfg["event_adv_cnt"] = b5
    if len(data) >= 11:
        cfg["lcd_min_step_s"] = data[10] * 0.05
    if len(data) >= 13:
        cfg["memo_averaging"] = data[12]
    return cfg


def encode_cfg55(current: dict, overlay: dict) -> bytes:
    ver = current["_ver"]
    unknown = set(overlay) - _CFG55_KEYS
    if unknown:
        raise CodecError(f"unknown device_config keys: {sorted(unknown)}")
    if ver >= 0x47 and ({"temp_offset_c", "humi_offset_c"} & set(overlay)):
        raise CodecError("temp/humi offsets live in sensor config for fw >= 0x47, not in 0x55")
    if ver < 0x47 and ({"adv_interval_delay", "event_adv_cnt"} & set(overlay)):
        raise CodecError("adv_interval_delay/event_adv_cnt require fw >= 0x47")
    if ver < 0x43 and "screen_off" in overlay:
        raise CodecError("screen_off requires fw >= 0x43")

    merged = {k: v for k, v in current.items() if not k.startswith("_")}
    merged.update(overlay)

    flg = current["_flg"] & ~0x03
    if isinstance(merged["advertising_type"], str):
        if merged["advertising_type"] not in _ADV_CODES:
            raise CodecError(f"unknown advertising_type {merged['advertising_type']!r} "
                             f"(expected one of {sorted(_ADV_CODES)})")
        flg |= _ADV_CODES[merged["advertising_type"]]
    else:
        flg |= int(merged["advertising_type"]) & 0x03
    for name, bit in _FLG_BITS.items():
        flg = (flg | bit) if merged.get(name) else (flg & ~bit)

    flg2 = current["_flg2"] & ~0x07
    flg2 |= int(merged["smiley"]) & 0x07
    for name, bit in _FLG2_BITS.items():
        if name == "screen_off" and ver < 0x43:
            continue  # preserved from _flg2
        flg2 = (flg2 | bit) if merged.get(name) else (flg2 & ~bit)

    if ver < 0x47:
        def _off(v: float) -> int:
            n = round(float(v) * 10)
            if not -127 <= n <= 127:
                raise CodecError(f"offset {v} out of range -12.7..12.7")
            return n & 0xFF
        b4, b5 = _off(merged["temp_offset_c"]), _off(merged["humi_offset_c"])
    else:
        delay = int(merged["adv_interval_delay"])
        if not 0 <= delay <= 15:
            raise CodecError("adv_interval_delay must be 0..15")
        b4 = (current["_b4"] & 0xF0) | delay
        ev = int(merged["event_adv_cnt"])
        b5 = 5 if ev < 6 else ev
        if b5 > 255:
            raise CodecError("event_adv_cnt must be <= 255")

    adv_code = round(float(merged["advertising_interval_ms"]) / 62.5)
    if not 1 <= adv_code <= 160 or abs(adv_code * 62.5 - float(merged["advertising_interval_ms"])) > 1e-9:
        raise CodecError("advertising_interval_ms must be a multiple of 62.5 in 62.5..10000")
    meas = int(merged["measure_interval"])
    if not 1 <= meas <= 255:
        raise CodecError("measure_interval must be 1..255")
    try:
        rf = rf_code(merged["rf_tx_supply"], merged["rf_tx_power_dbm"])
    except ValueError as e:
        raise CodecError(str(e)) from e
    lat_ms = float(merged["connect_latency_ms"])
    lat = round(lat_ms / 20) - 1
    cap = 49 if ver > 0x40 else 200
    if lat < 0 or lat > cap or abs((lat + 1) * 20 - lat_ms) > 1e-9:
        raise CodecError(f"connect_latency_ms must be 20*(n+1) with n<= {cap}")

    # Set payload has NO version byte: firmware does
    # memcpy(&cfg, &req->dat[1], len) starting at flg. The version byte
    # exists only in the get-reply (parse_cfg55).
    out = bytearray([0x55, flg, flg2, b4, b5, adv_code, meas, rf, lat])
    if current["_reply_len"] >= 11:
        lcd_ms = float(merged["lcd_min_step_s"])
        lcd = round(lcd_ms / 0.05)
        if not 10 <= lcd <= 255 or abs(lcd * 0.05 - lcd_ms) > 1e-9:
            raise CodecError("lcd_min_step_s must be 0.5..12.75 in 0.05 steps")
        out.append(lcd)
    if current["_reply_len"] >= 12:
        out.append(current["_b11"] if current["_b11"] is not None else 0x80)
    if current["_reply_len"] >= 13:
        memo = int(merged["memo_averaging"])
        if not 0 <= memo <= 255:
            raise CodecError("memo_averaging must be 0..255")
        out.append(memo)
    out += current["_trailing"]
    return bytes(out)


def _hex16(s: str, nbytes: int, what: str) -> bytes:
    try:
        b = bytes.fromhex(s)
    except (ValueError, TypeError) as e:
        raise CodecError(f"{what} must be {nbytes * 2} hex chars") from e
    if len(b) != nbytes:
        raise CodecError(f"{what} must be {nbytes * 2} hex chars ({nbytes} bytes)")
    return b


def parse_comfort(data: bytes) -> dict:
    if len(data) < 9 or data[0] != 0x20:
        raise CodecError("bad 0x20 reply")
    import struct
    lo_t, hi_t, lo_h, hi_h = struct.unpack_from("<hhhh", data, 1)
    return {"temp_lo_c": lo_t / 100, "temp_hi_c": hi_t / 100,
            "humi_lo_pct": lo_h / 100, "humi_hi_pct": hi_h / 100}


def encode_comfort(current: dict, overlay: dict) -> bytes:
    import struct
    merged = {**current, **overlay}
    return b"\x20" + struct.pack("<hhhh", *[round(float(merged[k]) * 100) for k in
                                            ("temp_lo_c", "temp_hi_c", "humi_lo_pct", "humi_hi_pct")])


def parse_name(data: bytes) -> str:
    if not data or data[0] != 0x01:
        raise CodecError("bad 0x01 reply")
    return data[1:].decode("utf-8", "replace")


def encode_name(name: str) -> bytes:
    return b"\x01" + name.encode("utf-8")


def validate_name(name: str, ver: int) -> None:
    limit = 18 if ver >= 0x14 else 10
    if not 1 <= len(name) <= limit:
        raise CodecError(f"device name must be 1..{limit} chars (got {len(name)})")


def encode_bthome_bindkey(hexstr: str) -> bytes:
    raw = _hex16(hexstr, 16, "bthome_bindkey")
    if raw == b"\x00" * 16:
        raise CodecError("bthome_bindkey is all-zero (unset sentinel, not a usable key)")
    return b"\x18" + raw


def parse_bthome_bindkey(data: bytes) -> str:
    if not data or data[0] != 0x18 or len(data) < 17:
        raise CodecError("bad 0x18 reply")
    return data[1:17].hex()


def encode_xiaomi_keys(token_hex: str, bind_hex: str) -> bytes:
    return b"\x12" + _hex16(token_hex, 12, "xiaomi_token") + _hex16(bind_hex, 16, "xiaomi_bindkey")


MTU_EXCHANGE = b"\x71\x20"

# dev_services_t bit order (firmware src/inc/cmd_parser.h)
SERVICE_BITS: dict[str, int] = {
    name: 1 << i for i, name in enumerate([
        "ota", "ota_ext", "pincode", "bindkey", "history", "screen",
        "long_range", "ths", "rds", "key", "out_pins", "inp_pins",
        "time_adj", "hadr_clock", "th_trg",
    ])
}


def service_names(mask: int) -> list[str]:
    return [name for name, bit in SERVICE_BITS.items() if mask & bit]


def parse_devinfo(data: bytes) -> dict:
    import struct
    if len(data) < 12 or data[0] != 0x00:
        raise CodecError(f"bad 0x00 reply (len={len(data)})")
    hw, sw, spec, services = struct.unpack_from("<HHHI", data, 2)
    return {
        "revision": data[1],
        "hw_version": hw,
        "sw_version": sw,
        "sensor1": spec & 0xFF,
        "sensor2": (spec >> 8) & 0xFF,
        "services": services,
        "services_named": service_names(services),
        "bsensors": struct.unpack_from("<I", data, 12)[0] if len(data) >= 16 else None,
    }


def parse_internal_addrs(data: bytes) -> dict:
    if len(data) < 3 or data[0] != 0x02:
        raise CodecError("bad 0x02 reply")

    def _addr(b: int) -> int | None:
        return (b >> 1) if b else None

    out = {"sensor_i2c": _addr(data[1]), "lcd_i2c": _addr(data[2]), "rtc_i2c": None}
    if len(data) >= 4:
        out["rtc_i2c"] = _addr(data[3])
    return out


def parse_sensor_id(data: bytes) -> int:
    import struct
    if len(data) < 5 or data[0] != 0x05:
        raise CodecError("bad 0x05 reply")
    return struct.unpack_from("<I", data, 1)[0]


def parse_flash_id(data: bytes) -> str:
    if len(data) < 4 or data[0] != 0x06:
        raise CodecError("bad 0x06 reply")
    return data[1:4].hex()


def parse_sensor_cfg(data: bytes) -> dict:
    import struct
    if len(data) < 14 or data[0] not in (0x25, 0x26):
        raise CodecError(f"bad sensor-cfg reply (len={len(data)}, head={data[0] if data else None})")
    temp_k, humi_k, temp_z, humi_z, sid = struct.unpack_from("<IIhhI", data, 1)
    return {
        "temp_k_stored": temp_k, "humi_k_stored": humi_k,
        "temp_z_stored": temp_z, "humi_z_stored": humi_z,
        "temp_k": temp_k / 100.0, "humi_k": humi_k / 100.0,
        "temp_z_c": temp_z / 100.0, "humi_z_pct": humi_z / 100.0,
        "_id": sid,
        "_i2c_addr": data[17] if len(data) >= 18 else None,
        "_sentype": data[18] if len(data) >= 19 else None,
    }


def encode_sensor_cfg(current: dict, overlay: dict) -> bytes:
    import struct
    merged = {k: v for k, v in current.items() if not k.startswith("_")}
    merged.update(overlay)
    tk = round(float(merged["temp_k"]) * 100)
    hk = round(float(merged["humi_k"]) * 100)
    tz = round(float(merged["temp_z_c"]) * 100)
    hz = round(float(merged["humi_z_pct"]) * 100)
    if not (0 < tk <= 0xFFFFFFFF and 0 < hk <= 0xFFFFFFFF):
        raise CodecError("sensor k coefficients out of u32 range (must be > 0)")
    if not (-32768 <= tz <= 32767 and -32768 <= hz <= 32767):
        raise CodecError("sensor z offsets out of i16 range")
    return bytes([0x25]) + struct.pack("<IIhh", tk, hk, tz, hz)


def sensor_defaults_match(captured_stored: dict, expected_stored: dict) -> bool:
    keys = ("temp_k_stored", "humi_k_stored", "temp_z_stored", "humi_z_stored")
    return all(captured_stored.get(k) == expected_stored.get(k) for k in keys)


REED_MODES = {0: "none", 1: "switch", 2: "counter", 3: "connect"}
_REED_CODES = {v: k for k, v in REED_MODES.items()}


def parse_trg(data: bytes, ver: int | None = None) -> dict:
    import struct
    if len(data) < 8 or data[0] != 0x44:
        raise CodecError(f"bad 0x44 reply (len={len(data)})")
    body = len(data) - 1  # webapp `len` semantics (after cmd)
    thr, hm = struct.unpack_from("<hh", data, 1)
    out: dict = {
        "temp_threshold_c": thr / 100.0,
        "humidity_threshold_pct": hm / 100.0,
    }
    if body >= 9:
        hst, hm_hst = struct.unpack_from("<hh", data, 5)
        out["temp_hysteresis_c"] = hst / 100.0
        out["humidity_hysteresis_pct"] = hm_hst / 100.0
        if body >= 12:
            rpint, rds = struct.unpack_from("<HB", data, 9)
            out["reed_report_s"] = rpint
            out["reed_mode"] = REED_MODES.get(rds & 3, "none")
            out["reed_invert"] = bool(rds & 0x10)
            out["_rds_raw"] = rds
            out["_flg"] = data[12] if len(data) >= 13 else 0
        else:
            out["_flg"] = data[9] if len(data) >= 10 else 0
    else:
        out["temp_hysteresis_c"] = _s8(data[5]) / 10.0
        out["humidity_hysteresis_pct"] = _s8(data[6]) / 10.0
        out["_flg"] = data[7]
    if ver is not None:
        out["_ver"] = ver
    return out


def encode_trg(current: dict, overlay: dict, ver: int) -> bytes:
    import struct
    merged = {k: v for k, v in current.items() if not k.startswith("_")}
    merged.update(overlay)
    thr = round(float(merged["temp_threshold_c"]) * 100)
    hm = round(float(merged["humidity_threshold_pct"]) * 100)
    for label, v in (("temp_threshold_c", thr), ("humidity_threshold_pct", hm)):
        if not -32768 <= v <= 32767:
            raise CodecError(f"trg.{label} out of i16 x0.01 range")
    if ver >= 0x37:
        hst = round(float(merged["temp_hysteresis_c"]) * 100)
        hm_hst = round(float(merged["humidity_hysteresis_pct"]) * 100)
        for label, v in (("temp_hysteresis_c", hst), ("humidity_hysteresis_pct", hm_hst)):
            if not -32768 <= v <= 32767:
                raise CodecError(f"trg.{label} out of i16 x0.01 range")
        rpint = int(merged.get("reed_report_s", 3600))
        if not 0 <= rpint <= 65535:
            raise CodecError("trg.reed_report_s out of u16 range")
        # Preserve unmodeled rds bits (mode2, invert2) from the live reply;
        # overlay only the modeled bits it actually declares.
        rds = int(current.get("_rds_raw", 0)) & 0xFF
        if "reed_mode" in overlay:
            mode_name = overlay["reed_mode"]
            if mode_name not in _REED_CODES:
                raise CodecError(f"unknown reed_mode {mode_name!r}")
            rds = (rds & ~0x03) | _REED_CODES[mode_name]
        if ver >= 0x39 and "reed_invert" in overlay:
            rds = (rds | 0x10) if overlay["reed_invert"] else (rds & ~0x10)
        return bytes([0x44]) + struct.pack("<hhhhHB", thr, hm, hst, hm_hst, rpint, rds)
    if ver >= 0x26:
        hst = round(float(merged["temp_hysteresis_c"]) * 100)
        hm_hst = round(float(merged["humidity_hysteresis_pct"]) * 100)
        if not (-32768 <= hst <= 32767 and -32768 <= hm_hst <= 32767):
            raise CodecError("trg hysteresis out of i16 x0.01 range")
        return bytes([0x44]) + struct.pack("<hhhh", thr, hm, hst, hm_hst)
    hst10 = round(float(merged["temp_hysteresis_c"]) * 10)
    hm_hst10 = round(float(merged["humidity_hysteresis_pct"]) * 10)
    if not (-128 <= hst10 <= 127 and -128 <= hm_hst10 <= 127):
        raise CodecError("trg hysteresis out of i8 x0.1 range (pre-0x26 shape)")
    return bytes([0x44]) + struct.pack("<hhbb", thr, hm, hst10, hm_hst10)


def parse_clock_delta(data: bytes) -> int:
    import struct
    if len(data) < 5 or data[0] != 0x24:
        raise CodecError("bad 0x24 reply")
    step = struct.unpack_from("<I", data, 1)[0]
    return step - 16000000


def encode_clock_delta(delta: int) -> bytes:
    import struct
    if not -32768 <= int(delta) <= 32767:
        raise CodecError("clock delta out of i16 range")
    return bytes([0x24]) + struct.pack("<h", int(delta))


def parse_trsc(data: bytes) -> dict:
    import struct
    if len(data) < 11 or data[0] != 0x21:
        raise CodecError("bad 0x21 reply")
    interval = struct.unpack_from("<I", data, 1)[0]
    mac_bytes = data[5:11]
    mac = ":".join(f"{b:02X}" for b in reversed(mac_bytes))
    return {"interval_s": interval, "mac": mac}


def encode_trsc(interval_s: int, mac: str) -> bytes:
    import struct
    parts = mac.upper().split(":")
    if len(parts) != 6:
        raise CodecError(f"bad MAC {mac!r}")
    try:
        rev = bytes(reversed([int(p, 16) for p in parts]))
    except ValueError as e:
        raise CodecError(f"bad MAC {mac!r}") from e
    return bytes([0x21]) + struct.pack("<I", int(interval_s)) + rev


EXTDATA_UNSUPPORTED_HW = {9, 12, 49, 62}


def parse_extdata(data: bytes, hw_id: int | None = None) -> dict:
    import struct
    if hw_id in EXTDATA_UNSUPPORTED_HW:
        raise CodecError(f"ext-data format for HW id {hw_id} not implemented")
    if len(data) < 8 or data[0] != 0x22:
        raise CodecError("bad 0x22 reply")
    big, small, vtime, flg = struct.unpack_from("<hhHB", data, 1)
    return {"big": big / 10.0, "small": small, "valid_s": vtime, "flags": flg}


def encode_extdata(big: float, small: int, valid_s: int, flags: int = 0) -> bytes:
    import struct
    big10 = round(float(big) * 10)
    if not -32768 <= big10 <= 32767:
        raise CodecError("ext-data big out of i16 x0.1 range")
    if not -32768 <= int(small) <= 32767:
        raise CodecError("ext-data small out of i16 range")
    if not 0 <= int(valid_s) <= 65535:
        raise CodecError("ext-data valid_s out of u16 range")
    return bytes([0x22]) + struct.pack("<hhHB", big10, int(small), int(valid_s), int(flags) & 0xFF)


def parse_measure(data: bytes) -> dict:
    """Standard 0x33 live-measure frame (webapp offsets)."""
    import struct
    if len(data) < 10 or data[0] != 0x33:
        raise CodecError(f"bad 0x33 measure frame (len={len(data)})")
    vbat, temp, humi, count = struct.unpack_from("<HhHH", data, 1)
    return {"vbat_mv": vbat, "temp_c": temp / 100.0, "humidity_pct": humi / 100.0,
            "count": count, "flags": data[9]}


def parse_memo_reply(data: bytes) -> dict | None:
    """0x35 record (13B), end marker (3B: cmd+count), else CodecError."""
    import struct
    if len(data) == 3 and data[0] == 0x35:
        return None
    if len(data) != 13 or data[0] != 0x35:
        raise CodecError(f"bad 0x35 memo reply (len={len(data)})")
    cnt, ts, temp, humi, vbat = struct.unpack_from("<HIhHH", data, 1)
    return {"count": cnt, "timestamp": ts, "temp_c": temp / 100.0,
            "humidity_pct": humi / 100.0, "battery_mv": vbat}


def _mac_bytes(mac: str) -> bytes:
    parts = mac.upper().split(":")
    if len(parts) != 6:
        raise CodecError(f"bad MAC {mac!r}")
    try:
        return bytes(int(p, 16) for p in parts)
    except ValueError as e:
        raise CodecError(f"bad MAC {mac!r}") from e


def parse_mac_reply(data: bytes) -> dict:
    if len(data) < 10 or data[0] != 0x10 or data[1] != 8:
        raise CodecError("bad 0x10 MAC reply")
    mac = ":".join(f"{b:02X}" for b in reversed(data[2:8]))
    return {"mac": mac, "rand": data[8:10].hex()}


def encode_mac_set(mac: str, rand: str | None = None) -> bytes:
    raw = _mac_bytes(mac)
    if rand is None:
        return bytes([0x10, 6]) + raw[::-1]
    try:
        rand_bytes = bytes.fromhex(rand)
    except ValueError as e:
        raise CodecError(f"bad rand MAC hex {rand!r}") from e
    if len(rand_bytes) != 2:
        raise CodecError("rand MAC must be 2 bytes (4 hex chars)")
    return bytes([0x10, 8]) + raw[::-1] + rand_bytes


def encode_mac_clean() -> bytes:
    return b"\x10\x00"


def encode_pin(value: int) -> bytes:
    import struct
    if not 0 <= int(value) <= 999999:
        raise CodecError("PIN out of range 0..999999")
    return bytes([0x70]) + struct.pack("<I", int(value))


def validate_pin_str(s: str) -> int:
    if len(s) != 6 or not s.isdigit():
        raise CodecError("PIN must be exactly 6 decimal digits")
    return int(s)


class MiBlockAccumulator:
    """Staged Mi-key readback accumulator (spike-pinned framing).

    Frames: [block_cmd][total_or_remaining][data...]. The first frame of
    a block carries the total block length in byte1; subsequent chunks
    append until accumulated == total. Completion is the end marker
    [0x14][0x00]. Repeated block ids (deleted-keys marks) accumulate
    into `all_blocks`; `blocks` keeps the last complete block per id.
    """

    def __init__(self):
        self.blocks: dict[int, bytes] = {}
        self.all_blocks: dict[int, list[bytes]] = {}
        self._cur_cmd: int | None = None
        self._cur_total = 0
        self._cur_data = bytearray()
        self.complete = False

    def feed(self, data: bytes) -> bool:
        if not data:
            raise CodecError("empty staged Mi frame")
        cmd = data[0]
        if cmd == 0x14 and len(data) == 2 and data[1] == 0:
            self.complete = True
            return True
        if cmd not in (0x10, 0x11, 0x12, 0x13, 0x14):
            raise CodecError(f"unexpected staged Mi frame cmd 0x{cmd:02x}")
        if len(data) < 2:
            raise CodecError("short staged Mi frame")
        if self._cur_cmd is None or cmd != self._cur_cmd:
            # first chunk of a new block: byte1 is the total length
            self._cur_cmd = cmd
            self._cur_total = data[1]
            self._cur_data = bytearray(data[2:])
        else:
            self._cur_data.extend(data[2:])
        if len(self._cur_data) >= self._cur_total:
            block = bytes(self._cur_data[: self._cur_total])
            self.blocks[cmd] = block
            self.all_blocks.setdefault(cmd, []).append(block)
            self._cur_cmd = None
            self._cur_data = bytearray()
            self._cur_total = 0
        return self.complete


def parse_i2c_scan(data: bytes) -> list[int]:
    # Firmware walks even (left-shifted) addresses; normalize like 0x02.
    if not data or data[0] != 0x03:
        raise CodecError("bad 0x03 reply")
    return [b >> 1 for b in data[1:] if b]
