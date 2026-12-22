import os
import stat

import pytest
import yaml

from atc_fleet.cli import main

MAC = "AA:BB:CC:DD:EE:FF"
SENTINEL_PIN = "012345"


class CountingFactory:
    def __init__(self):
        self.calls = 0

    def __call__(self, mac):
        self.calls += 1
        raise AssertionError("pin handler must never build a BLE client")


def seq_input(values):
    it = iter(values)
    return lambda prompt="": next(it)


def test_pin_match_saves_and_never_connects(tmp_path, capsys):
    inv = tmp_path / "inv"
    factory = CountingFactory()
    rc = main(["pin", "--mac", MAC, "--inventory", str(inv)],
              make_client=factory, version_checker=None,
              pin_input_fn=seq_input([SENTINEL_PIN, SENTINEL_PIN]))
    captured = capsys.readouterr()
    assert rc == 0
    assert factory.calls == 0
    assert SENTINEL_PIN not in captured.out + captured.err  # PIN never printed
    assert "SIMULATED only" in captured.err
    secrets = yaml.safe_load((inv / "secrets.yaml").read_text())
    assert secrets[MAC]["pin_code"] == SENTINEL_PIN
    if os.name == "posix":
        assert stat.S_IMODE((inv / "secrets.yaml").stat().st_mode) == 0o600


def test_pin_invalid_mac_rejected_before_prompt(tmp_path, capsys):
    inv = tmp_path / "inv"
    prompts = []

    def inp(prompt=""):
        prompts.append(prompt)
        return "123456"

    rc = main(["pin", "--mac", "not-a-mac", "--inventory", str(inv)],
              make_client=CountingFactory(), version_checker=None, pin_input_fn=inp)
    assert rc == 2
    assert prompts == []  # validated before prompting
    assert not (inv / "secrets.yaml").exists()


def test_pin_mismatch_saves_nothing(tmp_path, capsys):
    inv = tmp_path / "inv"
    factory = CountingFactory()
    rc = main(["pin", "--mac", MAC, "--inventory", str(inv)],
              make_client=factory, version_checker=None,
              pin_input_fn=seq_input(["111111", "222222"]))
    assert rc == 2
    assert factory.calls == 0
    assert not (inv / "secrets.yaml").exists()


def test_pin_invalid_format_exit2(tmp_path):
    inv = tmp_path / "inv"
    rc = main(["pin", "--mac", MAC, "--inventory", str(inv)],
              make_client=CountingFactory(), version_checker=None,
              pin_input_fn=seq_input(["12345", "12345"]))
    assert rc == 2
    assert not (inv / "secrets.yaml").exists()


def test_store_pin_code_forces_0600_despite_stale_tmp(tmp_path):
    import os
    import stat

    from atc_fleet.inventory import store_pin_code

    inv = tmp_path / "inv"
    inv.mkdir()
    stale_tmp = inv / "secrets.tmp"
    stale_tmp.write_text("stale")
    os.chmod(stale_tmp, 0o644)
    store_pin_code(inv, MAC, "123456")
    assert stat.S_IMODE((inv / "secrets.yaml").stat().st_mode) == 0o600


def test_store_pin_code_dedups_lowercase_key(tmp_path):
    import yaml as _yaml

    from atc_fleet.inventory import store_pin_code

    inv = tmp_path / "inv"
    inv.mkdir()
    (inv / "secrets.yaml").write_text(_yaml.safe_dump(
        {MAC.lower(): {"bthome_bindkey": "00112233445566778899aabbccddeeff"}}))
    store_pin_code(inv, MAC, "654321")
    data = _yaml.safe_load((inv / "secrets.yaml").read_text())
    assert list(data.keys()) == [MAC]
    assert data[MAC]["pin_code"] == "654321"
    assert data[MAC]["bthome_bindkey"] == "00112233445566778899aabbccddeeff"


def test_pin_save_merges_existing_secrets(tmp_path):
    inv = tmp_path / "inv"
    inv.mkdir(parents=True)
    existing = {MAC: {"bthome_bindkey": "00112233445566778899aabbccddeeff"}}
    (inv / "secrets.yaml").write_text(yaml.safe_dump(existing))
    rc = main(["pin", "--mac", MAC, "--inventory", str(inv)],
              make_client=CountingFactory(), version_checker=None,
              pin_input_fn=seq_input(["999999", "999999"]))
    assert rc == 0
    secrets = yaml.safe_load((inv / "secrets.yaml").read_text())
    assert secrets[MAC]["pin_code"] == "999999"
    assert secrets[MAC]["bthome_bindkey"] == "00112233445566778899aabbccddeeff"
