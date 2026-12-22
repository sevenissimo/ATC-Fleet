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
    encode_comfort, encode_name, encode_xiaomi_keys,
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


def desired_for(live: dict, desired: DeviceDesired) -> dict:
    """Live state overlaid with the declared (partial) desired sections."""
    out: dict = {}
    if "device_config" in live:
        merged = dict(live["device_config"])
        merged.update(desired.sections.get("device_config", {}))
        out["device_config"] = merged
    if "comfort" in live:
        merged = dict(live["comfort"])
        merged.update(desired.sections.get("comfort", {}))
        out["comfort"] = merged
    return out


def _diffs(live: dict, desired: DeviceDesired) -> tuple[list[DiffEntry], list[str]]:
    overlaid = desired_for(live, desired)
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
               apply: bool, set_time: bool = False, latest_fw: int | None = None) -> DeviceReport:
    report = DeviceReport(mac=desired.mac, status="unreachable")
    client = make_client(desired.mac)
    try:
        if not await client.open():
            report.error = "device not found during scan"
            return report
        try:
            live = await client.read_state()
        except (ReplyTimeout, ConnectionError, TimeoutError) as e:
            report.error = f"read failed: {e}"
            return report

        if live.get("_parse_errors"):
            secs = ", ".join(sorted(live["_parse_errors"]))
            report.status = "refused"
            report.error = f"unrecognized layout in {secs}; run dump to inspect raw replies"
            return report

        _fw_from_live(report, live, latest_fw)  # banner also on refused devices
        hw_id = (live.get("device_config") or {}).get("_hw_id")
        if hw_id not in LYWSD03_HW_IDS:
            report.status = "refused"
            report.error = f"unsupported HW id {hw_id} (V1 writes LYWSD03MMC class only)"
            return report

        entries, warnings = _diffs(live, desired)
        report.entries, report.warnings = entries, warnings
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
                live = await client.read_state()
            except Exception:
                await client.reconnect()
                live = await client.read_state()
            if live.get("_parse_errors"):
                report.status = "verify-failed"
                report.error = "unrecognized layout after write; run dump"
                return report
            entries, warnings = _diffs(live, desired)
            report.entries, report.warnings = entries, warnings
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
                       latest_fw: int | None = None) -> DeviceReport:
    return await _run(desired, make_client, apply=False, latest_fw=latest_fw)


async def apply_device(desired: DeviceDesired, make_client: Callable[[str], DeviceClient], *,
                       set_time: bool = False, latest_fw: int | None = None) -> DeviceReport:
    return await _run(desired, make_client, apply=True, set_time=set_time, latest_fw=latest_fw)
