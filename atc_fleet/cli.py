"""atc-fleet CLI: discover / capture / check / apply / dump."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path
from typing import Callable

import yaml

from .client import BleakTransport, DeviceClient, MemoIncomplete, ReplyTimeout
from .codec import encode_extdata
from .config import ConfigError, FleetConfig, default_inventory_dir, load_config
from .engine import LYWSD03_HW_IDS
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


def _version_settings(args, *, tty: bool, config: FleetConfig | None = None) -> tuple[bool, bool]:
    """(enabled, force_print).

    Precedence: --no-version-check > env opt-out > --version-check
    (force print) > config file > TTY default. Fetching only happens
    when the banner could actually be shown (TTY stderr or forced):
    piped/cron runs never contact GitHub.
    """
    if getattr(args, "no_version_check", False):
        return False, False
    if os.environ.get("ATC_FLEET_NO_VERSION_CHECK") == "1":
        return False, False
    if getattr(args, "version_check", False):
        return True, True
    if config is not None and config.no_version_check:
        return False, False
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
        allow_sensor = getattr(args, "allow_sensor_writes", False)
        coro = (apply_device(inv[mac], make_client, set_time=args.set_time, latest_fw=latest_fw,
                             sensor_writes_allowed=allow_sensor) if apply
                else check_device(inv[mac], make_client, latest_fw=latest_fw,
                                  sensor_writes_allowed=allow_sensor))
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


async def _connect(make_client, mac: str):
    client = make_client(mac)
    if not await client.open():
        return None
    return client


def _run_info(args, make_client) -> int:
    from .commands import REGISTRY

    mac = args.mac.upper()

    async def _grab():
        client = await _connect(make_client, mac)
        if client is None:
            return None
        try:
            out: dict = {}
            for sec in ("devinfo", "internal_addrs", "sensor_id", "flash_id", "i2c_scan"):
                spec = REGISTRY[sec]
                try:
                    reply = await client.request(bytes([spec.cmd_id]), spec.cmd_id,
                                                 timeout=3.0, retries=1)
                    out[sec] = spec.parse(reply)
                except Exception:
                    out[sec] = None
            return out
        finally:
            await client.close()

    try:
        info = asyncio.run(_grab())
    except Exception as e:
        print(f"info: {mac} failed: {e}", file=sys.stderr)
        return 2
    if info is None:
        print(f"info: {mac} unreachable", file=sys.stderr)
        return 2
    if args.json:
        import json
        print(json.dumps(info, indent=2))
        return 0
    di = info.get("devinfo") or {}
    print(f"hw={di.get('hw_version')} sw=0x{di.get('sw_version', 0):04x} "
          f"sensors={di.get('sensor1')}/{di.get('sensor2')} services={','.join(di.get('services_named') or [])}")
    ia = info.get("internal_addrs") or {}
    def _fmt(v):
        return f"0x{v:02x}" if isinstance(v, int) else "none"
    print(f"i2c sensor={_fmt(ia.get('sensor_i2c'))} lcd={_fmt(ia.get('lcd_i2c'))} rtc={_fmt(ia.get('rtc_i2c'))}")
    print(f"sensor_id=0x{(info.get('sensor_id') or 0):08x} flash_id={info.get('flash_id')}")
    print(f"i2c_scan={[hex(a) for a in (info.get('i2c_scan') or [])]}")
    return 0


def _memo_rows(rows: list[dict]) -> list[dict]:
    import datetime
    out = []
    for r in rows:
        ts = datetime.datetime.fromtimestamp(r["timestamp"], tz=datetime.timezone.utc)
        out.append({"count": r["count"], "timestamp": ts.isoformat(),
                    "temp_c": r["temp_c"], "humidity_pct": r["humidity_pct"],
                    "battery_mv": r["battery_mv"]})
    return out


def _run_memo(args, make_client) -> int:
    import csv
    import io
    import json

    if not 1 <= args.count <= 19632:
        print(f"memo: --count {args.count} out of range 1..19632", file=sys.stderr)
        return 2
    mac = args.mac.upper()

    async def _grab():
        client = await _connect(make_client, mac)
        if client is None:
            return None
        try:
            return await client.read_memo(args.count)
        finally:
            await client.close()

    incomplete = None
    try:
        rows = asyncio.run(_grab())
    except MemoIncomplete as e:
        rows, incomplete = e.partial, e
    except Exception as e:
        print(f"memo: {mac} failed: {e}", file=sys.stderr)
        return 2
    if rows is None:
        print(f"memo: {mac} unreachable", file=sys.stderr)
        return 2
    out_rows = _memo_rows(rows)
    if args.json:
        text = json.dumps(out_rows, indent=2)
    else:
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(["count", "timestamp", "temp_c", "humidity_pct", "battery_mv"])
        for r in out_rows:
            w.writerow([r["count"], r["timestamp"], r["temp_c"], r["humidity_pct"], r["battery_mv"]])
        text = buf.getvalue()
    if args.out:
        Path(args.out).write_text(text if text.endswith("\n") else text + "\n")
    else:
        print(text, end="" if text.endswith("\n") else "\n")
    if incomplete is not None:
        print(f"warning: memo stream incomplete after {len(rows)} records "
              "(partial data preserved)", file=sys.stderr)
        return 2
    return 0


def _run_listen(args, make_client) -> int:
    import json

    mac = args.mac.upper()

    async def _grab():
        client = await _connect(make_client, mac)
        if client is None:
            return False
        try:
            def on_record(rec):
                if args.jsonl:
                    print(json.dumps(rec), flush=True)
                else:
                    print(f"t={rec['temp_c']} h={rec['humidity_pct']} "
                          f"vbat={rec['vbat_mv']} cnt={rec['count']}", flush=True)

            failures = await client.listen_measures(args.seconds, on_record)
            if failures:
                print(f"warning: {failures} unsupported measure frame(s) ignored",
                      file=sys.stderr)
            return True
        finally:
            await client.close()

    try:
        ok = asyncio.run(_grab())
    except Exception as e:
        print(f"listen: {mac} failed: {e}", file=sys.stderr)
        return 2
    if not ok:
        print(f"listen: {mac} unreachable", file=sys.stderr)
        return 2
    return 0


def _run_gated_write(args, make_client, payload: bytes, label: str, *, gate: bool = True) -> int:
    if gate and not args.yes:
        print(f"{label}: refusing without --yes (no BLE writes issued)", file=sys.stderr)
        return 2
    mac = args.mac.upper()

    async def _go():
        client = await _connect(make_client, mac)
        if client is None:
            return False
        try:
            await client.write_no_reply(payload)
            return True
        finally:
            await client.close()

    try:
        ok = asyncio.run(_go())
    except Exception as e:
        print(f"{label}: {mac} failed: {e}", file=sys.stderr)
        return 2
    if not ok:
        print(f"{label}: {mac} unreachable", file=sys.stderr)
        return 2
    return 0


def _run_ext_data(args, make_client) -> int:
    mac = args.mac.upper()

    async def _go():
        client = await _connect(make_client, mac)
        if client is None:
            return "unreachable"
        try:
            state = await client.read_state(include_bindkey=False)
            hw_id = (state.get("device_config") or {}).get("_hw_id")
            if hw_id not in LYWSD03_HW_IDS:
                return f"unsupported or unknown HW id {hw_id} for ext-data (LYWSD03 only)"
            await client.write_no_reply(
                encode_extdata(args.big, args.small, args.valid_secs, args.flags))
            return None
        finally:
            await client.close()

    try:
        err = asyncio.run(_go())
    except Exception as e:
        print(f"ext-data: {mac} failed: {e}", file=sys.stderr)
        return 2
    if err:
        print(f"ext-data: {mac} {err}", file=sys.stderr)
        return 2
    return 0


def _run_sensor_default(args, make_client) -> int:
    if not args.yes:
        print("sensor-default: refusing without --yes (no BLE writes issued)", file=sys.stderr)
        return 2
    mac = args.mac.upper()

    async def _go():
        client = await _connect(make_client, mac)
        if client is None:
            return None
        try:
            reply = await client.request(b"\x26", 0x26, timeout=3.0, retries=1)
            from .codec import parse_sensor_cfg
            return parse_sensor_cfg(reply)
        finally:
            await client.close()

    try:
        cfg = asyncio.run(_go())
    except Exception as e:
        print(f"sensor-default: {mac} failed: {e}", file=sys.stderr)
        return 2
    if cfg is None:
        print(f"sensor-default: {mac} unreachable", file=sys.stderr)
        return 2
    print(f"sensor defaults restored: temp_k={cfg['temp_k']} humi_k={cfg['humi_k']} "
          f"temp_z_c={cfg['temp_z_c']} humi_z_pct={cfg['humi_z_pct']}")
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
    c.add_argument("--inventory", default=None)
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
        s.add_argument("--inventory", default=None)
        if name == "apply":
            s.add_argument("--set-time", action="store_true")
        s.add_argument("--allow-sensor-writes", action="store_true",
                       help="allow declarative sensor coefficient writes (0x25) "
                            "after the precondition capture check")
        _add_version_flags(s)

    du = sub.add_parser("dump", help="print raw command replies (secrets masked)")
    du.add_argument("--mac", required=True)
    du.add_argument("--inventory", default=None)
    _add_version_flags(du)

    io_p = sub.add_parser("info", help="device info (devinfo/addrs/sensor/flash/i2c scan)")
    io_p.add_argument("--mac", required=True)
    io_p.add_argument("--json", action="store_true")

    mm = sub.add_parser("memo", help="download flash history records as CSV/JSON")
    mm.add_argument("--mac", required=True)
    mm.add_argument("--count", type=int, default=50)
    mm.add_argument("--out", help="write to file instead of stdout")
    mm.add_argument("--json", action="store_true")

    mc = sub.add_parser("memo-clear", help="clear flash history (--yes required)")
    mc.add_argument("--mac", required=True)
    mc.add_argument("--yes", action="store_true")

    li = sub.add_parser("listen", help="stream live measures for a bounded duration")
    li.add_argument("--mac", required=True)
    li.add_argument("--seconds", type=float, default=30.0)
    li.add_argument("--jsonl", action="store_true")

    ed = sub.add_parser("ext-data", help="set external LCD number (LYWSD03 format)")
    ed.add_argument("--mac", required=True)
    ed.add_argument("--big", type=float, required=True)
    ed.add_argument("--small", type=int, default=0)
    ed.add_argument("--valid-secs", type=int, default=60)
    ed.add_argument("--flags", type=int, default=0)

    to = sub.add_parser("trg-out", help="set TRG output pin state")
    to.add_argument("--mac", required=True)
    to.add_argument("value", type=int, choices=[0, 1])

    sd = sub.add_parser("sensor-default", help="reset TH sensor coefficients to defaults (--yes required)")
    sd.add_argument("--mac", required=True)
    sd.add_argument("--yes", action="store_true")

    args = p.parse_args(argv)
    if args.cmd == "discover":
        return _run_discover(args, discover_fn)
    if args.cmd == "info":
        return _run_info(args, make_client)
    if args.cmd == "memo":
        return _run_memo(args, make_client)
    if args.cmd == "memo-clear":
        return _run_gated_write(args, make_client, b"\x36\x12\x34", "memo-clear")
    if args.cmd == "listen":
        return _run_listen(args, make_client)
    if args.cmd == "ext-data":
        return _run_ext_data(args, make_client)
    if args.cmd == "trg-out":
        return _run_gated_write(args, make_client, bytes([0x45, args.value]), "trg-out", gate=False)
    if args.cmd == "sensor-default":
        return _run_sensor_default(args, make_client)
    try:
        fleet_config = load_config()
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    if getattr(args, "inventory", None) is None and hasattr(args, "inventory"):
        args.inventory = fleet_config.inventory or str(default_inventory_dir())
    enabled, force_banner = _version_settings(args, tty=stderr_isatty, config=fleet_config)
    checker = version_checker
    if checker is None and enabled:
        checker = _default_checker() if not fleet_config.debug else VersionChecker(
            default_cache_path(), debug=True)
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
