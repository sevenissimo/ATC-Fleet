import struct

import pytest

from atc_fleet.client import DeviceClient
from atc_fleet.codec import encode_sensor_cfg, parse_sensor_cfg
from atc_fleet.engine import apply_device, check_device
from atc_fleet.inventory import DeviceDesired
from tests.fake_transport import FakeTransport
from tests.fixtures.atc_example import CFG55_REPLY, COMFORT_REPLY, NAME_REPLY

KEY = "00112233445566778899aabbccddeeff"
MAC = "AA:BB:CC:DD:EE:FF"


def devinfo(services):
    return bytes([0x00, 0]) + struct.pack("<HHHI", 4, 0x5900, 1, services) + struct.pack("<I", 0)


def sensor_reply(temp_z=0):
    return bytes([0x25]) + struct.pack("<IIhhI", 65536, 65536, temp_z, 0, 0x1234) + bytes([0xE0, 1])


def base_replies(ver=0x59, services=0xB0 | (1 << 13) | (1 << 14), extra=None):
    cfg = bytearray(CFG55_REPLY)
    cfg[1] = ver
    r = {0x55: [bytes(cfg)], 0x20: [COMFORT_REPLY], 0x01: [NAME_REPLY],
         0x18: [b"\x18" + bytes.fromhex(KEY)], 0x00: [devinfo(services)]}
    if extra:
        for k, v in extra.items():
            r[k] = v
    return r


def factory(t):
    return lambda mac: DeviceClient(t)


def desired(**sections):
    return DeviceDesired(mac=MAC, name="ATC_DDEEFF", sections=sections,
                         secrets={"bthome_bindkey": KEY})


def set_writes(t):
    return [w for w in t.writes if len(w) > 1]


def test_cli_sensor_writes_require_allow_flag(tmp_path, capsys):
    import yaml as _yaml

    from atc_fleet.cli import main as cli_main

    (tmp_path / "common.yaml").write_text(_yaml.safe_dump(
        {"device_config": {"advertising_type": "bthome", "adv_crypto": False}}))
    (tmp_path / "AABBCCDDEEFF.yaml").write_text(_yaml.safe_dump({
        "extends": "common.yaml", "device": {"mac": MAC},
        "sensor": {"temp_z_c": -45.1}}))
    (tmp_path / "secrets.yaml").write_text(_yaml.safe_dump({MAC: {"bthome_bindkey": KEY}}))
    applied = encode_sensor_cfg(parse_sensor_cfg(sensor_reply()), {"temp_z_c": -45.1})
    applied_reply = applied + struct.pack("<I", 0x1234) + bytes([0xE0, 1])

    def mk(replies):
        return lambda mac: DeviceClient(FakeTransport(replies))

    r1 = base_replies(extra={0x25: [sensor_reply()]})
    rc = cli_main(["apply", "--inventory", str(tmp_path), MAC], make_client=mk(r1), version_checker=None)
    out = capsys.readouterr().out
    assert "precondition" in out  # skipped without the flag

    r2 = base_replies(extra={0x25: [sensor_reply(), applied_reply]})
    for cmd, val in [(0x55, r2[0x55][0]), (0x20, COMFORT_REPLY), (0x01, NAME_REPLY),
                     (0x18, b"\x18" + bytes.fromhex(KEY)), (0x00, devinfo(0xB0 | (1 << 13) | (1 << 14)))]:
        r2[cmd].append(val)
    rc2 = cli_main(["apply", "--inventory", str(tmp_path), "--allow-sensor-writes", MAC],
                   make_client=mk(r2), version_checker=None)
    assert rc2 == 0


@pytest.mark.asyncio
async def test_trg_reed_dropped_on_pre37_firmware():
    # fw 0x30: reed fields have no wire shape; declaring them must not drift-loop
    trg26 = bytes([0x44]) + struct.pack("<hhhhB", 2100, 5000, -55, 0, 0)
    d = desired(trg={"temp_threshold_c": 21.0, "reed_mode": "switch", "reed_report_s": 3600})
    t = FakeTransport(base_replies(ver=0x30, extra={0x44: [trg26]}))
    rep = await check_device(d, factory(t))
    assert rep.status == "converged", rep.entries
    assert any("reed" in w for w in rep.warnings)


@pytest.mark.asyncio
async def test_comfort_parse_error_is_refused():
    r = base_replies()
    r[0x20] = [b"\x20\x01\x02"]  # truncated comfort reply
    rep = await check_device(desired(), factory(FakeTransport(r)))
    assert rep.status == "refused"


@pytest.mark.asyncio
async def test_trsc_skipped_on_fw51_with_warning():
    d = desired(trsc={"interval_s": 60, "mac": MAC})
    t = FakeTransport(base_replies(ver=0x51, extra={0x21: [bytes([0x21]) + struct.pack("<I", 0) + bytes(6)]}))
    rep = await check_device(d, factory(t))
    assert any("trsc" in w and "skipped" in w for w in rep.warnings)
    assert all(not w.startswith(b"\x21") for w in set_writes(t))


@pytest.mark.asyncio
async def test_sensor_skipped_without_precondition():
    d = desired(sensor={"temp_z_c": -0.4})
    t = FakeTransport(base_replies(extra={0x25: [sensor_reply()]}))
    rep = await apply_device(d, factory(t))  # sensor_writes_allowed defaults False
    assert any("sensor" in w and "precondition" in w for w in rep.warnings)
    assert all(not w.startswith(b"\x25") for w in set_writes(t))


@pytest.mark.asyncio
async def test_sensor_skipped_without_ths_service():
    services = 0xB0  # history|screen|ths absent? 0xB0 has ths bit7; clear it:
    services = 0x30  # history|screen only
    d = desired(sensor={"temp_z_c": -0.4})
    t = FakeTransport(base_replies(services=services, extra={0x25: [sensor_reply()]}))
    rep = await apply_device(d, factory(t), sensor_writes_allowed=True)
    assert any("sensor" in w and "skipped" in w for w in rep.warnings)
    assert all(not w.startswith(b"\x25") for w in set_writes(t))


@pytest.mark.asyncio
async def test_sensor_apply_writes_and_converges():
    overlay = {"temp_z_c": -0.4}
    applied = encode_sensor_cfg(parse_sensor_cfg(sensor_reply()), overlay)
    applied_reply = applied + struct.pack("<I", 0x1234) + bytes([0xE0, 1])
    r = base_replies(extra={0x25: [sensor_reply(), applied_reply]})
    # second read_state needs fresh replies for every section it reads
    for cmd, val in [(0x55, r[0x55][0]), (0x20, COMFORT_REPLY), (0x01, NAME_REPLY),
                     (0x18, b"\x18" + bytes.fromhex(KEY)), (0x00, devinfo(0xB0 | (1 << 13) | (1 << 14)))]:
        r[cmd].append(val)
    t = FakeTransport(r)
    d = desired(sensor=overlay)
    rep = await apply_device(d, factory(t), sensor_writes_allowed=True)
    assert rep.status == "applied", rep.error
    assert [w for w in set_writes(t) if w.startswith(b"\x25")] == [applied]
