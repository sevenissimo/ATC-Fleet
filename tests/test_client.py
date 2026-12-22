import pytest

from atc_fleet.client import DeviceClient, ReplyTimeout
from atc_fleet.codec import MTU_EXCHANGE, encode_xiaomi_keys
from atc_fleet.commands import REGISTRY, spec_for
from tests.fake_transport import FakeTransport
from tests.fixtures.atc_example import CFG55_REPLY, COMFORT_REPLY, NAME_REPLY

KEY = "00112233445566778899aabbccddeeff"


def test_registry_maps_sections_and_ids():
    assert REGISTRY["device_config"].cmd_id == 0x55
    assert REGISTRY["comfort"].cmd_id == 0x20
    assert REGISTRY["bthome_bindkey"].secret is True
    assert REGISTRY["xiaomi"].needs_mtu_first is True
    assert spec_for(0x55).section == "device_config"


@pytest.mark.asyncio
async def test_read_state_parses_all_sections():
    t = FakeTransport({0x55: [CFG55_REPLY], 0x20: [COMFORT_REPLY], 0x01: [NAME_REPLY],
                       0x18: [b"\x18" + bytes.fromhex(KEY)]})
    c = DeviceClient(t)
    await t.connect()
    state = await c.read_state()
    assert state["device_config"]["_ver"] == 0x59
    assert state["comfort"]["temp_lo_c"] == 21.0
    assert state["name"] == "ATC_DDEEFF"
    assert state["_secret_bthome_bindkey"] == KEY
    assert state["_raw"][0x55] == CFG55_REPLY


@pytest.mark.asyncio
async def test_request_retries_when_first_reply_dropped():
    t = FakeTransport({0x55: [CFG55_REPLY]}, drop_first={0x55: 1})
    c = DeviceClient(t)
    await t.connect()
    reply = await c.request(b"\x55", 0x55)
    assert reply == CFG55_REPLY
    assert t.writes.count(b"\x55") == 2


@pytest.mark.asyncio
async def test_request_times_out_after_retries():
    t = FakeTransport({})
    c = DeviceClient(t)
    await t.connect()
    with pytest.raises(ReplyTimeout):
        await c.request(b"\x55", 0x55, timeout=0.01)
    assert t.writes.count(b"\x55") == 3


@pytest.mark.asyncio
async def test_write_xiaomi_keys_sends_mtu_exchange_first():
    t = FakeTransport()
    c = DeviceClient(t)
    await t.connect()
    token, bind = "00112233445566778899aabb", KEY
    await c.write_xiaomi_keys(token, bind)
    assert t.writes == [MTU_EXCHANGE, encode_xiaomi_keys(token, bind)]


@pytest.mark.asyncio
async def test_read_devinfo_best_effort_none_on_timeout():
    t = FakeTransport({})
    c = DeviceClient(t)
    await t.connect()
    assert await c.read_devinfo(timeout=0.1) is None


@pytest.mark.asyncio
async def test_read_state_keeps_raw_on_parse_error():
    bad = bytearray(CFG55_REPLY)
    bad[8] = 42  # unknown RF code -> parse error
    t = FakeTransport({0x55: [bytes(bad)], 0x20: [COMFORT_REPLY], 0x01: [NAME_REPLY],
                       0x18: [b"\x18" + bytes.fromhex(KEY)]})
    c = DeviceClient(t)
    await t.connect()
    state = await c.read_state()
    assert state["_raw"][0x55] == bytes(bad)
    assert "device_config" in state["_parse_errors"]


@pytest.mark.asyncio
async def test_open_retries_connect_timeouts():
    t = FakeTransport(connect_failures=2)
    c = DeviceClient(t)
    assert await c.open() is True
    assert t.connect_count == 3


@pytest.mark.asyncio
async def test_unreachable_when_scan_finds_nothing():
    t = FakeTransport(found=False)
    c = DeviceClient(t)
    assert await c.open() is False
