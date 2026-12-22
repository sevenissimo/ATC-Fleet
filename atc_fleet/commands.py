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
    from .codec import parse_bthome_bindkey, parse_cfg55, parse_comfort, parse_name

    return _registry([
        CmdSpec(0x55, "device_config", "device_config", parse_cfg55),
        CmdSpec(0x20, "comfort", "comfort", parse_comfort),
        CmdSpec(0x01, "name", "name", parse_name),
        CmdSpec(0x18, "bthome_bindkey", "bthome_bindkey", parse_bthome_bindkey, secret=True),
        CmdSpec(0x12, "xiaomi_keys", "xiaomi", None, secret=True, needs_mtu_first=True),
        CmdSpec(0x23, "utc_time", "time", None),
    ])


REGISTRY: dict[str, CmdSpec] = _build()
_BY_ID = {s.cmd_id: s for s in REGISTRY.values()}


def spec_for(cmd_id: int) -> CmdSpec:
    return _BY_ID[cmd_id]
