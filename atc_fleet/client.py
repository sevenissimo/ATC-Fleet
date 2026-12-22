"""BLE transport (Bleak) + DeviceClient speaking the 0x1F1F command channel."""

from __future__ import annotations

import asyncio
from typing import Protocol

from .codec import (
    MTU_EXCHANGE, CodecError, MiBlockAccumulator, encode_xiaomi_keys,
    parse_devinfo, parse_mac_reply, parse_measure, parse_memo_reply,
)
from .commands import REGISTRY

CFG_CHAR = "00001f1f-0000-1000-8000-00805f9b34fb"


class ReplyTimeout(TimeoutError):
    pass


class DeviceUnreachable(ConnectionError):
    pass


class MiKeysIncomplete(Exception):
    """Staged Mi-keys readback ended early; `partial` maps block id -> bytes."""

    def __init__(self, partial: dict[int, bytes]):
        super().__init__(f"Mi keys readback incomplete ({len(partial)} blocks)")
        self.partial = partial


class MemoIncomplete(Exception):
    """Memo stream ended early; `partial` holds the records already read."""

    def __init__(self, partial: list[dict]):
        super().__init__(f"memo stream incomplete after {len(partial)} records")
        self.partial = partial


class Transport(Protocol):
    async def find(self, timeout: float | None = None) -> bool: ...
    async def connect(self) -> None: ...
    async def close(self) -> None: ...
    async def reconnect(self) -> None: ...
    @property
    def is_connected(self) -> bool: ...
    async def write(self, data: bytes, with_response: bool = False) -> None: ...
    async def read_reply(self, cmd_id: int, timeout: float = 3.0) -> bytes: ...
    async def read_any(self, cmd_ids, timeout: float = 3.0) -> bytes: ...
    def prime_any(self) -> None: ...


class BleakTransport:
    """Scan-then-connect Bleak transport, following utils/ble_ota.py patterns."""

    def __init__(self, mac: str, scan_timeout: float = 60.0):
        self.mac = mac.upper()
        self.scan_timeout = scan_timeout
        self._device = None
        self._client = None
        self._queues: dict[int, asyncio.Queue] = {}
        self._any_queue: asyncio.Queue | None = None
        self.rssi: int | None = None

    def _queue(self, cmd_id: int) -> asyncio.Queue:
        return self._queues.setdefault(cmd_id, asyncio.Queue())

    def prime_any(self) -> None:
        """Create the unified queue before sending a burst request (lazily
        created queues would miss frames arriving before read_any)."""
        if self._any_queue is None:
            self._any_queue = asyncio.Queue(maxsize=4096)

    def _on_notify(self, _char, data) -> None:
        b = bytes(data)
        if b:
            self._queue(b[0]).put_nowait(b)
            if self._any_queue is not None:
                try:
                    self._any_queue.put_nowait(b)
                except asyncio.QueueFull:
                    pass  # staged readers drain promptly; drop overflow

    async def find(self, timeout: float | None = None) -> bool:
        from bleak import BleakScanner

        seen_rssi: list[int] = []

        def filt(d, adv) -> bool:
            if d.address.upper() == self.mac:
                seen_rssi.append(adv.rssi)
                return True
            return False

        self._device = await BleakScanner.find_device_by_filter(
            filt, timeout=timeout or self.scan_timeout)
        if self._device is not None and seen_rssi:
            self.rssi = seen_rssi[-1]
        return self._device is not None

    async def connect(self) -> None:
        from bleak import BleakClient

        self._queues.clear()  # drop stale replies from any previous session
        self._any_queue = None  # created lazily by prime_any()/read_any()
        if self._device is None:
            if not await self.find():
                raise DeviceUnreachable(f"{self.mac} not heard during scan")
        self._client = BleakClient(self._device, timeout=30)
        await self._client.connect()
        await asyncio.sleep(1.0)  # device drops a write sent right after connecting
        await self._client.start_notify(CFG_CHAR, self._on_notify)

    @property
    def is_connected(self) -> bool:
        return bool(self._client and self._client.is_connected)

    async def close(self) -> None:
        if self._client is not None:
            try:
                await self._client.disconnect()
            finally:
                self._client = None

    async def reconnect(self) -> None:
        await self.close()
        self._device = None
        await self.connect()

    async def write(self, data: bytes, with_response: bool = False) -> None:
        if self._client is None or not self._client.is_connected:
            raise ConnectionError("not connected")
        ch = self._client.services.get_characteristic(CFG_CHAR)
        if "write" in ch.properties:
            await self._client.write_gatt_char(ch, data, response=True)
        else:
            await self._client.write_gatt_char(ch, data, response=False)

    async def read_reply(self, cmd_id: int, timeout: float = 3.0) -> bytes:
        try:
            return await asyncio.wait_for(self._queue(cmd_id).get(), timeout)
        except asyncio.TimeoutError:
            raise ReplyTimeout(f"no reply to {cmd_id:#04x} within {timeout}s") from None

    async def read_any(self, cmd_ids, timeout: float = 3.0) -> bytes:
        # Single unified queue: racing per-cmd getters would cancel and
        # lose frames that arrived in the same burst (observed on the
        # staged Mi-keys readback). Non-matching heads are skipped.
        if self._any_queue is None:
            self._any_queue = asyncio.Queue()
        wanted = set(cmd_ids)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise ReplyTimeout(f"no frame within {timeout}s")
            try:
                frame = await asyncio.wait_for(self._any_queue.get(), remaining)
            except asyncio.TimeoutError:
                raise ReplyTimeout(f"no frame within {timeout}s") from None
            if frame and frame[0] in wanted:
                return frame


