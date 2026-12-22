"""Persistent user configuration ($XDG_CONFIG_HOME/atc-fleet/config.toml).

Precedence (highest first): CLI flag > environment variable > this file
> built-in defaults. Missing file = defaults; malformed file = ConfigError.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

_ALLOWED_KEYS = {"inventory", "no_version_check", "debug"}


class ConfigError(ValueError):
    pass


@dataclass
class FleetConfig:
    inventory: str | None = None
    no_version_check: bool = False
    debug: bool = False


def default_config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    return root / "atc-fleet" / "config.toml"


def default_inventory_dir() -> Path:
    """Default fleet inventory location: $XDG_CONFIG_HOME/atc-fleet/inventory/."""
    return default_config_path().parent / "inventory"


def load_config(path: Path | None = None) -> FleetConfig:
    path = path or default_config_path()
    if not path.exists():
        return FleetConfig()
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"{path}: invalid TOML: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a table")
    unknown = set(data) - _ALLOWED_KEYS
    if unknown:
        raise ConfigError(f"{path}: unknown keys: {sorted(unknown)}")
    inventory = data.get("inventory")
    if inventory is not None and not isinstance(inventory, str):
        raise ConfigError(f"{path}: inventory must be a string path")
    for key in ("no_version_check", "debug"):
        if key in data and not isinstance(data[key], bool):
            raise ConfigError(f"{path}: {key} must be a boolean")
    return FleetConfig(
        inventory=inventory,
        no_version_check=bool(data.get("no_version_check", False)),
        debug=bool(data.get("debug", False)),
    )
