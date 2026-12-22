import pytest

from atc_fleet.codec import encode_cfg55, parse_cfg55
from atc_fleet.engine import apply_device, check_device, desired_for
from atc_fleet.inventory import DeviceDesired
from tests.fake_transport import FakeTransport
from tests.fixtures.atc_example import CFG55_REPLY, COMFORT_REPLY, NAME_REPLY

KEY = "00112233445566778899aabbccddeeff"
MAC = "AA:BB:CC:DD:EE:FF"


def replies(cfg=CFG55_REPLY, key=KEY, comfort=COMFORT_REPLY, name=NAME_REPLY):
    return {0x55: [cfg], 0x20: [comfort], 0x01: [name], 0x18: [b"\x18" + bytes.fromhex(key)]}


def desired(**sections):
    return DeviceDesired(mac=MAC, name="ATC_DDEEFF", sections=sections,
                         secrets={"bthome_bindkey": KEY})


def set_writes(t: FakeTransport) -> list[bytes]:
    """Writes that are not single-byte read queries."""
    return [w for w in t.writes if len(w) > 1]


def factory(transport):
    return lambda mac: __import__("atc_fleet.client", fromlist=["DeviceClient"]).DeviceClient(transport)


def test_desired_for_overlays_only_declared_fields():
    live = {"device_config": parse_cfg55(CFG55_REPLY), "comfort": {"temp_lo_c": 21.0}}
    out = desired_for(live, desired(device_config={"rf_tx_power_dbm": -5.03}))
    assert out["device_config"]["rf_tx_power_dbm"] == -5.03
    assert out["device_config"]["advertising_interval_ms"] == 2500
    assert out["device_config"]["_ver"] == 0x59  # live private keys retained for encoding


@pytest.mark.asyncio
async def test_check_converged_writes_nothing():
    live_cfg = {k: v for k, v in parse_cfg55(CFG55_REPLY).items() if not k.startswith("_")}
    live_cfg["adv_crypto"] = False
    d = desired(device_config=live_cfg, comfort={"temp_lo_c": 21.0, "temp_hi_c": 26.0,
                                                  "humi_lo_pct": 30.0, "humi_hi_pct": 60.0})
    t = FakeTransport(replies())
    report = await check_device(d, factory(t))
    assert report.status == "converged"
    assert set_writes(t) == []


@pytest.mark.asyncio
async def test_check_reports_drift_without_writing():
    t = FakeTransport(replies())
    report = await check_device(desired(device_config={"rf_tx_power_dbm": -5.03}), factory(t))
    assert report.status == "drift"
    assert any(e.path == "device_config.rf_tx_power_dbm" for e in report.entries)
    assert set_writes(t) == []


@pytest.mark.asyncio
async def test_apply_writes_only_drift_and_verifies():
    overlay = {"rf_tx_power_dbm": -5.03, "rf_tx_supply": "vant"}
    set_payload = encode_cfg55(parse_cfg55(CFG55_REPLY), overlay)
    applied_reply = bytes([0x55, 0x59]) + set_payload[1:]  # get-reply = set payload with ver re-inserted
    r = replies()
    r[0x55] = [CFG55_REPLY, applied_reply]
    r[0x20] = [COMFORT_REPLY, COMFORT_REPLY]
    r[0x01] = [NAME_REPLY, NAME_REPLY]
    r[0x18] = [b"\x18" + bytes.fromhex(KEY)] * 2
    t = FakeTransport(r)
    report = await apply_device(desired(device_config=overlay), factory(t))
    assert report.status == "applied", report.error
    assert set_writes(t) == [set_payload]


@pytest.mark.asyncio
async def test_apply_recovers_when_session_drops_after_write():
    overlay = {"rf_tx_power_dbm": -5.03, "rf_tx_supply": "vant"}
    set_payload = encode_cfg55(parse_cfg55(CFG55_REPLY), overlay)
    applied_reply = bytes([0x55, 0x59]) + set_payload[1:]  # get-reply = set payload with ver re-inserted
    r = replies()
    r[0x55] = [CFG55_REPLY, applied_reply]
    r[0x20] = [COMFORT_REPLY, COMFORT_REPLY]
    r[0x01] = [NAME_REPLY, NAME_REPLY]
    r[0x18] = [b"\x18" + bytes.fromhex(KEY)] * 2
    t = FakeTransport(r, drop_session_after_writes=1)
    report = await apply_device(desired(device_config=overlay), factory(t))
    assert report.status == "applied", report.error
    assert t.connect_count >= 2  # reconnect happened


