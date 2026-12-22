"""Declarative YAML inventory: common.yaml + <MAC>.yaml per device + secrets.yaml."""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .codec import (
    _ADV_CODES, _CFG55_KEYS, CodecError, encode_bthome_bindkey, encode_xiaomi_keys, rf_code,
)

MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
SECTION_KEYS = {"device_config", "comfort"}
_DEVICE_CONFIG_KEYS = set(_CFG55_KEYS)
_COMFORT_KEYS = {"temp_lo_c", "temp_hi_c", "humi_lo_pct", "humi_hi_pct"}
_SECRET_KEYS = {"bthome_bindkey", "xiaomi_token", "xiaomi_bindkey"}


class InventoryError(ValueError):
    pass


@dataclass
class DeviceDesired:
    mac: str
    name: str | None = None
    sections: dict = field(default_factory=dict)
    secrets: dict = field(default_factory=dict)
    xiaomi_enabled: bool = False
    source: str = ""


def deep_merge(base: dict, overlay: dict) -> dict:
    out = dict(base)
    for k, v in overlay.items():
        if v is None:
            out.pop(k, None)
        elif isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        raise InventoryError(f"missing file: {path}")
    try:
        data = yaml.safe_load(path.read_text())
    except yaml.YAMLError as e:
        raise InventoryError(f"{path}: invalid YAML: {e}") from e
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise InventoryError(f"{path}: top level must be a mapping")
    return data


def _check_keys(container: str, data: dict, allowed: set[str], ctx: str):
    bad = set(data) - allowed
    if bad:
        raise InventoryError(f"{ctx}: unknown {container} keys: {sorted(bad)}")


def _validate_sections(sections: dict, ctx: str):
    _check_keys("section", sections, SECTION_KEYS, ctx)
    dc = sections.get("device_config", {})
    if not isinstance(dc, dict):
        raise InventoryError(f"{ctx}: device_config must be a mapping")
    _check_keys("device_config", dc, _DEVICE_CONFIG_KEYS, ctx)
    cf = sections.get("comfort", {})
    if not isinstance(cf, dict):
        raise InventoryError(f"{ctx}: comfort must be a mapping")
    _check_keys("comfort", cf, _COMFORT_KEYS, ctx)
    for k, v in cf.items():
        limit = 100.0 if "pct" in k else 125.0
        lo = 0.0 if "pct" in k else -40.0
        try:
            fv = float(v)
        except (TypeError, ValueError) as e:
            raise InventoryError(f"{ctx}: comfort.{k}={v!r} is not a number") from e
        if not (lo <= fv <= limit):
            raise InventoryError(f"{ctx}: comfort.{k}={v} out of range {lo}..{limit}")
    _validate_dc_values(dc, ctx)


