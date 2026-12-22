"""atc-fleet CLI: discover / capture / check / apply / dump."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path
from typing import Callable

import yaml

from .client import BleakTransport, DeviceClient
from .diff import render_diff
from .engine import apply_device, check_device, firmware_warning
from .version_check import VersionChecker, default_cache_path
from .inventory import (
    InventoryError, emit_common_yaml, emit_device_yaml, load_inventory,
)

EXIT_FOR_STATUS = {"converged": 0, "applied": 0, "drift": 1, "verify-failed": 1,
                   "unreachable": 2, "refused": 2, "config-error": 2}


def _default_make_client(mac: str) -> DeviceClient:
    return DeviceClient(BleakTransport(mac))


async def _discover(timeout: float) -> list[dict]:
    from bleak import BleakScanner

    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    rows = []
    for d, adv in found.values():
        name = d.name or adv.local_name or ""
        if name.startswith(("ATC_", "LYWSD03")):
            rows.append({"mac": d.address.upper(), "name": name, "rssi": adv.rssi})
    return rows


def _print_report(report, *, force_banner: bool = False, stderr_isatty: bool = False) -> None:
    print(f"{report.mac} {report.status}")
    for w in report.warnings:
        print(f"  warning: {w}")
    if report.entries:
        for line in render_diff(report.entries).splitlines():
            print(f"  {line}")
    if report.error:
        print(f"  error: {report.error}")
    _print_banner(report.fw_warning, force=force_banner, tty=stderr_isatty)


def _print_banner(text: str | None, *, force: bool, tty: bool) -> None:
    if text and (force or tty):
        print(f"  warning: {text}", file=sys.stderr)


def _version_settings(args, *, tty: bool) -> tuple[bool, bool]:
    """(enabled, force_print).

    Precedence: --no-version-check > env opt-out > --version-check.
    Fetching only happens when the banner could actually be shown
    (TTY stderr or forced): piped/cron runs never contact GitHub.
    """
    if getattr(args, "no_version_check", False):
        return False, False
    if os.environ.get("ATC_FLEET_NO_VERSION_CHECK") == "1":
        return False, False
    if getattr(args, "version_check", False):
        return True, True
    return tty, False


def _default_checker():
    try:
        return VersionChecker(default_cache_path(),
                              debug=os.environ.get("ATC_FLEET_DEBUG") == "1")
    except Exception:
        return VersionChecker(None, debug=os.environ.get("ATC_FLEET_DEBUG") == "1")


def _fetch_latest(checker, enabled: bool) -> int | None:
    if not enabled or checker is None:
        return None
    try:
        return checker.latest()
    except Exception:
        return None


def _load_or_none(directory: Path):
    try:
        return load_inventory(directory)
    except (InventoryError, OSError, ValueError, TypeError) as e:
        print(f"inventory error: {e}", file=sys.stderr)
        return None


def _run_check_apply(args, make_client, *, apply: bool, latest_fw: int | None = None,
                     force_banner: bool = False, stderr_isatty: bool = False) -> int:
    inv = _load_or_none(Path(args.inventory))
    if inv is None:
        return 2
    selected = [m.upper() for m in args.mac] or sorted(inv)
    if not selected:
        print("inventory error: no devices selected (empty inventory)", file=sys.stderr)
        return 2
    code = 0
    for mac in selected:
        if mac not in inv:
            print(f"{mac} config-error: MAC not in inventory")
            code = max(code, 2)
            continue
        coro = (apply_device(inv[mac], make_client, set_time=args.set_time, latest_fw=latest_fw) if apply
                else check_device(inv[mac], make_client, latest_fw=latest_fw))
        report = asyncio.run(coro)
        _print_report(report, force_banner=force_banner, stderr_isatty=stderr_isatty)
        code = max(code, EXIT_FOR_STATUS.get(report.status, 2))
    return code


def _run_capture(args, make_client, *, latest_fw: int | None = None,
                 force_banner: bool = False, stderr_isatty: bool = False) -> int:
    directory = Path(args.inventory)
    directory.mkdir(parents=True, exist_ok=True)
    common_path = directory / "common.yaml"
    mac = args.mac.upper()
    device_path = directory / (mac.replace(":", "") + ".yaml")
    if not args.force and (common_path.exists() or device_path.exists()):
        print("capture: refusing to overwrite existing inventory files (use --force)", file=sys.stderr)
        return 2
    client = make_client(mac)

    async def _grab():
        if not await client.open():
            return None
        try:
            return await client.read_state()
        finally:
            await client.close()

    try:
        live = asyncio.run(_grab())
    except Exception as e:  # BLE failures -> rc 2, never a traceback
        print(f"capture: {mac} failed: {e}", file=sys.stderr)
        return 2
    if live is None or "device_config" not in live:
        print(f"capture: {mac} unreachable or unreadable", file=sys.stderr)
        return 2
    _print_banner(firmware_warning((live.get("device_config") or {}).get("_ver"), latest_fw),
                  force=force_banner, tty=stderr_isatty)
    sections = {"device_config": live["device_config"]}
    if "comfort" in live:
        sections["comfort"] = live["comfort"]
    try:
        common_path.write_text(emit_common_yaml(sections))
        device_path.write_text(emit_device_yaml(mac, live.get("name") or None, live["device_config"]))
        if args.capture_secrets and not live.get("_secret_bthome_bindkey"):
            print("capture: device returned no bindkey (unset?); secrets.yaml not written for this device",
                  file=sys.stderr)
        if args.capture_secrets and live.get("_secret_bthome_bindkey") \
                and live["_secret_bthome_bindkey"] != "00" * 16:
            secrets_path = directory / "secrets.yaml"
            existing = {}
            if secrets_path.exists():
                existing = yaml.safe_load(secrets_path.read_text()) or {}
            existing.setdefault(mac, {})["bthome_bindkey"] = live["_secret_bthome_bindkey"]
            # Create mode-0600 from the start: no window where the file
            # holding bindkeys exists with the umask default (0644).
            import os
            fd = os.open(secrets_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(yaml.safe_dump(existing, sort_keys=False))
    except Exception as e:
        print(f"capture: {e}", file=sys.stderr)
        return 2
    print(f"captured {mac} -> {directory}")
    return 0


def _run_dump(args, make_client, *, latest_fw: int | None = None,
              force_banner: bool = False, stderr_isatty: bool = False) -> int:
    mac = args.mac.upper()
    client = make_client(mac)

    async def _grab():
        if not await client.open():
            return None
        try:
            return await client.read_state()
        finally:
            await client.close()

    try:
        live = asyncio.run(_grab())
    except Exception as e:  # BLE failures -> rc 2, never a traceback
        print(f"dump: {mac} failed: {e}", file=sys.stderr)
        return 2
    if live is None:
        print(f"dump: {mac} unreachable", file=sys.stderr)
        return 2
    _print_banner(firmware_warning((live.get("device_config") or {}).get("_ver"), latest_fw),
                  force=force_banner, tty=stderr_isatty)
    for cmd_id in sorted(live.get("_raw", {})):
        raw: bytes = live["_raw"][cmd_id]
        if cmd_id == 0x18:
            print(f"0x18 bindkey: <masked len={len(raw)}>")
        else:
            print(f"0x{cmd_id:02x}: {raw.hex()}")
    return 0


def _run_discover(args, discover_fn) -> int:
    rows = discover_fn(args.timeout)
    rows.sort(key=lambda r: (r.get("rssi") is None, -(r.get("rssi") or -999)))
    if args.json:
        import json
        print(json.dumps(rows, indent=2))
    else:
        for r in rows:
            print(f"{r['mac']} rssi={r.get('rssi')} name={r.get('name')}")
    return 0


def _add_version_flags(parser) -> None:
    g = parser.add_mutually_exclusive_group()
    g.add_argument("--version-check", action="store_true",
                   help="force the firmware-freshness banner on stderr")
    g.add_argument("--no-version-check", action="store_true",
                   help="never fetch firmware.json for the freshness banner")


def main(argv=None, *, make_client: Callable[[str], DeviceClient] | None = None,
         discover_fn: Callable[[float], list[dict]] | None = None,
         version_checker=None, stderr_isatty: bool | None = None) -> int:
    make_client = make_client or _default_make_client
    if discover_fn is None:
        discover_fn = lambda timeout: asyncio.run(_discover(timeout))
    if stderr_isatty is None:
        stderr_isatty = sys.stderr.isatty()

    p = argparse.ArgumentParser(prog="atc-fleet", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("discover", help="list reachable pvvx sensors")
    d.add_argument("--timeout", type=float, default=15.0)
    d.add_argument("--json", action="store_true")

    c = sub.add_parser("capture", help="read a golden device into inventory YAML")
    c.add_argument("--mac", required=True)
    c.add_argument("--inventory", default="inventory")
    c.add_argument("--force", action="store_true")
    # Rule: bindkeys are extracted from the device on first capture
    # (source of truth); cross-check against HA-side copies locally.
    c.add_argument("--capture-secrets", dest="capture_secrets", action="store_true", default=True,
                   help="extract bindkey from device into secrets.yaml (default)")
    c.add_argument("--no-capture-secrets", dest="capture_secrets", action="store_false")
    _add_version_flags(c)

    for name in ("check", "apply"):
        s = sub.add_parser(name, help=f"{name} fleet against inventory")
        s.add_argument("mac", nargs="*")
        s.add_argument("--inventory", default="inventory")
        if name == "apply":
            s.add_argument("--set-time", action="store_true")
        _add_version_flags(s)

    du = sub.add_parser("dump", help="print raw command replies (secrets masked)")
    du.add_argument("--mac", required=True)
    du.add_argument("--inventory", default="inventory")
    _add_version_flags(du)

    args = p.parse_args(argv)
    if args.cmd == "discover":
        return _run_discover(args, discover_fn)
    enabled, force_banner = _version_settings(args, tty=stderr_isatty)
    checker = version_checker
    if checker is None and enabled:
        checker = _default_checker()
    latest_fw = _fetch_latest(checker, enabled)
    if args.cmd == "capture":
        return _run_capture(args, make_client, latest_fw=latest_fw,
                            force_banner=force_banner, stderr_isatty=stderr_isatty)
    if args.cmd == "dump":
        return _run_dump(args, make_client, latest_fw=latest_fw,
                         force_banner=force_banner, stderr_isatty=stderr_isatty)
    return _run_check_apply(args, make_client, apply=(args.cmd == "apply"),
                            latest_fw=latest_fw, force_banner=force_banner,
                            stderr_isatty=stderr_isatty)
