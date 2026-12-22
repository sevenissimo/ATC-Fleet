# Firmware Freshness Banner (Phase A) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** In interactive use, warn when a connected pvvx device runs older firmware than the latest upstream release, without ever polluting stdout/scripts or failing offline.

**Architecture:** A small injectable `VersionChecker` (fetch `firmware.json` with 24 h disk cache, stale-cache fallback, total silence on failure) feeds `latest_fw` into the existing engine, which exposes the warning as a dedicated `DeviceReport.fw_warning`; the CLI prints it to stderr only on a TTY (or forced), while `capture`/`dump` reuse the same helper directly.

**Tech Stack:** Python ≥3.11 stdlib only for the checker (`urllib`, `json`, `pathlib`); existing `bleak`/`PyYAML` stack unchanged.

**Spec:** `docs/superpowers/specs/2026-12-22-full-webapp-port-roadmap-design.md` (Phase A section)

## Global Constraints

- The checker is injectable; engine functions take `latest_fw: int | None = None`. Tests always pass explicit values; no network in tests, ever.
- Only the firmware warning is TTY-gated: carried on `DeviceReport.fw_warning`, printed to stderr only when stderr is a TTY or `--version-check` forces it. Existing warnings keep unconditional stdout behavior; stdout/`--json` are never polluted.
- Flag precedence: `--no-version-check` > `ATC_FLEET_NO_VERSION_CHECK=1` env > `--version-check` (force *printing* only, never re-enables fetching when opted out). Both flags together are a CLI error (exit 2).
- Cache: `~/.cache/atc-fleet/firmware.json`, TTL 24 h, written atomically; corrupt cache counts as missing and triggers one refetch; on fetch failure an expired-but-valid cache is used, otherwise `latest = None`.
- Compare against the upstream *release* field only (`version` in `firmware.json`); beta devices at/above it are never warned.
- Network/cache failures are silent (no warning, no error, exit codes unchanged); debug detail only behind `ATC_FLEET_DEBUG=1` on stderr.
- Secrets never printed; sensor naming by last three octets in prose; tracked files contain no real MACs/suffixes (placeholders only); repo text in English.
- Debug flash commands (`0xD1–0xDE`) and THB2/iSearching support are permanently out of scope.

## Review Focus

- No network / GitHub unreachable at runtime: `check` still completes, exit code unchanged, no banner — pinned in Task 1 (fetch raises) and Task 3 (checker returns `None`).
- Device on beta newer than the release (`_ver > latest`): no warning — pinned in Task 2 helper tests.
- Corrupt cache file: treated as missing, one refetch, no crash — pinned in Task 1 tests.
- `--json`/piped runs: banner must never reach stdout — pinned in Task 3 tests (stderr capture + non-TTY suppression).
- Opt-out precedence: env set + `--version-check` must still not fetch/print; both flags = exit 2 — pinned in Task 3 tests.

---

### Task 1: `VersionChecker` with disk cache and stale fallback

**Files:**
- Create: `atc_fleet/version_check.py`, `tests/test_version_check.py`
- Modify: `pyproject.toml` (no new deps — stdlib only; no change needed unless packaging lists modules explicitly)

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `FIRMWARE_JSON_URL = "https://raw.githubusercontent.com/pvvx/ATC_MiThermometer/master/firmware.json"`
  - `parse_latest(data: bytes) -> int | None` — `json.loads(data)["version"]` as int; any malformed/missing/wrong-type → `None`.
  - `class VersionChecker`: `__init__(self, cache_path: Path | None = None, *, fetch=None, now=None, ttl: float = 86400, timeout: float = 5.0, debug: bool = False)`. `fetch(url, timeout) -> bytes` defaults to `urllib.request.urlopen(...).read()`; `now()` defaults to `time.time`.
  - `latest(self) -> int | None`: fresh cache → cached value, no fetch. Stale/missing/corrupt cache → one fetch attempt: success → atomic cache write (tmp file + `os.replace`, format `{"version": <int>, "fetched_at": <epoch>}`) and return value; failure → stale valid cache value if present else `None`. `cache_path=None` → fetch-only, no disk.
  - `default_cache_path() -> Path` — `~/.cache/atc-fleet/firmware.json` via `Path.home()`.

- [ ] **Step 1: Write failing tests** — fake `fetch` counting calls and fake `now`: fresh cache skips fetch; stale cache refetches and rewrites; fetch raises + stale cache → stale value; fetch raises + no cache → `None`; corrupt cache file → refetch succeeds; `parse_latest` on `b'{"version": 89, "betaver": 96}'` → `89`, on garbage/`{}`/`{"version": "x"}` → `None`.
- [ ] **Step 2: Run tests, verify failure** (`.venv/bin/python -m pytest tests/test_version_check.py -q` → ImportError).
- [ ] **Step 3: Implement** `atc_fleet/version_check.py` per Interfaces; debug lines to stderr only when `debug=True`.
- [ ] **Step 4: Run tests** → PASS.
- [ ] **Step 5: Commit** `feat: firmware version checker with cache and stale fallback`.

### Task 2: Engine `fw_warning` via shared helper

**Files:**
- Create: `tests/test_engine_fw.py`
- Modify: `atc_fleet/engine.py` (`DeviceReport`, `_run`, `check_device`, `apply_device`)