def _validate_dc_values(dc: dict, ctx: str):
    def num(key):
        try:
            return float(dc[key])
        except (TypeError, ValueError) as e:
            raise InventoryError(f"{ctx}: device_config.{key}={dc[key]!r} is not a number") from e

    if "advertising_type" in dc and str(dc["advertising_type"]) not in _ADV_CODES:
        raise InventoryError(f"{ctx}: device_config.advertising_type={dc['advertising_type']!r} "
                             f"(expected one of {sorted(_ADV_CODES)})")
    if "advertising_interval_ms" in dc:
        ms = num("advertising_interval_ms")
        if not (62.5 <= ms <= 10000) or abs(round(ms / 62.5) * 62.5 - ms) > 1e-9:
            raise InventoryError(f"{ctx}: device_config.advertising_interval_ms={ms} "
                                 "must be a multiple of 62.5 in 62.5..10000")
    if "measure_interval" in dc and not (1 <= num("measure_interval") <= 255):
        raise InventoryError(f"{ctx}: device_config.measure_interval out of range 1..255")
    if "connect_latency_ms" in dc:
        ms = num("connect_latency_ms")
        if ms < 20 or ms % 20 != 0 or ms > 4020:
            raise InventoryError(f"{ctx}: device_config.connect_latency_ms={ms} must be 20*(n+1)")
    if "rf_tx_power_dbm" in dc:
        try:
            rf_code(str(dc.get("rf_tx_supply", "vant")), num("rf_tx_power_dbm"))
        except ValueError as e:
            raise InventoryError(f"{ctx}: device_config.rf_tx_power_dbm: {e}") from e
    for key in ("temp_offset_c", "humi_offset_c"):
        if key in dc and not (-12.7 <= num(key) <= 12.7):
            raise InventoryError(f"{ctx}: device_config.{key} out of range -12.7..12.7")
    if "adv_interval_delay" in dc and not (0 <= num("adv_interval_delay") <= 15):
        raise InventoryError(f"{ctx}: device_config.adv_interval_delay out of range 0..15")
    if "event_adv_cnt" in dc and not (0 <= num("event_adv_cnt") <= 255):
        raise InventoryError(f"{ctx}: device_config.event_adv_cnt out of range 0..255")
    if "lcd_min_step_s" in dc:
        s = num("lcd_min_step_s")
        if not (0.5 <= s <= 12.75):
            raise InventoryError(f"{ctx}: device_config.lcd_min_step_s out of range 0.5..12.75")
    if "memo_averaging" in dc and not (0 <= num("memo_averaging") <= 255):
        raise InventoryError(f"{ctx}: device_config.memo_averaging out of range 0..255")


def _validate_secrets(secrets: dict, ctx: str):
    for mac, vals in secrets.items():
        if not MAC_RE.match(str(mac)):
            raise InventoryError(f"{ctx}: bad MAC key {mac!r}")
        if not isinstance(vals, dict):
            raise InventoryError(f"{ctx}: secrets for {mac} must be a mapping")
        _check_keys("secrets", vals, _SECRET_KEYS, ctx)
        try:
            if "bthome_bindkey" in vals:
                encode_bthome_bindkey(str(vals["bthome_bindkey"]))
            if "xiaomi_token" in vals or "xiaomi_bindkey" in vals:
                if "xiaomi_token" not in vals or "xiaomi_bindkey" not in vals:
                    raise CodecError("xiaomi_token and xiaomi_bindkey must be given together")
                encode_xiaomi_keys(str(vals["xiaomi_token"]), str(vals["xiaomi_bindkey"]))
        except CodecError as e:
            raise InventoryError(f"{ctx}: invalid secret for {mac}: {e}") from e


def warn_if_secrets_permissive(path: Path) -> str | None:
    if os.name != "posix" or not path.exists():
        return None
    mode = path.stat().st_mode & 0o777
    if mode & 0o077:
        return f"{path}: mode {mode:03o} is group/world-accessible; recommend chmod 600"
    return None


