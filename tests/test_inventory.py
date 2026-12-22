import os
import stat

import pytest
import yaml

from atc_fleet.inventory import (
    InventoryError, deep_merge, emit_common_yaml, emit_device_yaml,
    load_inventory, warn_if_secrets_permissive,
)

MAC = "AA:BB:CC:DD:EE:FF"
KEY = "00112233445566778899aabbccddeeff"


def write_inv(tmp_path, common, device, secrets=None):
    (tmp_path / "common.yaml").write_text(yaml.safe_dump(common))
    (tmp_path / "AABBCCDDEEFF.yaml").write_text(yaml.safe_dump(device))
    if secrets is not None:
        (tmp_path / "secrets.yaml").write_text(yaml.safe_dump(secrets))


COMMON = {
    "device_config": {"advertising_type": "bthome", "adv_crypto": True,
                      "advertising_interval_ms": 2500, "rf_tx_power_dbm": 0.04,
                      "rf_tx_supply": "vant"},
    "comfort": {"temp_lo_c": 21.0},
}
DEVICE = {
    "extends": "common.yaml",
    "device": {"mac": MAC, "name": "ATC_DDEEFF"},
    "device_config": {"rf_tx_power_dbm": -5.03},
}
SECRETS = {MAC: {"bthome_bindkey": KEY}}


def test_merge_override_and_null_delete():
    base = {"a": {"x": 1, "y": 2}, "b": 1}
    assert deep_merge(base, {"a": {"y": None, "z": 3}, "b": 9}) == {"a": {"x": 1, "z": 3}, "b": 9}


def test_load_merges_common_device_secrets(tmp_path):
    write_inv(tmp_path, COMMON, DEVICE, SECRETS)
    inv = load_inventory(tmp_path)
    d = inv[MAC]
    assert d.name == "ATC_DDEEFF"
    assert d.sections["device_config"]["advertising_interval_ms"] == 2500
    assert d.sections["device_config"]["rf_tx_power_dbm"] == -5.03  # override wins
    assert d.secrets["bthome_bindkey"] == KEY
    assert d.xiaomi_enabled is False


def test_example_files_are_ignored_by_loader(tmp_path):
    write_inv(tmp_path, COMMON, DEVICE, SECRETS)
    (tmp_path / "common.example.yaml").write_text("anything: [unrelated]\n")
    (tmp_path / "secrets.example.yaml").write_text("note: placeholder\n")
    inv = load_inventory(tmp_path)
    assert list(inv) == [MAC]


def test_missing_common_yaml_rejected(tmp_path):
    (tmp_path / "AABBCCDDEEFF.yaml").write_text(yaml.safe_dump(DEVICE))
    (tmp_path / "secrets.yaml").write_text(yaml.safe_dump(SECRETS))
    with pytest.raises(InventoryError, match="common.yaml"):
        load_inventory(tmp_path)


def test_malformed_yaml_rejected_as_inventory_error(tmp_path):
    write_inv(tmp_path, COMMON, DEVICE, SECRETS)
    (tmp_path / "common.yaml").write_text("device_config: [unclosed\n")
    with pytest.raises(InventoryError):
        load_inventory(tmp_path)


def test_bad_comfort_and_device_config_values_rejected(tmp_path):
    bad_common = {**COMMON, "comfort": {"temp_lo_c": "abc"}}
    write_inv(tmp_path, bad_common, DEVICE, SECRETS)
    with pytest.raises(InventoryError):
        load_inventory(tmp_path)
    bad_common2 = {**COMMON, "device_config": {**COMMON["device_config"],
                                                "advertising_type": "bthomee"}}
    write_inv(tmp_path, bad_common2, DEVICE, SECRETS)
    with pytest.raises(InventoryError, match="advertising_type"):
        load_inventory(tmp_path)
    bad_common3 = {**COMMON, "device_config": {**COMMON["device_config"],
                                                "advertising_interval_ms": 99999}}
    write_inv(tmp_path, bad_common3, DEVICE, SECRETS)
    with pytest.raises(InventoryError, match="advertising_interval_ms"):
        load_inventory(tmp_path)


def test_permissive_secrets_warning_printed_on_load(tmp_path, capsys):
    write_inv(tmp_path, COMMON, DEVICE, SECRETS)
    os.chmod(tmp_path / "secrets.yaml", 0o644)
    if os.name == "posix":
        load_inventory(tmp_path)
        assert "chmod 600" in capsys.readouterr().err


def test_unknown_key_rejected(tmp_path):
    bad = {**COMMON, "device_config": {**COMMON["device_config"], "advertising_intervall_ms": 100}}
    write_inv(tmp_path, bad, DEVICE, SECRETS)
    with pytest.raises(InventoryError, match="advertising_intervall_ms"):
        load_inventory(tmp_path)


def test_bad_secret_length_rejected_before_use(tmp_path):
    write_inv(tmp_path, COMMON, DEVICE, {MAC: {"bthome_bindkey": "abcd"}})
    with pytest.raises(InventoryError, match="bthome_bindkey"):
        load_inventory(tmp_path)


def test_missing_required_secret_rejected(tmp_path):
    write_inv(tmp_path, COMMON, DEVICE, {MAC: {}})
    with pytest.raises(InventoryError, match="bthome_bindkey"):
        load_inventory(tmp_path)


def test_mac_filename_mismatch_rejected(tmp_path):
    bad = {"extends": "common.yaml", "device": {"mac": "AA:BB:CC:00:00:00"}}
    write_inv(tmp_path, COMMON, bad, SECRETS)
    with pytest.raises(InventoryError):
        load_inventory(tmp_path)


@pytest.mark.skipif(os.name != "posix", reason="permission bits are POSIX-only")
def test_secrets_permission_warning(tmp_path):
    p = tmp_path / "secrets.yaml"
    p.write_text("x: y\n")
    os.chmod(p, 0o644)
    assert warn_if_secrets_permissive(p) is not None
    os.chmod(p, 0o600)
    assert warn_if_secrets_permissive(p) is None
    assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_emit_common_yaml_roundtrips_public_fields():
    live = {
        "device_config": {"advertising_type": "bthome", "_ver": 0x59, "smiley": 5,
                          "rf_tx_power_dbm": 0.04, "rf_tx_supply": "vant"},
        "comfort": {"temp_lo_c": 21.0},
    }
    text = emit_common_yaml(live)
    parsed = yaml.safe_load(text)
    assert parsed["device_config"]["smiley"] == 5
    assert "_ver" not in parsed["device_config"]
    assert "advertising_type: bthome" in text


def test_emit_device_yaml_contains_identity_and_rf_override():
    text = emit_device_yaml(MAC, "ATC_DDEEFF", {"rf_tx_power_dbm": -5.03, "rf_tx_supply": "vant"})
    parsed = yaml.safe_load(text)
    assert parsed["extends"] == "common.yaml"
    assert parsed["device"]["mac"] == MAC
    assert parsed["device_config"]["rf_tx_power_dbm"] == -5.03
