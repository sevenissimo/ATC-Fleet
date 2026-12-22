"""Latest upstream firmware version lookup with disk cache.

Advisory only: every failure path returns None (or a stale cached value)
and never raises into command execution.
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
import urllib.request
from pathlib import Path
from typing import Callable

FIRMWARE_JSON_URL = "https://raw.githubusercontent.com/pvvx/ATC_MiThermometer/master/firmware.json"


def parse_latest(data: bytes) -> int | None:
    try:
        value = json.loads(data)["version"]
    except (ValueError, KeyError, TypeError):
        return None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def default_cache_path() -> Path:
    base = os.environ.get("XDG_CACHE_HOME")
    root = Path(base) if base else Path.home() / ".cache"
    return root / "atc-fleet" / "firmware.json"


def _default_fetch(url: str, timeout: float) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - fixed upstream URL
        return resp.read()


class VersionChecker:
    def __init__(
        self,
        cache_path: Path | None = None,
        *,
        fetch: Callable[[str, float], bytes] | None = None,
        now: Callable[[], float] | None = None,
        ttl: float = 86400.0,
        timeout: float = 5.0,
        debug: bool = False,
    ):
        self.cache_path = cache_path
        self._fetch = fetch or _default_fetch
        self._now = now or time.time
        self.ttl = ttl
        self.timeout = timeout
        self.debug = debug
        self._memory: int | None = None

    def _log(self, msg: str) -> None:
        if self.debug:
            print(f"version-check: {msg}", file=sys.stderr)

    def _read_cache(self) -> tuple[int | None, float | None]:
        """(version, fetched_at) from disk; (None, None) if absent/corrupt."""
        if self.cache_path is None or not self.cache_path.exists():
            return None, None
        try:
            data = json.loads(self.cache_path.read_text())
            version, fetched_at = data["version"], float(data["fetched_at"])
        except (ValueError, KeyError, TypeError, OSError) as e:
            self._log(f"cache unusable ({e}); treating as missing")
            return None, None
        if not isinstance(version, int) or isinstance(version, bool):
            return None, None
        return version, fetched_at

    def _write_cache(self, version: int) -> None:
        if self.cache_path is None:
            return
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"version": version, "fetched_at": self._now()}))
            os.replace(tmp, self.cache_path)
        except OSError as e:
            self._log(f"cache write failed: {e}")

    def latest(self) -> int | None:
        if self._memory is not None:
            return self._memory
        cached, fetched_at = self._read_cache()
        age = (self._now() - fetched_at) if fetched_at is not None else None
        if (cached is not None and age is not None and math.isfinite(age)
                and 0 <= age < self.ttl):
            self._memory = cached
            return cached
        try:
            data = self._fetch(FIRMWARE_JSON_URL, self.timeout)
        except Exception as e:  # advisory: any network failure is silent
            self._log(f"fetch failed ({e}); using stale cache if any")
            self._memory = cached
            return cached
        latest = parse_latest(data)
        if latest is None:
            self._log("fetch returned unparsable firmware.json; using stale cache if any")
            self._memory = cached
            return cached
        self._write_cache(latest)
        self._memory = latest
        return latest
