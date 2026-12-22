"""Scripted Transport double shared by client/engine/CLI tests."""

from __future__ import annotations

from atc_fleet.client import ReplyTimeout


class FakeTransport:
    def __init__(self, replies: dict[int, list[bytes]] | None = None, *, found: bool = True,
                 drop_first: dict[int, int] | None = None, drop_session_after_writes: int | None = None,
                 connect_failures: int = 0, frames: list[bytes] | None = None):
        self.replies = {k: list(v) for k, v in (replies or {}).items()}
        self.frames = list(frames or [])
        self.found = found
        self.drop_first = dict(drop_first or {})
        self.drop_session_after_writes = drop_session_after_writes
        self.writes: list[bytes] = []
        self._drop_fired = False
        self.connect_failures = connect_failures
        self.connect_count = 0
        self._connected = False

    async def find(self, timeout: float | None = None) -> bool:
        return self.found

    async def connect(self):
        self.connect_count += 1
        if self.connect_failures > 0:
            self.connect_failures -= 1
            raise TimeoutError("scripted connect timeout")
        self._connected = True

    async def close(self):
        self._connected = False

    @property
    def is_connected(self) -> bool:
        return self._connected

    async def reconnect(self):
        await self.close()
        await self.connect()

    async def write(self, data: bytes, with_response: bool = False):
        if not self._connected:
            raise ConnectionError("not connected")
        self.writes.append(bytes(data))
        set_writes = [w for w in self.writes if len(w) > 1]
        if (not self._drop_fired and self.drop_session_after_writes is not None
                and len(set_writes) >= self.drop_session_after_writes):
            self._drop_fired = True
            self._connected = False

    def prime_any(self) -> None:
        pass

    async def read_any(self, cmd_ids, timeout: float = 3.0) -> bytes:
        if not self._connected or not self.frames:
            raise ReplyTimeout("no frames queued")
        return self.frames.pop(0)

    async def read_reply(self, cmd_id: int, timeout: float = 3.0) -> bytes:
        if self.drop_first.get(cmd_id, 0) > 0:
            self.drop_first[cmd_id] -= 1
            raise ReplyTimeout(f"scripted drop for {cmd_id:#x}")
        queue = self.replies.get(cmd_id) or []
        if not queue or not self._connected:
            raise ReplyTimeout(f"no reply queued for {cmd_id:#x}")
        return queue.pop(0)