@pytest.mark.asyncio
async def test_refused_for_non_lywsd03_hardware():
    cfg = bytearray(CFG55_REPLY)
    cfg[11] = 9  # MJWSD05MMC hw id
    t = FakeTransport(replies(cfg=bytes(cfg)))
    report = await apply_device(desired(device_config={"rf_tx_power_dbm": -5.03}), factory(t))
    assert report.status == "refused"
    assert set_writes(t) == []


@pytest.mark.asyncio
async def test_adv_crypto_flip_warns():
    t = FakeTransport(replies())
    report = await check_device(desired(device_config={"adv_crypto": True}), factory(t))
    assert any("adv_crypto" in w for w in report.warnings)


@pytest.mark.asyncio
async def test_unknown_layout_is_refused_not_unreachable():
    bad = bytearray(CFG55_REPLY)
    bad[8] = 42  # unknown RF code
    t = FakeTransport(replies(cfg=bytes(bad)))
    report = await check_device(desired(device_config={}), factory(t))
    assert report.status == "refused"
    assert "dump" in (report.error or "")


@pytest.mark.asyncio
async def test_close_explosion_does_not_crash():
    class BadClose(FakeTransport):
        async def close(self):
            raise RuntimeError("disconnect exploded")

    live_cfg = {k: v for k, v in parse_cfg55(CFG55_REPLY).items() if not k.startswith("_")}
    d = desired(device_config=live_cfg, comfort={"temp_lo_c": 21.0, "temp_hi_c": 26.0,
                                                  "humi_lo_pct": 30.0, "humi_hi_pct": 60.0})
    report = await check_device(d, factory(BadClose(replies())))
    assert report.status == "converged"


@pytest.mark.asyncio
async def test_encode_error_is_config_error_and_writes_nothing():
    # fw 0x40 reply: screen_off overlay is invalid there
    cfg40 = bytes([0x55, 0x40, 0x87, 0x10, 0, 0, 40, 4, 169, 49, 49, 4, 60])
    t = FakeTransport(replies(cfg=cfg40))
    report = await apply_device(desired(device_config={"screen_off": True}), factory(t))
    assert report.status == "config-error"
    assert [w for w in t.writes if len(w) > 1] == []


@pytest.mark.asyncio
async def test_bindkey_precedes_cfg_write():
    from atc_fleet.codec import encode_bthome_bindkey
    overlay = {"adv_crypto": True, "rf_tx_power_dbm": -5.03, "rf_tx_supply": "vant"}
    newkey = "ffeeddccbbaa99887766554433221100"
    applied_cfg = bytes([0x55, 0x59]) + encode_cfg55(parse_cfg55(CFG55_REPLY), overlay)[1:]
    r = replies()
    r[0x55] = [CFG55_REPLY, applied_cfg]
    r[0x20] = [COMFORT_REPLY, COMFORT_REPLY]
    r[0x01] = [NAME_REPLY, NAME_REPLY]
    r[0x18] = [b"\x18" + bytes.fromhex(KEY), b"\x18" + bytes.fromhex(newkey)]
    t = FakeTransport(r)
    d = desired(device_config=overlay)
    d.secrets = {"bthome_bindkey": newkey}
    report = await apply_device(d, factory(t))
    assert report.status == "applied", report.error
    sets = [w for w in t.writes if len(w) > 1]
    assert sets[0] == encode_bthome_bindkey(newkey)


@pytest.mark.asyncio
async def test_transport_explosion_is_unreachable_not_traceback():
    class Exploding(FakeTransport):
        async def find(self, timeout=None):
            raise RuntimeError("GATT Protocol Error: Unlikely Error")

    report = await check_device(desired(device_config={}), factory(Exploding()))
    assert report.status == "unreachable"


@pytest.mark.asyncio
async def test_unreachable_device():
    t = FakeTransport(found=False)
    report = await check_device(desired(device_config={}), factory(t))
    assert report.status == "unreachable"
