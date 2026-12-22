import yaml

import pytest

from atc_fleet.inventory import InventoryError, load_inventory

MAC = "AA:BB:CC:DD:EE:FF"
KEY = "00112233445566778899aabbccddeeff"


def write_inv(tmp_path, common_extra=None, device_extra=None):
    common = {"device_config": {"advertising_type": "bthome", "adv_crypto": True}}
    if common_extra:
        common.update(common_extra)
    (tmp_path / "common.yaml").write_text(yaml.safe_dump(common))
    device = {"extends": "common.yaml", "device": {"mac": MAC, "name": "ATC_DDEEFF"}}
    if device_extra:
        device.update(device_extra)
    (tmp_path / "AABBCCDDEEFF.yaml").write_text(yaml.safe_dump(device))
    (tmp_path / "secrets.yaml").write_text(yaml.safe_dump({MAC: {"bthome_bindkey": KEY}}))
    return tmp_path


def test_trsc_in_common_rejected(tmp_path):
    write_inv(tmp_path, common_extra={"trsc": {"interval_s": 60, "mac": MAC}})
    with pytest.raises(InventoryError, match="trsc"):
        load_inventory(tmp_path)


def test_trsc_per_device_ok(tmp_path):
    write_inv(tmp_path, device_extra={"trsc": {"interval_s": 60, "mac": MAC}})
    inv = load_inventory(tmp_path)
    assert inv[MAC].sections["trsc"]["interval_s"] == 60


def test_sensor_and_other_sections_validation(tmp_path):
    write_inv(tmp_path, device_extra={"sensor": {"temp_k": 0}})
    with pytest.raises(InventoryError):
        load_inventory(tmp_path)
    write_inv(tmp_path, device_extra={"clock": {"delta": 99999}})
    with pytest.raises(InventoryError):
        load_inventory(tmp_path)
    write_inv(tmp_path, device_extra={"trg": {"reed_mode": "bogus"}})
    with pytest.raises(InventoryError, match="reed_mode"):
        load_inventory(tmp_path)
    write_inv(tmp_path, device_extra={"sensor": {"temp_k": 655.36, "temp_z_c": -0.4},
                                      "clock": {"delta": -120},
                                      "trg": {"temp_threshold_c": 21.0, "reed_mode": "switch"}})
    inv = load_inventory(tmp_path)
    assert inv[MAC].sections["sensor"]["temp_z_c"] == -0.4
    assert inv[MAC].sections["clock"]["delta"] == -120


def test_unquoted_int_pin_code_rejected_but_mi_load_survives(tmp_path):
    # Hand-edited YAML: pin_code: 012345 loads as an int (octal!) — the
    # full inventory must reject it with a clear message, while the
    # per-MAC Mi loader must not be poisoned by it.
    from atc_fleet.inventory import load_secrets_for_mac

    write_inv(tmp_path, {}, {"device": {"mac": MAC}})
    (tmp_path / "secrets.yaml").write_text(
        f"{MAC}:\n  bthome_bindkey: '{KEY}'\n"
        "  xiaomi_token: '00112233445566778899aabb'\n"
        "  xiaomi_bindkey: 'ffeeddccbbaa99887766554433221100'\n"
        "  pin_code: 012345\n")
    with pytest.raises(InventoryError, match="pin_code"):
        load_inventory(tmp_path)
    secrets = load_secrets_for_mac(tmp_path, MAC)
    assert secrets["xiaomi_token"] == "00112233445566778899aabb"


def test_phaseb_range_validation(tmp_path):
    for extra in ({"trg": {"temp_hysteresis_c": 99999.0}},
                  {"trg": {"reed_report_s": 70000}},
                  {"sensor": {"temp_k": 1e9}},
                  {"clock": {"delta": 1.5}},
                  {"trsc": {"interval_s": 1.5, "mac": MAC}}):
        write_inv(tmp_path, device_extra=extra)
        with pytest.raises(InventoryError):
            load_inventory(tmp_path)
