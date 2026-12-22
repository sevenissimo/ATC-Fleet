# Vendored snapshot of upstream utils/ble_ota.py (MIT license, see LICENSE-ble_ota.txt).
# Upstream: https://github.com/pvvx/ATC_MiThermometer
# Snapshot commit: d1ec3a19fa5e8cabc7576c222b7c6a92593feab6 (2026-12-19)
#
# Local patches vs upstream (keep this list current when syncing):
#   1. check_image() raises UnsupportedImageError instead of sys.exit().
#   2. update() returns an UpdateOutcome instead of only printing, and raises
#      UnsupportedDeviceError / UnsupportedImageError for refused flashes.
#   3. update() accepts allowed_hw_ids: a hw gate enforced after the cfg read
#      and before any OTA write (hw=None -> TimeoutError, transient).
#   4. Stock-activation path (MiChannel/mi_activate/mi_frames) and the upstream
#      CLI main() removed; atc_fleet.update is the only entry point.
# Sync procedure: re-copy the upstream file, re-apply patches 1-4, update the
# commit/date above, and run tests/test_vendor_ble_ota.py.
"""Telink BLE OTA flasher (vendored, patched — see header). Firmware image is
chosen by the hardware id the device reports, as the web flasher does."""
import asyncio
import struct
import time
import urllib.request
from dataclasses import dataclass

RAW = "https://raw.githubusercontent.com/pvvx/ATC_MiThermometer/master/"
OTA_CHAR = "00010203-0405-0607-0809-0a0b0c0d2b12"
CFG_CHAR = "00001f1f-0000-1000-8000-00805f9b34fb"
MAX_BLE_OTA = 0x20000  # bigger images need the web flasher's Ext.OTA
OTA_ERRORS = ["Success", "Lost one or more packets", "CRC error in data", "Writing data to flash",
              "Lost last one or more packets", "Timeout", "Firmware CRC check"]


class UnsupportedImageError(ValueError):
    """Release entry has no usable BLE image (not a .bin, bad signature, too big)."""


class UnsupportedDeviceError(RuntimeError):
    """Hardware id outside the caller's allowed set; refused before any OTA write."""


@dataclass
class UpdateOutcome:
    status: str  # "checked" | "up-to-date" | "flashed"
    ver: int | None
    hw: int | None
    image_path: str | None
    release_ver: int | None


