"""BLE transport (Bleak) + DeviceClient speaking the 0x1F1F command channel."""

from __future__ import annotations

import asyncio
from typing import Protocol

from .codec import MTU_EXCHANGE, CodecError, encode_xiaomi_keys
from .commands import REGISTRY

CFG_CHAR = "00001f1f-0000-1000-8000-00805f9b34fb"


class ReplyTimeout(TimeoutError):
    pass


class DeviceUnreachable(ConnectionError):
    pass


class Transport(Protocol):
    async def find(self, timeout: float | None = None) -> bool: ...
    async def connect(self) -> None: ...
    async def close(self) -> None: ...
    async def reconnect(self) -> None: ...
    @property
    def is_connected(self) -> bool: ...
    async def write(self, data: bytes, with_response: bool = False) -> None: ...
    async def read_reply(self, cmd_id: int, timeout: float = 3.0) -> bytes: ...


class BleakTransport:
    """Scan-then-connect Bleak transport, following utils/ble_ota.py patterns."""

    def __init__(self, mac: str, scan_timeout: float = 60.0):
        self.mac = mac.upper()
        self.scan_timeout = scan_timeout
        self._device = None
        self._client = None
        self._queues: dict[int, asyncio.Queue] = {}
        self.rssi: int | None = None

    def _queue(self, cmd_id: int) -> asyncio.Queue:
        return self._queues.setdefault(cmd_id, asyncio.Queue())

    def _on_notify(self, _char, data) -> None:
        b = bytes(data)
        if b:
            self._queue(b[0]).put_nowait(b)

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

    async def read_state(self, *, include_bindkey: bool = True) -> dict:
        state: dict = {"_raw": {}}
        jobs = [("device_config", b"\x55"), ("comfort", b"\x20"), ("name", b"\x01")]
        if include_bindkey:
            jobs.append(("bthome_bindkey", b"\x18"))
        for section, payload in jobs:
            spec = REGISTRY[section]
            try:
                reply = await self.request(payload, spec.cmd_id)
            except ReplyTimeout:
                if section == "bthome_bindkey":
                    state["_secret_bthome_bindkey"] = None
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

    async def write_no_reply(self, payload: bytes) -> None:
        await self.transport.write(payload)

    async def write_xiaomi_keys(self, token_hex: str, bind_hex: str) -> None:
        await self.transport.write(MTU_EXCHANGE)
        await self.transport.write(encode_xiaomi_keys(token_hex, bind_hex))
