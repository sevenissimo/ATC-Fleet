"""Check/apply engine: overlay desired state on a fresh live read, write
only drift, re-read and verify (reconnecting if a write dropped the session).
"""

from __future__ import annotations

import struct
import time
from dataclasses import dataclass, field
from typing import Callable

from .client import DeviceClient, ReplyTimeout
from .codec import (
    MTU_EXCHANGE, CodecError, encode_bthome_bindkey, encode_cfg55,
    encode_clock_delta, encode_comfort, encode_name, encode_sensor_cfg,
    encode_trg, encode_trsc, encode_xiaomi_keys,
)
from .diff import DiffEntry, deep_diff
from .inventory import DeviceDesired

LYWSD03_HW_IDS = {0, 3, 4, 5, 10, 14}  # B1.4/B1.9/B1.6/B1.7|B2.0/B1.5/B1.6(2025)
SECRET_PATHS = frozenset({"secrets"})


@dataclass
class DeviceReport:
    mac: str
    status: str  # converged|drift|applied|verify-failed|unreachable|config-error|refused
    entries: list[DiffEntry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    fw_warning: str | None = None  # firmware freshness; TTY-gated in CLI, unlike `warnings`


def firmware_warning(ver: int | None, latest: int | None) -> str | None:
    """Shared freshness banner text for engine/capture/dump paths."""
    if ver is None or latest is None or ver >= latest:
        return None
    return (f"firmware {ver >> 4}.{ver & 15} < latest {latest >> 4}.{latest & 15} "
            "— consider updating (see 'atc-fleet update', Phase D)")


def _public(cfg: dict) -> dict:
    return {k: v for k, v in cfg.items() if not k.startswith("_")}


EXTRA_SECTIONS = ("sensor", "trg", "clock", "trsc")


def _live_section(live: dict, sec: str) -> dict | None:
    val = live.get(sec)
    if val is None:
        return None
    if sec == "clock" and isinstance(val, int):
        return {"delta": val}
    return val


def _supported_sections(live: dict, desired: DeviceDesired, *,
                        sensor_writes_allowed: bool) -> tuple[set[str], list[str]]:
    """Per-section gating (owner decision: skip with warning, never refuse whole device)."""
    cfg = live.get("device_config") or {}
    ver, hw_id = cfg.get("_ver") or 0, cfg.get("_hw_id")
    named = set((live.get("devinfo") or {}).get("services_named") or [])
    parse_errors = set((live.get("_parse_errors") or {}).keys())
    supported: set[str] = set()
    warnings: list[str] = []
    for sec in EXTRA_SECTIONS:
        if sec not in desired.sections:
            continue
        reason: str | None = None
        if sec in parse_errors or _live_section(live, sec) is None:
            reason = "unreadable on this device"
        elif sec == "sensor":
            if not sensor_writes_allowed:
                reason = "sensor coefficients not verified (precondition) — skipped"
            elif named and "ths" not in named:
                reason = "no TH sensor service (0x00 bitmask)"
        elif sec == "trg":
            if named and "th_trg" not in named:
                reason = "no TH trigger service (0x00 bitmask)"
        elif sec == "clock":
            if named and not ({"time_adj", "hadr_clock"} & named):
                reason = "no clock service (0x00 bitmask)"
        elif sec == "trsc":
            if not (ver >= 0x53 and hw_id in LYWSD03_HW_IDS):
                reason = "requires LYWSD03 HW with fw >= 0x53"
        if reason:
            warnings.append(f"section '{sec}' unsupported on this device ({reason}) — skipped")
        else:
            supported.add(sec)
    return supported, warnings


def desired_for(live: dict, desired: DeviceDesired, supported=None) -> dict:
    """Live state overlaid with the declared (partial) desired sections."""
    if supported is None:
        supported = set(desired.sections)
    out: dict = {}
    if "device_config" in live:
        merged = dict(live["device_config"])
        merged.update(desired.sections.get("device_config", {}))
        out["device_config"] = merged
    if "comfort" in live:
        merged = dict(live["comfort"])
        merged.update(desired.sections.get("comfort", {}))
        out["comfort"] = merged
    for sec in EXTRA_SECTIONS:
        live_sec = _live_section(live, sec) if sec in supported else None
        if live_sec is not None:
            merged = dict(live_sec)
            merged.update(desired.sections.get(sec, {}))
            out[sec] = merged
    return out


def _diffs(live: dict, desired: DeviceDesired, supported=None) -> tuple[list[DiffEntry], list[str]]:
    overlaid = desired_for(live, desired, supported=supported)
    entries: list[DiffEntry] = []
    warnings: list[str] = []
    if "device_config" in overlaid:
        entries += deep_diff({"device_config": _public(live["device_config"])},
                             {"device_config": _public(overlaid["device_config"])})
        lc, oc = _public(live["device_config"]), _public(overlaid["device_config"])
        if oc.get("adv_crypto") and not lc.get("adv_crypto"):
            warnings.append("adv_crypto false->true: beacon becomes encrypted; "
                            "receivers must be given the bindkey or they stop decoding")
        if lc.get("adv_crypto") and not oc.get("adv_crypto"):
            warnings.append("adv_crypto true->false: beacon becomes unencrypted; "
                            "receivers expecting encrypted beacons will stop decoding")
        if oc.get("advertising_type") != lc.get("advertising_type"):
            warnings.append(f"advertising_type {lc.get('advertising_type')}->{oc.get('advertising_type')}: "
                            "beacon format changes; receivers may stop decoding")
    if "comfort" in overlaid:
        entries += deep_diff({"comfort": live["comfort"]}, {"comfort": overlaid["comfort"]})
    _ver = (live.get("device_config") or {}).get("_ver") or 0
    for sec in EXTRA_SECTIONS:
        if sec in overlaid:
            live_pub = _public(_live_section(live, sec))
            over_pub = _public(overlaid[sec])
            if sec == "trg":
                if _ver < 0x37:
                    dropped = [k for k in over_pub if k.startswith("reed_")]
                    for k in dropped:
                        over_pub.pop(k, None)
                    if dropped:
                        warnings.append("trg reed settings unsupported on fw <0x37 (dropped from diff)")
                if _ver < 0x26:
                    for k in ("temp_hysteresis_c", "humidity_hysteresis_pct"):
                        if k in over_pub:
                            over_pub[k] = round(float(over_pub[k]) * 10) / 10.0
            entries += deep_diff({sec: live_pub}, {sec: over_pub})
    if desired.name is not None:
        entries += deep_diff({"name": live.get("name", "")}, {"name": desired.name})
    if "bthome_bindkey" in desired.secrets:
        entries += deep_diff(
            {"secrets": {"bthome_bindkey": live.get("_secret_bthome_bindkey")}},
            {"secrets": {"bthome_bindkey": desired.secrets["bthome_bindkey"]}},
            secret_paths=SECRET_PATHS)
    if desired.xiaomi_enabled:
        warnings.append("xiaomi keys are write-only in V1 and cannot be verified by read-back")
    return entries, warnings


def _needs_write(entries: list[DiffEntry]) -> bool:
    return any(e.kind in ("drift", "secret-differ", "secret-missing") for e in entries)


def _section_drift(entries: list[DiffEntry], prefix: str) -> bool:
    return any(e.path.startswith(prefix) for e in entries if e.kind == "drift")


def _build_payloads(live: dict, desired: DeviceDesired, entries: list[DiffEntry],
                    *, set_time: bool, first_pass: bool) -> list[bytes]:
    """Pre-encode every write before any is sent (CodecError => nothing written).

    Order matters: the bindkey goes first, so a dropped session can never
    leave the device beaconing encrypted with the old key (0x55 with
    adv_crypto is written after 0x18).
    """
    payloads: list[bytes] = []
    if any(e.path == "secrets.bthome_bindkey" and e.kind in ("secret-differ", "secret-missing")
           for e in entries):
        payloads.append(encode_bthome_bindkey(desired.secrets["bthome_bindkey"]))
    if _section_drift(entries, "device_config."):
        payloads.append(encode_cfg55(live["device_config"],
                                     desired.sections.get("device_config", {})))
    if _section_drift(entries, "comfort."):
        payloads.append(encode_comfort(live["comfort"], desired.sections.get("comfort", {})))
    if _section_drift(entries, "sensor."):
        payloads.append(encode_sensor_cfg(live["sensor"], desired.sections.get("sensor", {})))
    if _section_drift(entries, "trg."):
        ver = (live.get("device_config") or {}).get("_ver") or 0x59
        payloads.append(encode_trg(live["trg"], desired.sections.get("trg", {}), ver=ver))
    if _section_drift(entries, "clock."):
        payloads.append(encode_clock_delta(int(desired.sections["clock"]["delta"])))
    if _section_drift(entries, "trsc."):
        trsc = desired.sections["trsc"]
        payloads.append(encode_trsc(int(trsc["interval_s"]), str(trsc["mac"])))
    if _section_drift(entries, "name"):
        payloads.append(encode_name(desired.name or ""))
    if desired.xiaomi_enabled:
        payloads.append(MTU_EXCHANGE)
        payloads.append(encode_xiaomi_keys(desired.secrets["xiaomi_token"],
                                           desired.secrets["xiaomi_bindkey"]))
    if set_time and first_pass:
        payloads.append(b"\x23" + struct.pack("<I", int(time.time()) & 0xFFFFFFFF))
    return payloads


def _fw_from_live(report: DeviceReport, live: dict, latest_fw: int | None) -> None:
    cfg = live.get("device_config") or {}
    report.fw_warning = firmware_warning(cfg.get("_ver"), latest_fw)


async def _run(desired: DeviceDesired, make_client: Callable[[str], DeviceClient], *,
               apply: bool, set_time: bool = False, latest_fw: int | None = None,
               sensor_writes_allowed: bool = False) -> DeviceReport:
    report = DeviceReport(mac=desired.mac, status="unreachable")
    client = make_client(desired.mac)
    declared = tuple(s for s in EXTRA_SECTIONS if s in desired.sections)
    try:
        if not await client.open():
            report.error = "device not found during scan"
            return report
        try:
            live = await client.read_state(sections=declared)
        except (ReplyTimeout, ConnectionError, TimeoutError) as e:
            report.error = f"read failed: {e}"
            return report

        _core_errors = {"device_config", "comfort"} & set((live.get("_parse_errors") or {}).keys())
        if _core_errors:
            report.status = "refused"
            report.error = f"unrecognized layout in {', '.join(sorted(_core_errors))}; run dump to inspect raw replies"
            return report

        _fw_from_live(report, live, latest_fw)  # banner also on refused devices
        hw_id = (live.get("device_config") or {}).get("_hw_id")
        if hw_id not in LYWSD03_HW_IDS:
            report.status = "refused"
            report.error = f"unsupported HW id {hw_id} (V1 writes LYWSD03MMC class only)"
            return report

        supported, skip_warnings = _supported_sections(
            live, desired, sensor_writes_allowed=sensor_writes_allowed)
        entries, warnings = _diffs(live, desired, supported=supported)
        report.entries, report.warnings = entries, skip_warnings + warnings
        _fw_from_live(report, live, latest_fw)
        if not apply:
            report.status = "drift" if _needs_write(entries) else "converged"
            return report

        if not _needs_write(entries) and not desired.xiaomi_enabled and not set_time:
            report.status = "converged"
            return report

        for pass_no in range(2):
            try:
                payloads = _build_payloads(live, desired, entries,
                                           set_time=set_time, first_pass=(pass_no == 0))
            except CodecError as e:
                report.status = "config-error"
                report.error = str(e)
                return report
            write_failed = False
            for payload in payloads:
                try:
                    await client.write_no_reply(payload)
                except Exception:
                    write_failed = True
                    break
            if write_failed or not client.transport.is_connected:
                await client.reconnect()
            try:
                live = await client.read_state(sections=declared)
            except Exception:
                await client.reconnect()
                live = await client.read_state(sections=declared)
            if {"device_config", "comfort"} & set((live.get("_parse_errors") or {}).keys()):
                report.status = "verify-failed"
                report.error = "unrecognized layout after write; run dump"
                return report
            supported, skip_warnings = _supported_sections(
                live, desired, sensor_writes_allowed=sensor_writes_allowed)
            entries, warnings = _diffs(live, desired, supported=supported)
            report.entries, report.warnings = entries, skip_warnings + warnings
            _fw_from_live(report, live, latest_fw)
            if not _needs_write(entries):
                report.status = "applied"
                return report
        report.status = "verify-failed"
        report.error = "device state still differs after apply + re-read"
        return report
    except CodecError as e:
        report.status = "config-error"
        report.error = str(e)
        return report
    except Exception as e:  # transport/BLE errors -> unreachable, never a traceback
        report.status = "unreachable"
        report.error = f"{type(e).__name__}: {e}"
        return report
    finally:
        try:
            await client.close()
        except Exception:
            pass


async def check_device(desired: DeviceDesired, make_client: Callable[[str], DeviceClient], *,
                       latest_fw: int | None = None, sensor_writes_allowed: bool = False) -> DeviceReport:
    return await _run(desired, make_client, apply=False, latest_fw=latest_fw,
                      sensor_writes_allowed=sensor_writes_allowed)


async def apply_device(desired: DeviceDesired, make_client: Callable[[str], DeviceClient], *,
                       set_time: bool = False, latest_fw: int | None = None,
                       sensor_writes_allowed: bool = False) -> DeviceReport:
    return await _run(desired, make_client, apply=True, set_time=set_time, latest_fw=latest_fw,
                      sensor_writes_allowed=sensor_writes_allowed)
