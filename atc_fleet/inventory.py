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
SECTION_KEYS = {"device_config", "comfort", "sensor", "trg", "clock", "trsc"}
_DEVICE_CONFIG_KEYS = set(_CFG55_KEYS)
_COMFORT_KEYS = {"temp_lo_c", "temp_hi_c", "humi_lo_pct", "humi_hi_pct"}
_SECRET_KEYS = {"bthome_bindkey", "xiaomi_token", "xiaomi_bindkey", "pin_code"}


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


_SENSOR_KEYS = {"temp_k", "humi_k", "temp_z_c", "humi_z_pct"}
_TRG_KEYS = {"temp_threshold_c", "humidity_threshold_pct", "temp_hysteresis_c",
             "humidity_hysteresis_pct", "reed_mode", "reed_invert", "reed_report_s"}
_CLOCK_KEYS = {"delta"}
_TRSC_KEYS = {"interval_s", "mac"}


def _num(ctx: str, sec: str, key: str, v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError) as e:
        raise InventoryError(f"{ctx}: {sec}.{key}={v!r} is not a number") from e


def _validate_sections(sections: dict, ctx: str):
    _check_keys("section", sections, SECTION_KEYS, ctx)
    for sec, allowed in (("sensor", _SENSOR_KEYS), ("trg", _TRG_KEYS),
                         ("clock", _CLOCK_KEYS), ("trsc", _TRSC_KEYS)):
        vals = sections.get(sec, {})
        if not isinstance(vals, dict):
            raise InventoryError(f"{ctx}: {sec} must be a mapping")
        _check_keys(sec, vals, allowed, ctx)
    def _int_field(sec: str, key: str, v) -> int:
        f = _num(ctx, sec, key, v)
        if f != int(f):
            raise InventoryError(f"{ctx}: {sec}.{key}={v!r} must be an integer")
        return int(f)

    sen = sections.get("sensor", {})
    for k in ("temp_k", "humi_k"):
        if k in sen and not (0 < _num(ctx, "sensor", k, sen[k]) <= 42949672.95):
            raise InventoryError(f"{ctx}: sensor.{k} out of range (0, 42949672.95]")
    if "temp_z_c" in sen and not (-300 <= _num(ctx, "sensor", "temp_z_c", sen["temp_z_c"]) <= 300):
        raise InventoryError(f"{ctx}: sensor.temp_z_c out of range -300..300")
    if "humi_z_pct" in sen and not (-100 <= _num(ctx, "sensor", "humi_z_pct", sen["humi_z_pct"]) <= 100):
        raise InventoryError(f"{ctx}: sensor.humi_z_pct out of range -100..100")
    trg = sections.get("trg", {})
    if "reed_mode" in trg and trg["reed_mode"] not in ("none", "switch", "counter", "connect"):
        raise InventoryError(f"{ctx}: trg.reed_mode={trg['reed_mode']!r} "
                             "(expected none|switch|counter|connect)")
    if "temp_threshold_c" in trg and not (-40 <= _num(ctx, "trg", "temp_threshold_c", trg["temp_threshold_c"]) <= 125):
        raise InventoryError(f"{ctx}: trg.temp_threshold_c out of range -40..125")
    if "humidity_threshold_pct" in trg and not (0 <= _num(ctx, "trg", "humidity_threshold_pct", trg["humidity_threshold_pct"]) <= 100):
        raise InventoryError(f"{ctx}: trg.humidity_threshold_pct out of range 0..100")
    if "temp_hysteresis_c" in trg and not (-327.67 <= _num(ctx, "trg", "temp_hysteresis_c", trg["temp_hysteresis_c"]) <= 327.67):
        raise InventoryError(f"{ctx}: trg.temp_hysteresis_c out of i16 x0.01 range")
    if "humidity_hysteresis_pct" in trg and not (-327.67 <= _num(ctx, "trg", "humidity_hysteresis_pct", trg["humidity_hysteresis_pct"]) <= 327.67):
        raise InventoryError(f"{ctx}: trg.humidity_hysteresis_pct out of i16 x0.01 range")
    if "reed_report_s" in trg and not (0 <= _int_field("trg", "reed_report_s", trg["reed_report_s"]) <= 65535):
        raise InventoryError(f"{ctx}: trg.reed_report_s out of u16 range")
    clk = sections.get("clock", {})
    if "delta" in clk and not (-32768 <= _int_field("clock", "delta", clk["delta"]) <= 32767):
        raise InventoryError(f"{ctx}: clock.delta out of i16 range")
    trsc = sections.get("trsc", {})
    if trsc:
        if "mac" in trsc and not MAC_RE.match(str(trsc["mac"])):
            raise InventoryError(f"{ctx}: trsc.mac={trsc['mac']!r} is not a MAC address")
        if "interval_s" in trsc and not (0 <= _int_field("trsc", "interval_s", trsc["interval_s"]) <= 4294967295):
            raise InventoryError(f"{ctx}: trsc.interval_s out of u32 range")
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
        if "pin_code" in vals:
            raw_pin = vals["pin_code"]
            if isinstance(raw_pin, int) and not isinstance(raw_pin, bool):
                raise InventoryError(
                    f"{ctx}: pin_code for {mac} must be a quoted 6-digit string "
                    "(unquoted values load as numbers, losing leading zeros)")
            pin = str(raw_pin)
            if len(pin) != 6 or not pin.isdigit():
                raise InventoryError(f"{ctx}: pin_code for {mac} must be exactly 6 digits")
        try:
            if "bthome_bindkey" in vals:
                encode_bthome_bindkey(str(vals["bthome_bindkey"]))
            if "xiaomi_token" in vals or "xiaomi_bindkey" in vals:
                if "xiaomi_token" not in vals or "xiaomi_bindkey" not in vals:
                    raise CodecError("xiaomi_token and xiaomi_bindkey must be given together")
                encode_xiaomi_keys(str(vals["xiaomi_token"]), str(vals["xiaomi_bindkey"]))
        except CodecError as e:
            raise InventoryError(f"{ctx}: invalid secret for {mac}: {e}") from e


