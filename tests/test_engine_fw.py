import pytest

from atc_fleet.client import DeviceClient
from atc_fleet.engine import check_device, firmware_warning
from atc_fleet.inventory import DeviceDesired
from tests.fake_transport import FakeTransport
from tests.fixtures.atc_example import CFG55_REPLY, COMFORT_REPLY, NAME_REPLY

KEY = "00112233445566778899aabbccddeeff"
MAC = "AA:BB:CC:DD:EE:FF"


def replies(ver=0x59):
    cfg = bytearray(CFG55_REPLY)
    cfg[1] = ver
    return {0x55: [bytes(cfg)], 0x20: [COMFORT_REPLY], 0x01: [NAME_REPLY],
            0x18: [b"\x18" + bytes.fromhex(KEY)]}


def factory(t):
    return lambda mac: DeviceClient(t)


@pytest.mark.parametrize("ver,latest,expected", [
    (0x51, 0x59, "5.1"),
    (0x59, 0x59, None),
    (0x60, 0x59, None),   # beta newer than release: no warning
    (None, 0x59, None),
    (0x51, None, None),
])
def test_firmware_warning_helper(ver, latest, expected):
    w = firmware_warning(ver, latest)
    if expected is None:
        assert w is None
    else:
        assert expected in w and "5.9" in w


@pytest.mark.asyncio
async def test_engine_fw_warning_set_even_when_refused():
    cfg = bytearray(CFG55_REPLY)
    cfg[1] = 0x51
    cfg[11] = 9  # unsupported HW id -> refused, but banner should still appear
    r = {0x55: [bytes(cfg)], 0x20: [COMFORT_REPLY], 0x01: [NAME_REPLY],
         0x18: [b"\x18" + bytes.fromhex(KEY)]}
    d = DeviceDesired(mac=MAC, name="ATC_DDEEFF", sections={}, secrets={"bthome_bindkey": KEY})
    rep = await check_device(d, factory(FakeTransport(r)), latest_fw=0x59)
    assert rep.status == "refused"
    assert rep.fw_warning is not None and "5.1" in rep.fw_warning


@pytest.mark.asyncio
async def test_engine_sets_fw_warning_separate_from_warnings():
    d = DeviceDesired(mac=MAC, name="ATC_DDEEFF", sections={}, secrets={"bthome_bindkey": KEY})
    rep = await check_device(d, factory(FakeTransport(replies(ver=0x51))), latest_fw=0x59)
    assert rep.fw_warning is not None and "5.1" in rep.fw_warning
    assert all("firmware" not in w for w in rep.warnings)


@pytest.mark.asyncio
async def test_engine_no_warning_when_latest_unknown_or_current():
    d = DeviceDesired(mac=MAC, name="ATC_DDEEFF", sections={}, secrets={"bthome_bindkey": KEY})
    rep = await check_device(d, factory(FakeTransport(replies(ver=0x51))), latest_fw=None)
    assert rep.fw_warning is None
    rep2 = await check_device(d, factory(FakeTransport(replies(ver=0x59))), latest_fw=0x59)
    assert rep2.fw_warning is None