def load_inventory(directory: str | Path) -> dict[str, DeviceDesired]:
    directory = Path(directory)
    if not directory.is_dir():
        raise InventoryError(f"inventory directory not found: {directory}")
    common_path = directory / "common.yaml"
    if not common_path.exists():
        raise InventoryError(f"missing common.yaml in {directory} "
                             "(create it via `atc-fleet capture` or from common.example.yaml)")
    common = _load_yaml(common_path)
    _validate_sections(common, "common.yaml")

    secrets: dict = {}
    secrets_path = directory / "secrets.yaml"
    if secrets_path.exists():
        warning = warn_if_secrets_permissive(secrets_path)
        if warning:
            print(f"warning: {warning}", file=sys.stderr)
        secrets = _load_yaml(secrets_path)
        _validate_secrets(secrets, "secrets.yaml")

    devices: dict[str, DeviceDesired] = {}
    for path in sorted(directory.glob("*.yaml")):
        if path.name in ("common.yaml", "secrets.yaml") or path.name.endswith(".example.yaml"):
            continue
        raw = _load_yaml(path)
        ctx = path.name
        _check_keys("top-level", raw, SECTION_KEYS | {"extends", "device", "xiaomi", "secrets_ref"}, ctx)
        dev = raw.get("device") or {}
        _check_keys("device", dev, {"mac", "name"}, ctx)
        mac = str(dev.get("mac", "")).upper()
        if not MAC_RE.match(mac):
            raise InventoryError(f"{ctx}: missing/invalid device.mac")
        if path.stem.upper() != mac.replace(":", ""):
            raise InventoryError(f"{ctx}: filename MAC does not match device.mac {mac}")
        if mac in devices:
            raise InventoryError(f"{ctx}: duplicate MAC {mac}")
        if raw.get("secrets_ref", "secrets.yaml") != "secrets.yaml":
            raise InventoryError(f"{ctx}: only secrets_ref: secrets.yaml is supported")
        xiaomi = raw.get("xiaomi") or {}
        _check_keys("xiaomi", xiaomi, {"enabled"}, ctx)

        base = common
        extends = raw.get("extends")
        if extends:
            ext_path = directory / str(extends)
            if not ext_path.exists():
                raise InventoryError(f"{ctx}: extends target not found: {extends}")
            if ext_path.resolve() != common_path.resolve():
                base = _load_yaml(ext_path)
                _validate_sections(base, str(extends))
        merged = deep_merge({k: v for k, v in base.items() if k in SECTION_KEYS},
                            {k: v for k, v in raw.items() if k in SECTION_KEYS})
        _validate_sections(merged, ctx)

        dev_secrets = {k: str(v).lower() for k, v in
                       (secrets.get(mac) or secrets.get(mac.lower()) or {}).items()}
        dc = merged.get("device_config", {})
        if dc.get("adv_crypto") and "bthome_bindkey" not in dev_secrets:
            raise InventoryError(f"{ctx}: adv_crypto requires secrets.bthome_bindkey for {mac}")
        xiaomi_enabled = bool(xiaomi.get("enabled", False))
        if xiaomi_enabled and ("xiaomi_token" not in dev_secrets or "xiaomi_bindkey" not in dev_secrets):
            raise InventoryError(f"{ctx}: xiaomi.enabled requires xiaomi_token+xiaomi_bindkey for {mac}")

        devices[mac] = DeviceDesired(
            mac=mac,
            name=dev.get("name"),
            sections=merged,
            secrets=dev_secrets,
            xiaomi_enabled=xiaomi_enabled,
            source=path.name,
        )
    return devices


def _ordered_public(sections: dict) -> dict:
    order_dc = ["advertising_type", "adv_crypto", "adv_flags", "bt5phy", "longrange",
                "screen_off", "comfort_smiley", "show_clock", "temp_unit_fahrenheit",
                "show_battery", "tx_measures", "lp_measures", "smiley",
                "temp_offset_c", "humi_offset_c", "adv_interval_delay", "event_adv_cnt",
                "advertising_interval_ms", "measure_interval", "rf_tx_power_dbm",
                "rf_tx_supply", "connect_latency_ms", "lcd_min_step_s", "memo_averaging"]
    out: dict = {}
    for sec in ("device_config", "comfort"):
        vals = {k: v for k, v in (sections.get(sec) or {}).items() if not k.startswith("_")}
        if not vals:
            continue
        keys = order_dc if sec == "device_config" else sorted(vals)
        out[sec] = {k: vals[k] for k in keys if k in vals} | {k: v for k, v in vals.items() if k not in keys}
    return out


def emit_common_yaml(live_sections: dict) -> str:
    return yaml.safe_dump(_ordered_public(live_sections), sort_keys=False, allow_unicode=False)


def emit_device_yaml(mac: str, name: str | None, cfg: dict) -> str:
    device: dict = {"mac": mac}
    if name is not None:
        device["name"] = name
    data: dict = {"extends": "common.yaml", "device": device}
    overrides = {}
    for k in ("rf_tx_power_dbm", "rf_tx_supply"):
        if k in cfg:
            overrides[k] = cfg[k]
    if overrides:
        data["device_config"] = overrides
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=False)