def load_secrets_for_mac(inventory_dir: Path, mac: str) -> dict:
    """Read one MAC's secrets directly (no full inventory load).

    Used by standalone identity operations, incl. recovery targets
    that may not have a device file in the inventory.
    """
    path = Path(inventory_dir) / "secrets.yaml"
    if not path.exists():
        raise InventoryError(f"secrets.yaml not found in {inventory_dir}")
    data = _load_yaml(path)
    mac_u = mac.upper()
    entry = data.get(mac_u) or data.get(mac_u.lower())
    if not isinstance(entry, dict):
        raise InventoryError(f"secrets.yaml: no secrets for {mac_u}")
    # Validate only the Mi keys this loader exists for: a malformed
    # pin_code must not block Mi writes (full validation happens in
    # load_inventory for fleet-wide operations).
    subset = {k: entry[k] for k in ("xiaomi_token", "xiaomi_bindkey") if k in entry}
    if subset:
        _validate_secrets({mac_u: subset}, "secrets.yaml")
    return {k: str(v) for k, v in entry.items()}


def store_pin_code(inventory_dir: Path, mac: str, pin: str) -> Path:
    """Persist pin_code for a MAC into secrets.yaml (atomic, mode 0600)."""
    import os as _os

    mac_u = mac.upper()
    if not MAC_RE.match(mac_u):
        raise InventoryError(f"invalid MAC address: {mac!r}")
    inventory_dir = Path(inventory_dir)
    inventory_dir.mkdir(parents=True, exist_ok=True)
    path = inventory_dir / "secrets.yaml"
    existing: dict = {}
    if path.exists():
        loaded = _load_yaml(path)
        if not isinstance(loaded, dict):
            raise InventoryError(f"{path}: top level must be a mapping")
        existing = loaded
    entry = existing.get(mac_u) or existing.get(mac_u.lower()) or {}
    if not isinstance(entry, dict):
        raise InventoryError(f"{path}: entry for {mac_u} must be a mapping")
    entry["pin_code"] = pin
    existing.pop(mac_u.lower(), None)  # dedup lowercase alias
    existing[mac_u] = entry
    tmp = path.with_suffix(".tmp")
    fd = _os.open(tmp, _os.O_WRONLY | _os.O_CREAT | _os.O_TRUNC, 0o600)
    try:
        _os.fchmod(fd, 0o600)  # pre-existing tmp may carry looser mode
        with _os.fdopen(fd, "w") as fh:
            fh.write(yaml.safe_dump(existing, sort_keys=False))
            fh.flush()
            _os.fsync(fh.fileno())
    except BaseException:
        try:
            _os.unlink(tmp)
        except OSError:
            pass
        raise
    _os.replace(tmp, path)
    return path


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
    if "trsc" in common:
        raise InventoryError("common.yaml: trsc is a per-device section only "
                             "(declare it in <MAC>.yaml, never in common.yaml)")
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
