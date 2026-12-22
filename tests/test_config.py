import yaml

import pytest

from atc_fleet.cli import main
from atc_fleet.client import DeviceClient
from atc_fleet.config import ConfigError, default_config_path, load_config
from tests.fake_transport import FakeTransport
from tests.fixtures.atc_example import CFG55_REPLY, COMFORT_REPLY, NAME_REPLY

MAC = "AA:BB:CC:DD:EE:FF"
KEY = "00112233445566778899aabbccddeeff"


def test_load_config_missing_file_defaults(tmp_path):
    cfg = load_config(tmp_path / "config.toml")
    assert cfg.inventory is None and cfg.no_version_check is False and cfg.debug is False


def test_load_config_valid(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('inventory = "/somewhere/inv"\nno_version_check = true\ndebug = true\n')
    cfg = load_config(p)
    assert cfg.inventory == "/somewhere/inv" and cfg.no_version_check is True and cfg.debug is True


def test_load_config_malformed_and_unknown_key(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text("inventory = [unclosed\n")
    with pytest.raises(ConfigError):
        load_config(p)
    p.write_text('bogus_key = 1\n')
    with pytest.raises(ConfigError, match="bogus_key"):
        load_config(p)
    p.write_text('no_version_check = "yes"\n')
    with pytest.raises(ConfigError):
        load_config(p)


def test_default_config_path_xdg(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert default_config_path() == tmp_path / "xdg" / "atc-fleet" / "config.toml"


class StubChecker:
    def __init__(self, value=0x59):
        self.value = value
        self.calls = 0

    def latest(self):
        self.calls += 1
        return self.value


def make_inv(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "common.yaml").write_text(yaml.safe_dump(
        {"device_config": {"advertising_type": "bthome", "adv_crypto": True}}))
    (tmp_path / "AABBCCDDEEFF.yaml").write_text(yaml.safe_dump(
        {"extends": "common.yaml", "device": {"mac": MAC}}))
    (tmp_path / "secrets.yaml").write_text(yaml.safe_dump({MAC: {"bthome_bindkey": KEY}}))
    return tmp_path


def replies():
    return {0x55: [CFG55_REPLY], 0x20: [COMFORT_REPLY], 0x01: [NAME_REPLY],
            0x18: [b"\x18" + bytes.fromhex(KEY)]}


def factory(t):
    return lambda mac: DeviceClient(t)


def test_cli_defaults_to_xdg_inventory_dir(tmp_path, monkeypatch):
    # No config file at all: inventory is found under $XDG_CONFIG_HOME/atc-fleet/inventory/
    inv = make_inv(tmp_path / "xdgcfg" / "atc-fleet" / "inventory")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdgcfg"))
    monkeypatch.delenv("ATC_FLEET_NO_VERSION_CHECK", raising=False)
    t = FakeTransport(replies())
    rc = main(["check", MAC], make_client=factory(t), version_checker=StubChecker())
    assert rc in (0, 1)  # inventory found via XDG default, not rc=2 load error


def test_cli_uses_config_inventory_when_flag_omitted(tmp_path, monkeypatch):
    inv = make_inv(tmp_path / "inv")
    cfgdir = tmp_path / "cfg"
    (cfgdir / "atc-fleet").mkdir(parents=True)
    (cfgdir / "atc-fleet" / "config.toml").write_text(f'inventory = "{inv}"\n')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfgdir))
    t = FakeTransport(replies())
    rc = main(["check", MAC], make_client=factory(t), version_checker=StubChecker())
    assert rc in (0, 1)  # inventory found (not rc=2 load error)


def test_cli_flag_inventory_overrides_config(tmp_path, monkeypatch):
    inv = make_inv(tmp_path / "inv")
    cfgdir = tmp_path / "cfg"
    (cfgdir / "atc-fleet").mkdir(parents=True)
    (cfgdir / "atc-fleet" / "config.toml").write_text('inventory = "/nonexistent/inv"\n')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfgdir))
    t = FakeTransport(replies())
    rc = main(["check", "--inventory", str(inv), MAC], make_client=factory(t), version_checker=StubChecker())
    assert rc in (0, 1)


def test_config_no_version_check_blocks_fetch(tmp_path, monkeypatch, capsys):
    inv = make_inv(tmp_path / "inv")
    cfgdir = tmp_path / "cfg"
    (cfgdir / "atc-fleet").mkdir(parents=True)
    (cfgdir / "atc-fleet" / "config.toml").write_text('no_version_check = true\n')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfgdir))
    checker = StubChecker()
    t = FakeTransport(replies())
    main(["check", "--inventory", str(inv), MAC], make_client=factory(t),
         version_checker=checker, stderr_isatty=True)
    assert checker.calls == 0
    assert "firmware" not in capsys.readouterr().err


def test_version_check_flag_overrides_config_optout(tmp_path, monkeypatch, capsys):
    inv = make_inv(tmp_path / "inv")
    cfgdir = tmp_path / "cfg"
    (cfgdir / "atc-fleet").mkdir(parents=True)
    (cfgdir / "atc-fleet" / "config.toml").write_text('no_version_check = true\n')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfgdir))
    checker = StubChecker()
    cfg = bytearray(CFG55_REPLY)
    cfg[1] = 0x51  # older than stub latest 0x59 -> banner expected
    r = replies()
    r[0x55] = [bytes(cfg)]
    t = FakeTransport(r)
    main(["check", "--inventory", str(inv), "--version-check", MAC],
         make_client=factory(t), version_checker=checker, stderr_isatty=False)
    assert checker.calls == 1
    assert "firmware 5.1" in capsys.readouterr().err
