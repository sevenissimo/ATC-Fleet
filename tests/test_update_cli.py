import yaml

from atc_fleet._vendor.ble_ota import UpdateOutcome
from atc_fleet.cli import main
from atc_fleet.client import DeviceClient
from atc_fleet.update import ReleaseInfo
from tests.fake_transport import FakeTransport
from tests.fixtures.atc_example import CFG55_REPLY, COMFORT_REPLY, NAME_REPLY

MAC = "AA:BB:CC:DD:EE:FF"
OTHER = "11:22:33:44:55:66"


def write_inv(tmp_path):
    (tmp_path / "common.yaml").write_text(yaml.safe_dump(
        {"device_config": {"advertising_type": "bthome", "adv_crypto": True}}))
    (tmp_path / "AABBCCDDEEFF.yaml").write_text(yaml.safe_dump(
        {"extends": "common.yaml", "device": {"mac": MAC, "name": "ATC_DDEEFF"}}))
    (tmp_path / "secrets.yaml").write_text(yaml.safe_dump(
        {MAC: {"bthome_bindkey": "00112233445566778899aabbccddeeff"}}))
    return tmp_path


class FakeOta:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    async def __call__(self, mac, release, image, check, force, allowed_hw_ids=None):
        self.calls.append({"mac": mac, "check": check, "force": force})
        return self.outcome


def fetch_ok():
    return ReleaseInfo(0x59, ["bin/ATC_v59.bin"])


def fetch_boom():
    raise RuntimeError("network down")


def fresh_factory():
    def factory(mac):
        replies = {
            0x55: [CFG55_REPLY],
            0x20: [COMFORT_REPLY],
            0x01: [NAME_REPLY],
            0x18: [b"\x18" + b"\x00" * 16],
        }
        return DeviceClient(FakeTransport(replies))
    return factory


def test_update_check_no_yes_ok_exit0(tmp_path, capsys):
    write_inv(tmp_path)
    ota = FakeOta(UpdateOutcome("checked", 0x51, 4, None, 0x59))
    rc = main(["update", "--check", "--inventory", str(tmp_path)],
              make_client=fresh_factory(), version_checker=None,
              ota_update_fn=ota, fetch_release_fn=fetch_ok)
    assert rc == 0
    assert len(ota.calls) == 1 and ota.calls[0]["check"] is True


def test_update_flash_without_yes_exit2_no_calls(tmp_path, capsys):
    write_inv(tmp_path)
    ota = FakeOta(UpdateOutcome("flashed", 0x51, 4, None, 0x59))
    rc = main(["update", "--inventory", str(tmp_path)],
              make_client=fresh_factory(), version_checker=None,
              ota_update_fn=ota, fetch_release_fn=fetch_ok)
    assert rc == 2
    assert ota.calls == []


def test_update_unknown_mac_mixed_exit2_no_calls(tmp_path, capsys):
    write_inv(tmp_path)
    ota = FakeOta(UpdateOutcome("flashed", 0x51, 4, None, 0x59))
    rc = main(["update", MAC, OTHER, "--yes", "--inventory", str(tmp_path)],
              make_client=fresh_factory(), version_checker=None,
              ota_update_fn=ota, fetch_release_fn=fetch_ok)
    assert rc == 2
    assert ota.calls == []


def test_update_release_fetch_failure_exit2_no_calls(tmp_path, capsys):
    write_inv(tmp_path)
    ota = FakeOta(UpdateOutcome("flashed", 0x51, 4, None, 0x59))
    rc = main(["update", "--yes", "--inventory", str(tmp_path)],
              make_client=fresh_factory(), version_checker=None,
              ota_update_fn=ota, fetch_release_fn=fetch_boom)
    assert rc == 2
    assert ota.calls == []


def test_update_flash_happy_path_exit0(tmp_path, capsys):
    write_inv(tmp_path)
    ota = FakeOta(UpdateOutcome("flashed", 0x51, 4, "bin/ATC_v59.bin", 0x59))
    rc = main(["update", MAC, "--yes", "--inventory", str(tmp_path)],
              make_client=fresh_factory(), version_checker=None,
              ota_update_fn=ota, fetch_release_fn=fetch_ok)
    captured = capsys.readouterr()
    assert rc == 0
    assert "flashed" in captured.out
    assert "profile:" in captured.out + captured.err


def test_update_inventory_missing_exit2(tmp_path, capsys):
    ota = FakeOta(UpdateOutcome("checked", 0x51, 4, None, 0x59))
    rc = main(["update", "--check", "--inventory", str(tmp_path / "nope")],
              make_client=fresh_factory(), version_checker=None,
              ota_update_fn=ota, fetch_release_fn=fetch_ok)
    assert rc == 2
    assert ota.calls == []