def crc16_modbus(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def ota_packets(fw):
    """Telink OTA: 16-byte blocks as [index LE16][data][crc16 LE16], then the end marker."""
    fw += b"\xff" * (-len(fw) % 16)
    n = len(fw) // 16
    for i in range(n):
        p = struct.pack("<H", i) + fw[i * 16:i * 16 + 16]
        yield i, p + struct.pack("<H", crc16_modbus(p))
    yield n, bytes.fromhex("02ff") + struct.pack("<HH", n - 1, ~(n - 1) & 0xFFFF)


async def write(c, uuid, data):
    """Write with response only when the characteristic allows it: BlueZ quietly falls back,
    CoreBluetooth (macOS) refuses with "Write Not Permitted"."""
    ch = c.services.get_characteristic(uuid)
    await c.write_gatt_char(ch, data, response="write" in ch.properties)


def parse_cfg(r):
    """Reply to command 0x55 -> (firmware version, hardware id), as CustomBlkParse() in the web flasher."""
    if len(r) < 10 or r[0] != 0x55:
        return None, None
    ver = r[1]
    if len(r) < 12:
        return ver, None
    hver = r[11] & 0x87 if ver < 0x36 else r[11]
    if ver >= 0x48:
        return ver, hver
    hw = hver & 0x0F
    return ver, 16 + (r[10] & 0x7F) if hw == 0x0F else hw


def fmt(v):
    return f"V{v >> 4}.{v & 15}" if v is not None else "unknown"


async def update(mac, release, image, check, force, allowed_hw_ids=None):
    from bleak import BleakClient, BleakScanner
    # pvvx advertises every few seconds and is connectable only part of the time: scan first
    rssi = []
    dev = await BleakScanner.find_device_by_filter(
        lambda d, adv: d.address.upper() == mac.upper() and not rssi.append(adv.rssi), timeout=60)
    if not dev:
        raise TimeoutError("not heard in 60s")
    async with BleakClient(dev, timeout=30) as c:
        reply = asyncio.get_running_loop().create_future()
        await c.start_notify(CFG_CHAR, lambda _, d: d[:1] == b"\x55" and not reply.done() and reply.set_result(bytes(d)))
        for _ in range(3):  # macOS drops a write without response sent right after connecting: wait, retry
            await asyncio.sleep(1)
            await write(c, CFG_CHAR, b"\x55")
            try:
                r = await asyncio.wait_for(asyncio.shield(reply), 3)
                break
            except asyncio.TimeoutError:
                continue
        else:
            raise TimeoutError("no reply to the config request")
        ver, hw = parse_cfg(r)
        if hw is None:  # truncated/garbled cfg reply: transient, retryable (patch 3)
            raise TimeoutError("cfg reply without hardware id")
        await c.stop_notify(CFG_CHAR)
        print(f"  rssi {rssi[-1]} dBm, hardware id {hw}, installed {fmt(ver)}")
        if check:
            return UpdateOutcome("checked", ver, hw, None, release[0] if release else None)
        if image:
            fw, path = image, None
        else:
            want, files = release
            path = files[hw] if hw is not None and hw < len(files) else "?"
            if not path.endswith(".bin"):
                raise UnsupportedImageError(
                    f"no BLE image for hardware id {hw} in firmware.json, use the web flasher")
            if ver is not None and ver >= want and not force:
                print("  up to date")
                return UpdateOutcome("up-to-date", ver, hw, path, want)
            fw = fetch(path)
            print(f"  flashing {path} ({fmt(want)})")
        # Eligibility gate: refused here, before any OTA write (patch 3).
        if allowed_hw_ids is not None and hw not in allowed_hw_ids:
            raise UnsupportedDeviceError(
                f"hardware id {hw} is not supported by atc-fleet update "
                "(LYWSD03MMC class only); use ble_ota.py or the web flasher")
        # The original firmware's OTA characteristic only allows write without response; without
        # flow control the blocks must be paced, or the image is silently lost and not applied.
        with_response = "write" in c.services.get_characteristic(OTA_CHAR).properties
        await c.write_gatt_char(OTA_CHAR, bytes.fromhex("00ff"), response=with_response)
        await c.write_gatt_char(OTA_CHAR, bytes.fromhex("01ff"), response=with_response)
        await asyncio.sleep(0.3)
        start, total = time.time(), -(-len(fw) // 16)
        for i, p in ota_packets(fw):
            if i == total:  # end marker: the device reboots at once, so never gets to answer
                if not with_response:  # a read returns only after every queued block went out
                    st = await c.read_gatt_char(OTA_CHAR)
                    if st and st[0]:
                        raise RuntimeError(f"OTA error before the end marker: {OTA_ERRORS[st[0]] if st[0] < len(OTA_ERRORS) else st[0]}")
                await c.write_gatt_char(OTA_CHAR, p, response=False)
                break
            await c.write_gatt_char(OTA_CHAR, p, response=with_response)
            if not with_response:
                await asyncio.sleep(0.02)
            if (i + 1) % 8 == 0:  # same status poll as the web flasher
                st = await c.read_gatt_char(OTA_CHAR)
                if st and st[0]:
                    raise RuntimeError(f"OTA error at block {i}: {OTA_ERRORS[st[0]] if st[0] < len(OTA_ERRORS) else st[0]}")
                if i % 400 == 399:
                    print(f"  {i * 100 // total}%", flush=True)
        print(f"  sent in {time.time() - start:.0f}s, the device checks the CRC and reboots")
        return UpdateOutcome("flashed", ver, hw, path, release[0] if release else None)


_cache = {}


def fetch(path):
    if path not in _cache:
        fw = urllib.request.urlopen(RAW + path, timeout=60).read()
        check_image(fw)
        _cache[path] = fw
    return _cache[path]


def check_image(fw):
    if fw[8:12] != b"KNLT" or len(fw) > MAX_BLE_OTA:  # Telink image signature
        raise UnsupportedImageError("not a Telink firmware image, or too big for BLE OTA")


def selftest():
    assert crc16_modbus(b"123456789") == 0x4B37  # standard Modbus check value
    pk = list(ota_packets(b"\x01" * 20))
    assert len(pk) == 3 and len(pk[0][1]) == 20 and pk[1][1][2:18] == b"\x01" * 4 + b"\xff" * 12
    assert pk[2][1] == bytes.fromhex("02ff0100feff")
    cfg = bytes([0x55, 0x59, 0, 0, 0, 0, 10, 4, 0x8B, 0, 55, 0])
    assert parse_cfg(cfg) == (0x59, 0)
    assert parse_cfg(bytes([0x55, 0x40] + [0] * 8 + [0x83, 0x0F])) == (0x40, 16 + 3)  # old fw, extended id
    assert parse_cfg(b"\x55\x59") == (None, None)
