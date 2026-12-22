import asyncio
import sys
from types import SimpleNamespace

import pytest

from atc_fleet._vendor import ble_ota


def test_crc_and_packet_vectors():
    assert ble_ota.crc16_modbus(b"123456789") == 0x4B37
    pk = list(ble_ota.ota_packets(b"\x01" * 20))
    assert len(pk) == 3 and len(pk[0][1]) == 20
    assert pk[1][1][2:18] == b"\x01" * 4 + b"\xff" * 12
    assert pk[2][1] == bytes.fromhex("02ff0100feff")


def test_parse_cfg_vectors():
    cfg = bytes([0x55, 0x59, 0, 0, 0, 0, 10, 4, 0x8B, 0, 55, 0])
    assert ble_ota.parse_cfg(cfg) == (0x59, 0)
    assert ble_ota.parse_cfg(bytes([0x55, 0x40] + [0] * 8 + [0x83, 0x0F])) == (0x40, 19)
    assert ble_ota.parse_cfg(b"\x55\x59") == (None, None)  # short reply: hw unknown


def test_check_image_rejects_bad_and_oversize():
    with pytest.raises(ble_ota.UnsupportedImageError):
        ble_ota.check_image(b"\x00" * 20)
    big = b"\x00" * 8 + b"KNLT" + b"\x00" * ble_ota.MAX_BLE_OTA
    with pytest.raises(ble_ota.UnsupportedImageError):
        ble_ota.check_image(big)


def test_upstream_selftest_still_passes():
    ble_ota.selftest()


MAC = "AA:BB:CC:DD:EE:FF"
RELEASE = (0x59, ["bin/ATC_v59.bin"])


def _fake_bleak(reply):
    class FakeChar:
        properties = {"write"}

    class FakeServices:
        def get_characteristic(self, uuid):
            return FakeChar()

    class FakeScanner:
        @staticmethod
        async def find_device_by_filter(fn, timeout=60):
            dev = SimpleNamespace(address=MAC)
            return dev if fn(dev, SimpleNamespace(rssi=-50)) else None

    class FakeClient:
        def __init__(self, dev, timeout=None):
            self.services = FakeServices()
            self._cb = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def start_notify(self, uuid, cb):
            self._cb = cb

        async def stop_notify(self, uuid):
            pass

        async def write_gatt_char(self, ch, data, response=True):
            if data == b"\x55" and self._cb is not None:
                self._cb(None, reply)

    return SimpleNamespace(BleakScanner=FakeScanner, BleakClient=FakeClient)


def test_update_short_cfg_reply_is_transient_not_unsupported(monkeypatch):
    # 10-byte 0x55 reply: ver present, hw unknown (parse_cfg -> hw None).
    # Must raise TimeoutError (retryable) in BOTH modes, never
    # UnsupportedImageError and never a successful "checked" outcome.
    monkeypatch.setitem(sys.modules, "bleak", _fake_bleak(bytes([0x55, 0x51] + [0] * 8)))
    with pytest.raises(TimeoutError):
        asyncio.run(ble_ota.update(MAC, RELEASE, None, False, False, allowed_hw_ids={0, 3, 4, 5, 10, 14}))
    with pytest.raises(TimeoutError):
        asyncio.run(ble_ota.update(MAC, None, None, True, False, allowed_hw_ids={0, 3, 4, 5, 10, 14}))


def test_update_checked_outcome_full_reply(monkeypatch):
    reply = bytes([0x55, 0x59, 0, 0, 0, 0, 10, 4, 0x8B, 0, 55, 0])
    monkeypatch.setitem(sys.modules, "bleak", _fake_bleak(reply))
    out = asyncio.run(ble_ota.update(MAC, None, None, True, False, allowed_hw_ids={0}))
    assert (out.status, out.ver, out.hw) == ("checked", 0x59, 0)
