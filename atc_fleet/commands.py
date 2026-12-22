"""Command registry over characteristic 0x1F1F.

Each later roadmap phase adds one CmdSpec here (plus its codec); transport,
diff, and engine machinery stay unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class CmdSpec:
    cmd_id: int
    name: str
    section: str
    parse: Callable[[bytes], object] | None = None
    secret: bool = False
    needs_mtu_first: bool = False


def _registry(specs: list[CmdSpec]) -> dict[str, CmdSpec]:
    return {s.section: s for s in specs}


def _build() -> dict[str, CmdSpec]:
    from .codec import (
        parse_bthome_bindkey, parse_cfg55, parse_comfort, parse_devinfo,
        parse_flash_id, parse_i2c_scan, parse_internal_addrs, parse_name,
        parse_clock_delta, parse_extdata, parse_mac_reply, parse_measure,
        parse_memo_reply, parse_sensor_cfg, parse_sensor_id, parse_trg, parse_trsc,
    )

    return _registry([
        CmdSpec(0x55, "device_config", "device_config", parse_cfg55),
        CmdSpec(0x20, "comfort", "comfort", parse_comfort),
        CmdSpec(0x01, "name", "name", parse_name),
        CmdSpec(0x18, "bthome_bindkey", "bthome_bindkey", parse_bthome_bindkey, secret=True),
        CmdSpec(0x12, "xiaomi_keys", "xiaomi", None, secret=True, needs_mtu_first=True),
        CmdSpec(0x23, "utc_time", "time", None),
        CmdSpec(0x00, "devinfo", "devinfo", parse_devinfo),
        CmdSpec(0x02, "internal_addrs", "internal_addrs", parse_internal_addrs),
        CmdSpec(0x05, "sensor_id", "sensor_id", parse_sensor_id),
        CmdSpec(0x06, "flash_id", "flash_id", parse_flash_id),
        CmdSpec(0x03, "i2c_scan", "i2c_scan", parse_i2c_scan),
        CmdSpec(0x25, "sensor_cfg", "sensor", parse_sensor_cfg),
        CmdSpec(0x26, "sensor_default", "sensor_default", None),
        CmdSpec(0x44, "trg", "trg", parse_trg),
        CmdSpec(0x45, "trg_out", "trg_out", None),
        CmdSpec(0x24, "clock_delta", "clock", parse_clock_delta),
        CmdSpec(0x21, "trsc", "trsc", parse_trsc),
        CmdSpec(0x22, "extdata", "extdata", parse_extdata),
        CmdSpec(0x33, "measures", "listen", parse_measure),
        CmdSpec(0x35, "memo", "memo", parse_memo_reply),
        CmdSpec(0x10, "mac", "mac", parse_mac_reply),
        CmdSpec(0x15, "mi_keys_all", "mi_keys", None),
        CmdSpec(0x16, "mi_restore", "mi_restore", None),
        CmdSpec(0x17, "mi_erase", "mi_erase", None),
        CmdSpec(0x56, "defaults", "defaults", None),
        CmdSpec(0x72, "reboot", "reboot", None),
        CmdSpec(0xDD, "lr_reset", "lr_reset", None),
        CmdSpec(0x70, "pin", "pin", None),
    ])


REGISTRY: dict[str, CmdSpec] = _build()
_BY_ID = {s.cmd_id: s for s in REGISTRY.values()}


def spec_for(cmd_id: int) -> CmdSpec:
    return _BY_ID[cmd_id]
