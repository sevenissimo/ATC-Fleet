import yaml

from atc_fleet.cli import main
from atc_fleet.client import DeviceClient
from tests.fake_transport import FakeTransport
from tests.fixtures.atc_example import CFG55_REPLY, COMFORT_REPLY, NAME_REPLY

MAC = "AA:BB:CC:DD:EE:FF"
MAC2 = "AA:BB:CC:DD:EE:02"
KEY = "00112233445566778899aabbccddeeff"


def replies(smiley_name=NAME_REPLY):
    return {0x55: [CFG55_REPLY], 0x20: [COMFORT_REPLY], 0x01: [smiley_name],
            0x18: [b"\x18" + bytes.fromhex(KEY)]}


def inv_dir(tmp_path, mac=MAC, rf_dbm=0.04):
    (tmp_path / "common.yaml").write_text(yaml.safe_dump({
        "device_config": {"advertising_type": "bthome", "adv_crypto": False,
                          "rf_tx_power_dbm": rf_dbm, "rf_tx_supply": "vant"},
        "comfort": {"temp_lo_c": 21.0}}))
    fname = mac.replace(":", "") + ".yaml"
    (tmp_path / fname).write_text(yaml.safe_dump({
        "extends": "common.yaml", "device": {"mac": mac, "name": "ATC_DDEEFF"}}))
    (tmp_path / "secrets.yaml").write_text(yaml.safe_dump({MAC: {"bthome_bindkey": KEY}, MAC2: {"bthome_bindkey": KEY}}))
    return tmp_path


def factory(transports):
    return lambda mac: DeviceClient(transports[mac])


def test_check_converged_exit0(tmp_path, capsys):
    d = inv_dir(tmp_path)
    t = FakeTransport(replies())
    rc = main(["check", "--inventory", str(d)], make_client=factory({MAC: t}))
    assert rc == 0
    assert MAC in capsys.readouterr().out


def test_check_drift_exit1(tmp_path):
    d = inv_dir(tmp_path, rf_dbm=-5.03)
    t = FakeTransport(replies())
    rc = main(["check", "--inventory", str(d)], make_client=factory({MAC: t}))
    assert rc == 1


def test_mixed_unreachable_and_drift_exit2_both_reported(tmp_path, capsys):
    d = inv_dir(tmp_path, rf_dbm=-5.03)
    fname2 = MAC2.replace(":", "") + ".yaml"
    (d / fname2).write_text(yaml.safe_dump({"extends": "common.yaml", "device": {"mac": MAC2}}))
    transports = {MAC: FakeTransport(replies()), MAC2: FakeTransport(found=False)}
    rc = main(["check", "--inventory", str(d)], make_client=factory(transports))
    out = capsys.readouterr().out
    assert rc == 2
    assert MAC in out and MAC2 in out and "drift" in out and "unreachable" in out


def test_unknown_mac_is_exit2(tmp_path):
    d = inv_dir(tmp_path)
    rc = main(["check", "--inventory", str(d), "AA:BB:CC:00:00:00"],
              make_client=factory({MAC: FakeTransport(replies())}))
    assert rc == 2


def test_dump_masks_bindkey(tmp_path, capsys):
    d = inv_dir(tmp_path)
    t = FakeTransport(replies())
    rc = main(["dump", "--mac", MAC, "--inventory", str(d)], make_client=factory({MAC: t}))
    out = capsys.readouterr().out
    assert rc == 0
    assert KEY not in out and "masked" in out
    assert CFG55_REPLY.hex() in out


def test_empty_inventory_check_is_rc2(tmp_path):
    rc = main(["check", "--inventory", str(tmp_path)], make_client=factory({}))
    assert rc == 2


def test_malformed_inventory_yaml_is_rc2_not_traceback(tmp_path):
    (tmp_path / "common.yaml").write_text("device_config: [unclosed\n")
    rc = main(["check", "--inventory", str(tmp_path)], make_client=factory({}))
    assert rc == 2


def test_capture_extracts_bindkey_from_device_by_default(tmp_path, capsys):
    t = FakeTransport(replies())
    rc = main(["capture", "--mac", MAC, "--inventory", str(tmp_path)], make_client=factory({MAC: t}))
    assert rc == 0
    assert KEY not in capsys.readouterr().out  # never printed
    secrets = yaml.safe_load((tmp_path / "secrets.yaml").read_text())
    assert secrets[MAC]["bthome_bindkey"] == KEY
    import os as _os
    import stat as _stat
    if _os.name == "posix":
        assert _stat.S_IMODE((tmp_path / "secrets.yaml").stat().st_mode) == 0o600


def test_capture_no_secrets_skips_extraction(tmp_path):
    t = FakeTransport(replies())
    rc = main(["capture", "--mac", MAC, "--inventory", str(tmp_path), "--no-capture-secrets"],
              make_client=factory({MAC: t}))
    assert rc == 0
    assert not (tmp_path / "secrets.yaml").exists()


def test_capture_refuses_overwrite_without_force(tmp_path, capsys):
    (tmp_path / "common.yaml").write_text("device_config: {}\n")
    t = FakeTransport(replies())
    rc = main(["capture", "--mac", MAC, "--inventory", str(tmp_path)], make_client=factory({MAC: t}))
    assert rc == 2
    rc2 = main(["capture", "--mac", MAC, "--inventory", str(tmp_path), "--force"],
               make_client=factory({MAC: FakeTransport(replies())}))
    assert rc2 == 0
    assert (tmp_path / (MAC.replace(":", "") + ".yaml")).exists()
