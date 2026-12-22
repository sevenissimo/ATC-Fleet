"""Structural diff between live device state and desired state.

Values under a secret path prefix are compared internally but the resulting
DiffEntry only ever carries the masked strings "matches"/"differs"/"missing",
so rendering a report can never leak a bindkey or token.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class DiffEntry:
    path: str
    current: Any
    desired: Any
    kind: str  # same | drift | secret-match | secret-differ | secret-missing


def _is_secret(path: str, prefixes: frozenset[str]) -> bool:
    return any(path == p or path.startswith(p + ".") for p in prefixes)


def deep_diff(current: dict, desired: dict, secret_paths: frozenset[str] = frozenset()) -> list[DiffEntry]:
    entries: list[DiffEntry] = []

    def walk(path: str, cur: Any, des: Any):
        if isinstance(des, dict):
            cur_d = cur if isinstance(cur, dict) else {}
            for k in sorted(des):
                walk(f"{path}.{k}" if path else k, cur_d.get(k), des[k])
            return
        if _is_secret(path, secret_paths):
            if cur is None:
                entries.append(DiffEntry(path, "missing", "missing", "secret-missing"))
            elif cur == des:
                entries.append(DiffEntry(path, "matches", "matches", "secret-match"))
            else:
                entries.append(DiffEntry(path, "differs", "differs", "secret-differ"))
            return
        if cur != des:
            entries.append(DiffEntry(path, cur, des, "drift"))

    walk("", current, desired)
    return entries


def render_diff(entries: list[DiffEntry]) -> str:
    lines = []
    for e in entries:
        if e.kind.startswith("secret"):
            lines.append(f"{e.path}: {e.kind.removeprefix('secret-')}")
        else:
            lines.append(f"{e.path}: {e.current!r} -> {e.desired!r}")
    return "\n".join(lines)
