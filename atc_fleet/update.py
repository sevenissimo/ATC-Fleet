"""Fleet firmware update orchestration over the vendored ble_ota flasher.

Scope is deliberately narrow (see the Phase D spec): the latest official
pvvx BLE firmware, selected by hardware id, flashed only to classes
atc-fleet can configure afterwards (LYWSD03_HW_IDS). Custom images,
stock activation, and ExtOTA/Zigbee stay with upstream ble_ota.py.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

from ._vendor.ble_ota import UnsupportedDeviceError, UnsupportedImageError
from .engine import LYWSD03_HW_IDS, check_device
from .inventory import MAC_RE, DeviceDesired
from .version_check import FIRMWARE_JSON_URL


class UsageError(ValueError):
    pass


@dataclass
class ReleaseInfo:
    version: int
    files: list[str]


@dataclass
class DeviceResult:
    mac: str
    name: str | None
    status: str
    detail: str = ""


def fetch_release(timeout: float = 20.0) -> ReleaseInfo:
    with urllib.request.urlopen(FIRMWARE_JSON_URL, timeout=timeout) as resp:  # noqa: S310 - fixed upstream URL
        data = json.loads(resp.read())
    version, files = data["version"], data["custom"]
    if not isinstance(version, int) or not isinstance(files, list):
        raise ValueError("malformed firmware.json")
    return ReleaseInfo(version=version, files=list(files))


def fmt_ver(v: int | None) -> str:
    return f"V{v >> 4}.{v & 15}" if v is not None else "unknown"


def resolve_targets(inventory: dict[str, DeviceDesired], macs: list[str]) -> list[str]:
    if macs:
        targets = [m.upper() for m in macs]
        unknown = [m for m in targets if m not in inventory]
        if unknown:
            raise UsageError(
                f"unknown MAC(s) not in inventory: {', '.join(unknown)} "
                "(update only flashes inventory devices; use ble_ota.py for ad-hoc targets)")
        return list(dict.fromkeys(targets))  # dedupe, order preserved
    targets = sorted(inventory)
    if not targets:
        raise UsageError("no devices selected (empty inventory)")
    return targets


async def _verify_version(mac, expected_ver, make_client, *, deadline_s, poll_pause_s,
                         clock, sleep) -> bool:
    """Poll until the device reappears (post-reboot) reporting expected_ver.

    The deadline is soft: checked between attempts, so one slow attempt
    may overshoot it — bounded enough for scripts, no plumbing changes
    in the transport for a single scan timeout.
    """
    deadline = clock() + deadline_s
    while clock() < deadline:
        client = None
        try:
            client = make_client(mac)
            if await client.open(retries=1):
                state = await client.read_state()
                if (state.get("device_config") or {}).get("_ver") == expected_ver:
                    return True
        except Exception:
            pass  # device still rebooting / not connectable yet: keep polling
        finally:
            if client is not None:
                try:
                    await client.close()
                except Exception:
                    pass
        await sleep(poll_pause_s)
    return False


async def _default_check_fn(desired, make_client, release_ver):
    return await check_device(desired, make_client, latest_fw=release_ver)


async def run_update(
    *,
    targets: list[str],
    inventory: dict[str, DeviceDesired],
    release: tuple[int, list[str]] | None,
    check: bool,
    force: bool,
    update_fn: Callable,
    make_client: Callable,
    check_fn: Callable | None = None,
    verify_deadline_s: float = 120.0,
    poll_pause_s: float = 5.0,
    clock: Callable[[], float] | None = None,
    sleep: Callable | None = None,
) -> tuple[int, list[DeviceResult]]:
    clock = clock or time.monotonic
    sleep = sleep or asyncio.sleep
    release_ver = release[0] if release else None
    if check_fn is None:
        async def check_fn(desired, mc):  # noqa: F811 - default wraps engine check
            return await _default_check_fn(desired, mc, release_ver)

    results: list[DeviceResult] = []
    for mac in targets:
        desired = inventory.get(mac)
        name = desired.name if desired else None
        print(f"{mac} {name or ''}".rstrip())
        result = DeviceResult(mac=mac, name=name, status="failed")
        attempts = 0
        outcome = None
        while attempts < 3:
            attempts += 1
            try:
                outcome = await update_fn(
                    mac, release, None, check, force and attempts == 1,
                    allowed_hw_ids=LYWSD03_HW_IDS)
                break
            except (UnsupportedDeviceError, UnsupportedImageError) as e:
                result.status = "unsupported"
                result.detail = str(e)
                break
            except (RuntimeError, ValueError) as e:
                result.detail = str(e)
                break
            except Exception as e:  # transient BLE/OS errors: retry the whole attempt
                if attempts >= 3:
                    result.detail = f"{type(e).__name__}: {e}"
                else:
                    await sleep(poll_pause_s)
        else:
            outcome = None

        if outcome is not None:
            if outcome.status == "checked":
                result.status = "checked"
                result.detail = f"hw {outcome.hw}, installed {fmt_ver(outcome.ver)}"
            elif outcome.status in ("flashed", "up-to-date"):
                needs_verify = outcome.status == "flashed" or attempts > 1
                if needs_verify and not check:
                    verified = await _verify_version(
                        mac, release_ver, make_client,
                        deadline_s=verify_deadline_s, poll_pause_s=poll_pause_s,
                        clock=clock, sleep=sleep)
                    if not verified:
                        result.status = "failed"
                        result.detail = "flash sent but verification failed — re-check manually"
                    else:
                        result.status = outcome.status
                        result.detail = f"verified {fmt_ver(release_ver)}"
                        if desired is not None:
                            await _profile_advisory(mac, desired, make_client, check_fn)
                else:
                    result.status = outcome.status
                    result.detail = f"hw {outcome.hw}, installed {fmt_ver(outcome.ver)}"
        print(f"  {result.status}" + (f": {result.detail}" if result.detail else ""))
        results.append(result)

    counts = {s: sum(1 for r in results if r.status == s)
              for s in ("checked", "flashed", "up-to-date", "failed", "unsupported")}
    print("update summary: " + " ".join(f"{s}={n}" for s, n in counts.items()))
    code = 1 if counts["failed"] or counts["unsupported"] else 0
    return code, results


async def _profile_advisory(mac, desired, make_client, check_fn) -> None:
    """Report the post-flash declarative profile; never affects the outcome."""
    try:
        report = await check_fn(desired, make_client)
    except Exception as e:
        print(f"  profile: check failed ({type(e).__name__}: {e})", file=sys.stderr)
        return
    print(f"  profile: {report.status}")
    if report.status == "drift":
        print(f"  suggest: atc-fleet apply {mac}")
