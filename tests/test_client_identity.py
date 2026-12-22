import pytest

from atc_fleet.client import DeviceClient, MiKeysIncomplete
from tests.fake_transport import FakeTransport


def chunk(cmd, total, data):
    return bytes([cmd, total]) + data


SEQ = [
    chunk(0x10, 8, b"\xaa" * 8),
    chunk(0x11, 20, b"A" * 18), chunk(0x11, 2, b"BC"),
    chunk(0x12, 28, b"T" * 18), chunk(0x12, 10, b"U" * 10),
    chunk(0x13, 4, b"CFG!"),
    bytes([0x14, 0x00]),
]


@pytest.mark.asyncio
async def test_bleak_transport_read_any_preserves_burst_frames():
    from atc_fleet.client import BleakTransport

    t = BleakTransport("AA:BB:CC:DD:EE:FF")
    t._any_queue = __import__("asyncio").Queue()
    for f in SEQ:
        t._on_notify(None, f)
    got = []
    for _ in SEQ:
        got.append(await t.read_any((0x10, 0x11, 0x12, 0x13, 0x14), timeout=1.0))
    assert got == SEQ


@pytest.mark.asyncio
async def test_read_mi_keys_all_complete_single_write():
    t = FakeTransport(frames=list(SEQ))
    c = DeviceClient(t)
    await t.connect()
    blocks = await c.read_mi_keys_all()
    assert blocks[0x12] == b"T" * 18 + b"U" * 10
    assert t.writes.count(b"\x15") == 1


@pytest.mark.asyncio
async def test_read_mi_keys_all_truncated_raises_partial():
    t = FakeTransport(frames=SEQ[:2])
    c = DeviceClient(t)
    await t.connect()
    with pytest.raises(MiKeysIncomplete) as ei:
        await c.read_mi_keys_all(timeout=0.1)
    assert 0x10 in ei.value.partial


@pytest.mark.asyncio
async def test_get_mac():
    reply = bytes([0x10, 8]) + bytes.fromhex("ffeeddccbbaa") + bytes([0x11, 0x22])
    t = FakeTransport({0x10: [reply]})
    c = DeviceClient(t)
    await t.connect()
    d = await c.get_mac()
    assert d == {"mac": "AA:BB:CC:DD:EE:FF", "rand": "1122"}