class DeviceClient:
    def __init__(self, transport: Transport):
        self.transport = transport

    async def open(self, retries: int = 3) -> bool:
        # BlueZ connects to pvvx devices time out intermittently (they are
        # connectable only part of the time); retry like ble_ota.py does.
        for attempt in range(retries):
            try:
                if not await self.transport.find():
                    return False
                await self.transport.connect()
                return True
            except Exception:
                # Bleak raises assorted GATT errors (incl. BleakError
                # subclasses not derived from OSError) when the device is
                # mid-reboot or not connectable right now: retry, then
                # report unreachable instead of crashing.
                try:
                    await self.transport.close()
                except Exception:
                    pass
                if attempt + 1 < retries:
                    await asyncio.sleep(1.0)
        raise DeviceUnreachable("connect failed after retries")

    async def close(self) -> None:
        await self.transport.close()

    async def reconnect(self) -> bool:
        try:
            await self.transport.close()
        except Exception:
            pass
        return await self.open()

    async def request(self, payload: bytes, expect_cmd: int, timeout: float = 3.0,
                      retries: int = 3) -> bytes:
        last: ReplyTimeout | None = None
        for _ in range(retries):
            await self.transport.write(payload)
            try:
                return await self.transport.read_reply(expect_cmd, timeout)
            except ReplyTimeout as e:
                last = e
        assert last is not None
        raise last

    async def read_devinfo(self, timeout: float = 1.5) -> dict | None:
        """Best-effort 0x00 read: None on timeout/parse error (old firmware)."""
        try:
            await self.transport.write(b"\x00")
            reply = await self.transport.read_reply(0x00, timeout)
            return parse_devinfo(reply)
        except Exception:
            return None

    async def read_state(self, *, include_bindkey: bool = True, sections=()) -> dict:
        state: dict = {"_raw": {}}
        devinfo = await self.read_devinfo()
        if devinfo is not None:
            state["devinfo"] = devinfo
        jobs = [("device_config", b"\x55"), ("comfort", b"\x20"), ("name", b"\x01")]
        if include_bindkey:
            jobs.append(("bthome_bindkey", b"\x18"))
        for sec in sections:  # Phase B declared sections, best-effort reads
            if sec in REGISTRY and REGISTRY[sec].parse is not None and sec not in (
                    "device_config", "comfort", "name", "bthome_bindkey"):
                jobs.append((sec, bytes([REGISTRY[sec].cmd_id])))
        for section, payload in jobs:
            spec = REGISTRY[section]
            try:
                reply = await self.request(payload, spec.cmd_id)
            except ReplyTimeout:
                if section == "bthome_bindkey":
                    state["_secret_bthome_bindkey"] = None
                    continue
                if section in sections:
                    state.setdefault("_parse_errors", {})[section] = "no reply"
                    continue
                raise
            state["_raw"][spec.cmd_id] = reply
            try:
                parsed = spec.parse(reply)
            except CodecError as e:
                # Keep the raw reply (dump needs it); engine refuses writes.
                state.setdefault("_parse_errors", {})[section] = str(e)
                continue
            if section == "bthome_bindkey":
                state["_secret_bthome_bindkey"] = parsed
            else:
                state[section] = parsed
        return state

    async def read_memo(self, count: int, start: int = 0, timeout: float = 10.0) -> list[dict]:
        import struct as _struct
        payload = bytes([0x35]) + _struct.pack("<HH", count & 0xFFFF, start & 0xFFFF)
        await self.transport.write(payload)
        records: list[dict] = []
        try:
            while len(records) < count:
                reply = await self.transport.read_reply(0x35, timeout)
                record = parse_memo_reply(reply)  # CodecError on garbage
                if record is None:
                    return records
                records.append(record)
            return records
        except (ReplyTimeout, CodecError) as e:
            raise MemoIncomplete(records) from e

    async def listen_measures(self, duration_s: float, on_record) -> int:
        """Stream measures; returns count of unparseable frames seen."""
        import time as _time
        await self.transport.write(b"\x33\xff")
        deadline = _time.monotonic() + duration_s
        failures = 0
        try:
            while True:
                remaining = deadline - _time.monotonic()
                if remaining <= 0:
                    break
                try:
                    reply = await self.transport.read_reply(0x33, max(0.1, remaining))
                except ReplyTimeout:
                    break
                try:
                    on_record(parse_measure(reply))
                except CodecError:
                    failures += 1
                    continue
        finally:
            try:
                await self.transport.write(b"\x33\x00")
            except Exception:
                pass
        return failures

    async def get_mac(self) -> dict:
        reply = await self.request(b"\x10", 0x10)
        return parse_mac_reply(reply)

    async def read_mi_keys_all(self, timeout: float = 30.0, idle: float = 3.0) -> dict[int, bytes]:
        """Staged Mi-key readback: one [0x15] request, never retried.

        Overall deadline `timeout`; per-frame wait is min(idle, remaining)
        so a trickling device cannot hang the CLI indefinitely.
        """
        import time as _time

        prime = getattr(self.transport, "prime_any", None)
        if prime is not None:
            prime()
        await self.transport.write(b"\x15")
        acc = MiBlockAccumulator()
        deadline = _time.monotonic() + timeout
        try:
            while not acc.complete:
                remaining = deadline - _time.monotonic()
                if remaining <= 0:
                    raise ReplyTimeout("overall deadline exceeded")
                frame = await self.transport.read_any(
                    (0x10, 0x11, 0x12, 0x13, 0x14), min(idle, remaining))
                if acc.feed(frame):
                    break
        except (ReplyTimeout, CodecError) as e:
            raise MiKeysIncomplete(dict(acc.blocks)) from e
        return dict(acc.blocks)

    async def write_no_reply(self, payload: bytes) -> None:
        await self.transport.write(payload)

    async def write_xiaomi_keys(self, token_hex: str, bind_hex: str) -> None:
        await self.transport.write(MTU_EXCHANGE)
        await self.transport.write(encode_xiaomi_keys(token_hex, bind_hex))