**Interfaces:**
- Consumes: Task 1 concepts only (`latest_fw: int | None` values; no import of the checker needed).
- Produces:
  - `firmware_warning(ver: int | None, latest: int | None) -> str | None` in `atc_fleet/engine.py`: `None` if either is `None` or `ver >= latest`; else `f"firmware {ver>>4}.{ver&15} < latest {latest>>4}.{latest&15} — consider updating (see 'atc-fleet update', Phase D)"`.
  - `DeviceReport.fw_warning: str | None = None` (distinct from `warnings`, which is unchanged).
  - `check_device(desired, make_client, *, latest_fw=None)` and `apply_device(..., latest_fw=None)`: after a successful read, `report.fw_warning = firmware_warning(live_cfg._ver, latest_fw)`; refreshed after each apply re-read.

- [ ] **Step 1: Write failing tests** — helper: `(0x51, 0x59)` → warning text containing `5.1` and `5.9`; `(0x59, 0x59)`, `(0x60, 0x59)`, `(None, 0x59)`, `(0x51, None)` → `None`. Engine (fake transport, fixture reply mutated to ver `0x51`): `check_device(..., latest_fw=0x59)` → `report.fw_warning` set, `report.warnings` does not contain it, status still `converged`/`drift` as before; `latest_fw=None` → `fw_warning is None`.
- [ ] **Step 2: Run tests, verify failure.**
- [ ] **Step 3: Implement** per Interfaces (helper + field + threading `latest_fw` through `_run`).
- [ ] **Step 4: Run tests** (`tests/test_engine_fw.py tests/test_engine.py`) → PASS, no regressions.
- [ ] **Step 5: Commit** `feat: engine firmware-freshness warning (fw_warning)`.

### Task 3: CLI wiring — flags, precedence, TTY-gated stderr banner

**Files:**
- Modify: `atc_fleet/cli.py`, `tests/test_cli_fw.py` (new)

**Interfaces:**
- Consumes: `VersionChecker` (Task 1), `firmware_warning` (Task 2), existing `main(argv, make_client=..., discover_fn=...)`.
- Produces:
  - `main(..., version_checker=None, stderr_isatty: bool | None = None)`: `version_checker` is an object with `.latest() -> int | None` (tests inject a stub); default builds a real `VersionChecker` unless opted out. `stderr_isatty=None` → `sys.stderr.isatty()`.
  - Subparsers `check`/`apply`/`capture`/`dump` gain a mutually exclusive group: `--version-check` (force print) / `--no-version-check` (disable). Both together → argparse error exit 2 (automatic).
  - Resolution helper `_version_settings(args, env) -> tuple[bool enabled, bool force_print]`: `--no-version-check` → `(False, False)`; elif env `ATC_FLEET_NO_VERSION_CHECK=1` → `(False, False)`; elif `--version-check` → `(True, True)`; else `(True, False)`.
  - `_print_report(report, *, force_banner: bool)`: existing stdout lines unchanged; if `report.fw_warning` and (force_banner or stderr_isatty): print to stderr.
  - `check`/`apply`: fetch `latest = checker.latest() if enabled else None` once, pass to engine calls.
  - `capture`/`dump`: after `read_state()`, compute `firmware_warning(live_cfg_ver, latest)` and print to stderr under the same gating (these handlers bypass the engine).
  - `discover`: unchanged (no connection, no banner).

- [ ] **Step 1: Write failing tests** — stub checker (`latest() -> 0x59`, counts calls): (a) check on older-fw fixture with `stderr_isatty=True` → banner in stderr, not in stdout, exit code unaffected; (b) `stderr_isatty=False` → no banner anywhere; (c) `--version-check` forces banner when not a TTY; (d) `--no-version-check` → stub `latest()` never called; (e) env opt-out set + `--version-check` → no fetch (precedence); (f) both flags → `SystemExit` code 2; (g) dump on older-fw fixture with TTY → banner in stderr, raw hex still on stdout; (h) existing warnings (adv_crypto flip) still printed on stdout non-TTY (regression guard).
- [ ] **Step 2: Run tests, verify failure.**
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run full suite** → PASS.
- [ ] **Step 5: Commit** `feat: CLI firmware banner (TTY-gated stderr, opt-out flags/env)`.

### Task 4: Docs + hardware smoke

**Files:**
- Modify: `README.md` (version-check privacy/opt-out note in Security/Usage area)
- Create: append results to `docs/verification-2026-12-21.md` (Phase A smoke section, English, placeholders only)

**Interfaces:**
- Consumes: Tasks 1–3 CLI.

- [ ] **Step 1: README note** — one short paragraph: interactive runs may fetch `firmware.json` from GitHub raw (cached 24 h) to warn about outdated firmware; opt out with `--no-version-check` or `ATC_FLEET_NO_VERSION_CHECK=1`; failures are silent.
- [ ] **Step 2: Hardware smoke (read-only)** — run `atc-fleet check --version-check` on one fleet sensor whose fw is behind latest (the fw 5.1 sensor): expect the banner on stderr, exit code from convergences unchanged; then a plain piped `check` (no TTY) → no banner, same exit code. Record both runs (redacted) in the verification doc.
- [ ] **Step 3: Run full suite** → PASS.
- [ ] **Step 4: Commit** `docs: version-check note and Phase A hardware smoke results`.

## Self-review notes

- Spec coverage: checker+cache+stale fallback (Task 1); injectable `latest_fw`, shared helper, `fw_warning` distinct from `warnings`, beta/newer silent (Task 2); TTY/stderr gating, flag/env precedence, flag conflict, capture/dump via helper, discover excluded (Task 3); README privacy note + smoke (Task 4). Roadmap phases B–D are intentionally not planned here (own spec/plan cycles).
- Type consistency: `latest_fw: int | None` everywhere; `firmware_warning(ver, latest)` signature identical in Tasks 2–3; `DeviceReport.fw_warning` is the field Task 3 prints.
- Proportion: 4 tasks for one advisory banner — the size is in precedence/TTY/cache edge cases the spec pinned down, not in feature surface.
