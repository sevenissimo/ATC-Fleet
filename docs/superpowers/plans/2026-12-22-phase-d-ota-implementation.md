# Phase D — OTA Update Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an inventory-driven `atc-fleet update` subcommand that flashes the latest official pvvx BLE firmware to LYWSD03MMC-class sensors by wrapping a vendored, minimally-patched snapshot of upstream `ble_ota.py`, with post-flash version verification.

**Architecture:** Vendor upstream `utils/ble_ota.py` (commit `d1ec3a1`, MIT) into `atc_fleet/_vendor/ble_ota.py` with five documented patches (structured outcome, typed errors, hw-eligibility gate at flash time, stock path removed). A new `atc_fleet/update.py` orchestrates per-device attempts/retries/verification against injected seams; `cli.py` gains only parsing, inventory loading, gating, and dispatch.

**Tech Stack:** Python ≥3.11, bleak (existing dep, imported lazily by vendored code), PyYAML, pytest + pytest-asyncio. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-12-22-phase-d-ota-design.md`

## Global Constraints

- Official scope is **pvvx BLE firmware only**: no `--file` custom images, no `--stock` activation, no ExtOTA/Zigbee (`0x73`). Those remain upstream `ble_ota.py` / web flasher territory and are named as fallback in user-facing messages.
- Flash eligibility is gated to `LYWSD03_HW_IDS` (`atc_fleet/engine.py:21`) inside the vendored `update()`, fired only at actual flash time — never in `--check` or already-up-to-date paths.
- Flashing requires `--yes`; `--check` is read-only and ungated. Exit codes: 0 ok, 1 any device failed/unsupported/unverified, 2 usage/precondition (unknown MAC aborts before any device is touched; release-info fetch failure aborts before any device is touched).
- `--force` applies to the first attempt only; retries never reflash.
- Post-flash verification is mandatory on `flashed` (and on retry-reached `up-to-date`): `_ver == release_ver` via our `DeviceClient`, soft 120 s deadline between attempts. Profile `check_device` afterwards is advisory only — it never changes outcome/exit code and never applies.
- All tracked text English; placeholder MACs only (`AA:BB:CC:DD:EE:FF`); no real MAC suffixes, no secrets in code/tests/docs. Tests never touch network or real BLE: release fetch, vendored OTA, and clients are injected fakes.
- Existing test seams style: `main(argv, *, make_client=..., version_checker=...)` — new seams follow the same pattern.

## Review Focus

- **Device reboots into new firmware after a failed attempt** (disconnect at/after end marker): retry must not reflash under `--force`, and a retry-reached `up-to-date` must still be verified. Pinned in Task 2 tests.
- **Truncated/garbled cfg reply (`hw=None`)**: classified transient-retryable, never "unsupported". Pinned in Task 1 (`parse_cfg` vectors) and Task 2 (TimeoutError-family retry).
- **Unknown MAC mixed with known MACs in a flash command**: nothing is flashed, exit 2. Pinned in Task 3 CLI tests.
- **Profile drift after a verified flash** (new firmware defaults differ): device still counts as success, exit 0, `apply` suggested. Pinned in Task 2 tests.
- **Release entry with no BLE `.bin` image or >128 KB image**: per-device `unsupported`, fleet continues, exit 1. Pinned in Task 1 (`check_image`) and Task 2 (fake raising `UnsupportedImageError`).

## File Structure

- Create: `atc_fleet/_vendor/__init__.py` — package marker + vendoring note.
- Create: `atc_fleet/_vendor/ble_ota.py` — patched upstream snapshot (OTA protocol + `UpdateOutcome` + typed errors).
- Create: `atc_fleet/_vendor/LICENSE-ble_ota.txt` — upstream MIT text.
- Create: `atc_fleet/update.py` — target resolution, release fetch, per-device orchestration/retry/verification, result accounting.
- Create: `tests/test_vendor_ble_ota.py`, `tests/test_update.py`, `tests/test_update_cli.py`.
- Modify: `atc_fleet/cli.py` — `update` parser, `_run_update` handler, two new `main()` seams.
- Modify: `atc_fleet/engine.py:40` — banner text drops ", Phase D".
- Modify: `README.md`, `docs/verification-2026-12-21.md`, roadmap spec status, Phase D spec status.

---

### Task 1: Branch, spec commit, vendored `ble_ota.py`

**Files:**
- Create: `atc_fleet/_vendor/__init__.py`
- Create: `atc_fleet/_vendor/ble_ota.py`
- Create: `atc_fleet/_vendor/LICENSE-ble_ota.txt`
- Test: `tests/test_vendor_ble_ota.py`

**Interfaces:**
- Produces: `atc_fleet._vendor.ble_ota.UpdateOutcome(status: str, ver: int | None, hw: int | None, image_path: str | None, release_ver: int | None)` (dataclass); `UnsupportedImageError(ValueError)`; `UnsupportedDeviceError(RuntimeError)`; `async update(mac, release, image, check, force, allowed_hw_ids=None) -> UpdateOutcome` where `release` is `(version: int, files: list[str]) | None`; preserved helpers `crc16_modbus`, `ota_packets`, `parse_cfg`, `check_image(fw) -> None` (raises `UnsupportedImageError`), `fetch(path)`, `selftest()`.

- [ ] **Step 1: Create branch and commit the approved spec**

```bash
git checkout -b feat/phase-d-ota
git add docs/superpowers/specs/2026-12-22-phase-d-ota-design.md
git commit -m "docs: Phase D OTA design (pvvx BLE only, vendored ble_ota wrapper)"
```

- [ ] **Step 2: Write the failing test**

```python
import pytest

from atc_fleet._vendor import ble_ota


def test_crc_and_packet_vectors():
    assert ble_ota.crc16_modbus(b"123456789") == 0x4B37
    pk = list(ble_ota.ota_packets(b"\x01" * 20))
    assert len(pk) == 3 and len(pk[0][1]) == 20
    assert pk[1][1][2:18] == b"\x01" * 4 + b"\xff" * 12
    assert pk[2][1] == bytes.fromhex("02ff0100feff")


def test_parse_cfg_vectors():
    cfg = bytes([0x55, 0x59, 0, 0, 0, 0, 10, 4, 0x8B, 0, 55, 0])
    assert ble_ota.parse_cfg(cfg) == (0x59, 0)
    assert ble_ota.parse_cfg(bytes([0x55, 0x40] + [0] * 8 + [0x83, 0x0F])) == (0x40, 19)
    assert ble_ota.parse_cfg(b"\x55\x59") == (None, None)  # short reply: hw unknown


def test_check_image_rejects_bad_and_oversize():
    with pytest.raises(ble_ota.UnsupportedImageError):
        ble_ota.check_image(b"\x00" * 20)
    big = b"\x00" * 8 + b"KNLT" + b"\x00" * ble_ota.MAX_BLE_OTA
    with pytest.raises(ble_ota.UnsupportedImageError):
        ble_ota.check_image(big)


def test_upstream_selftest_still_passes():
    ble_ota.selftest()
```

- [ ] **Step 3: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_vendor_ble_ota.py -q`
Expected: FAIL (module not found).

- [ ] **Step 4: Create the vendored module**

Copy `/tmp/opencode/ATC_MiThermometer/utils/ble_ota.py` to `atc_fleet/_vendor/ble_ota.py` and `LICENSE` to `atc_fleet/_vendor/LICENSE-ble_ota.txt`. Apply exactly these patches:

1. Prepend a provenance header comment: upstream repo + commit `d1ec3a19fa5e8cabc7576c222b7c6a92593feab6` (2026-12-19), MIT (see `LICENSE-ble_ota.txt`), the patch list below, and the sync procedure (re-copy from upstream, re-apply patches, run `tests/test_vendor_ble_ota.py`).
2. Add `from dataclasses import dataclass`, `class UnsupportedImageError(ValueError)`, `class UnsupportedDeviceError(RuntimeError)`, and the `UpdateOutcome` dataclass.
3. `check_image(fw)`: raise `UnsupportedImageError("not a Telink firmware image, or too big for BLE OTA")` instead of `sys.exit(...)`.
4. Delete the stock path: `MI_CTRL`/`MI_DATA`/`ACK_*` (keep `OTA_CHAR`/`CFG_CHAR`), `MiChannel`, `mi_activate`, `mi_frames`, and the CLI `main()` + `if __name__ == "__main__"` block. Remove now-unused imports (`argparse`, `configparser`, `hmac`, `hashlib`, `random`, `string`) if unused after deletion. Keep `selftest()` minus the `mi_frames` asserts.
5. Change signature to `async def update(mac, release, image, check, force, allowed_hw_ids=None)` (drop `stock`); delete the `if stock:` branch so the cfg-read path is the only path; remove the `if stock: pass` later.
6. After cfg read/`parse_cfg` and the RSSI/hw print: `if check: return UpdateOutcome("checked", ver, hw, None, release[0] if release else None)`.
7. In the `else` (release) selection: non-`.bin` path raises `UnsupportedImageError(f"no BLE image for hardware id {hw} in firmware.json, use the web flasher")`; already-current returns `UpdateOutcome("up-to-date", ver, hw, path, want)` after the existing print.
8. Immediately before the OTA write sequence (after `fw` is determined, covering both `image` and release paths): `if hw is None: raise TimeoutError("cfg reply without hardware id")`; `if allowed_hw_ids is not None and hw not in allowed_hw_ids: raise UnsupportedDeviceError(f"hardware id {hw} is not supported by atc-fleet update (LYWSD03MMC class only); use ble_ota.py or the web flasher")`.
9. At the end of the OTA loop (after the existing `print(f"  sent in ...")`): `return UpdateOutcome("flashed", ver, hw, image_path, release[0] if release else None)` — track `image_path` (`None` for the `image` param path).

Create `atc_fleet/_vendor/__init__.py` with a one-line docstring noting the vendored snapshot.

- [ ] **Step 5: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_vendor_ble_ota.py -q`
Expected: PASS (4 tests). Also `.venv/bin/python -c "from atc_fleet._vendor.ble_ota import selftest; selftest()"` exits 0.

- [ ] **Step 6: Commit**

```bash
git add atc_fleet/_vendor tests/test_vendor_ble_ota.py
git commit -m "feat: vendor pinned ble_ota.py snapshot (structured outcome, typed errors, hw gate)"
```

### Task 2: `atc_fleet/update.py` orchestration

**Files:**
- Create: `atc_fleet/update.py`
- Test: `tests/test_update.py`

**Interfaces:**
- Consumes: Task 1's `UpdateOutcome`, `UnsupportedDeviceError`, `UnsupportedImageError`; `engine.LYWSD03_HW_IDS`, `engine.check_device(desired, make_client, *, latest_fw=None)`; `client.DeviceClient.open(retries=...)` / `read_state()` returning `state["device_config"]["_ver"]`.
- Produces:
  - `UsageError(ValueError)`
  - `ReleaseInfo(version: int, files: list[str])` dataclass; `fetch_release(timeout: float = 20.0) -> ReleaseInfo` (HTTPS GET of upstream `firmware.json`, raises on any failure)
  - `resolve_targets(inventory: dict[str, DeviceDesired], macs: list[str]) -> list[str]` — uppercases inputs; no MACs → `sorted(inventory)`; unknown MAC → `UsageError` naming it; empty result → `UsageError`
  - `DeviceResult(mac, name, status, detail)` dataclass; status ∈ `checked | flashed | up-to-date | failed | unsupported`
  - `async run_update(*, targets, inventory, release, check, force, update_fn, make_client, check_fn=None, verify_deadline_s=120.0, poll_pause_s=5.0, clock=None, sleep=None) -> tuple[int, list[DeviceResult]]` where `release` is `(version, files) | None`, `update_fn` matches Task 1's `update` signature, `check_fn` is `async (desired, make_client) -> report` with `.status` (default wraps `check_device` with `latest_fw=release[0]`).

- [ ] **Step 1: Write the failing tests**

Use a scripted `update_fn` (list of outcomes/exceptions per call, records kwargs) and a fake `make_client` returning `DeviceClient(FakeTransport(replies))` with replies built from `tests.fixtures.atc_example` (`CFG55_REPLY` with byte 1 replaced by the desired `_ver`). Fake clock: mutable counter advanced by fake `sleep`. Cover:

```python
test_resolve_targets_all_filter_unknown_empty
test_checked_outcome_no_verify_exit0
test_flashed_verified_exit0_and_profile_printed
test_flashed_verify_mismatch_failed_exit1
test_flashed_verify_deadline_failed_exit1          # soft deadline, fake clock
test_up_to_date_first_attempt_no_verify
test_up_to_date_after_retry_still_verified
test_transient_error_retried_then_success
test_transient_error_three_attempts_failed_exit1
test_runtime_error_not_retried_and_fleet_continues # exit 1, next device processed
test_force_first_attempt_only                      # recorded force kwargs == [True, False]
test_unsupported_device_and_image_status           # both exceptions -> "unsupported", exit 1
test_profile_drift_advisory_exit0                  # check_fn -> status "drift": exit 0, "apply" in output
test_profile_check_exception_advisory              # check_fn raises: still exit 0 after verified flash
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_update.py -q`
Expected: FAIL (module not found).

- [ ] **Step 3: Implement `atc_fleet/update.py`**

Behavior, per target, sequentially:

1. Print header `f"{mac} {desired.name or ''}".rstrip()`.
2. Attempts loop (max 3): `force_eff = force and attempt == 0`; `await update_fn(mac, release, None, check, force_eff, allowed_hw_ids=LYWSD03_HW_IDS)`.
   - `UnsupportedDeviceError`/`UnsupportedImageError` → result `unsupported`, detail `str(e)`, stop attempts.
   - `RuntimeError`/`ValueError` → result `failed`, detail `str(e)`, stop attempts. (Catch the unsupported pair first: they subclass `ValueError`/`RuntimeError` respectively.)
   - Any other `Exception` → if attempts remain, `await sleep(poll_pause_s)` and retry; else `failed` with `f"{type(e).__name__}: {e}"`.
3. On outcome:
   - `checked` → result `checked`, detail includes `hw {outcome.hw}`, `installed {fmt ver}` (format `V{major}.{minor}` like upstream `fmt`, local helper).
   - `up-to-date` until this point is final **unless** attempts_made > 1 and not `check` → fall through to verification with expected `release[0]`.
   - `flashed` → verification.
4. Verification helper `_verify_version(mac, expected_ver, make_client, deadline_s, poll_pause_s, clock, sleep) -> bool`: loop while `clock() < deadline`: fresh `client = make_client(mac)`; try `await client.open(retries=1)` then `state = await client.read_state()`, return True if `(state.get("device_config") or {}).get("_ver") == expected_ver`; swallow all exceptions per attempt; `finally` close (swallow). `await sleep(poll_pause_s)` between attempts. Deadline checked only between attempts (soft). Success → result `flashed`; failure → result `failed`, detail `"flash sent but verification failed — re-check manually"`.
5. Profile advisory (only after successful verification and `desired is not None`): `report = await check_fn(desired, make_client)` inside try/except; print `  profile: {report.status}`; if status == `drift` print `  suggest: atc-fleet apply {mac}`. Exceptions print `  profile: check failed ({e})` to stderr. Never affects result/exit.
6. Print one outcome line per device: `  {status}` + (`: {detail}` if detail).
7. After all targets print summary: `update summary: checked=X flashed=Y up-to-date=Z failed=W unsupported=V` (omit zero counts except keep it simple: always print all five counts).
8. Return `(1 if any status in {"failed", "unsupported"} else 0, results)`.

`clock` defaults to `time.monotonic`, `sleep` to `asyncio.sleep`. `fetch_release` uses `urllib.request.urlopen(FIRMWARE_JSON_URL, timeout=timeout)` (import the URL constant from `version_check`), parses `version`/`custom`, raises `ValueError` on malformed payload.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_update.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add atc_fleet/update.py tests/test_update.py
git commit -m "feat: update orchestration (targets, retries, post-flash verification)"
```

### Task 3: CLI wiring + banner text

**Files:**
- Modify: `atc_fleet/cli.py` (imports; `main()` seams; `update` parser near line 878; `_run_update` handler; dispatch before the version-fallthrough block at line ~924)
- Modify: `atc_fleet/engine.py:40` (banner text)
- Test: `tests/test_update_cli.py`

**Interfaces:**
- Consumes: Task 2's `resolve_targets`, `run_update`, `fetch_release`, `ReleaseInfo`, `UsageError`; existing `_load_or_none(Path) -> dict | None`, config resolution pattern (`load_config()` → `args.inventory or fleet_config.inventory or default_inventory_dir()`).
- Produces: `main(..., ota_update_fn=None, fetch_release_fn=None)` kwargs; `_run_update(args, inventory_dir: Path, make_client, *, ota_update_fn=None, fetch_release_fn=None) -> int`; CLI `update [MAC ...] [--check] [--force] [--yes] [--inventory DIR]`.

- [ ] **Step 1: Write the failing tests**

Inventory fixture: `tmp_path` with `common.yaml` (`device_config` minimal valid, following `tests/test_inventory_phaseb.py::write_inv`) + one device file for `AA:BB:CC:DD:EE:FF`; injected `ota_update_fn` records calls and returns `UpdateOutcome("checked", 0x51, 4, None, 0x59)`; injected `fetch_release_fn` returns `ReleaseInfo(0x59, ["bin/ATC_v59.bin"])`. Cover:

```python
test_update_check_no_yes_ok_exit0
test_update_flash_without_yes_exit2_no_calls
test_update_unknown_mac_exit2_no_calls          # mixed known+unknown: also zero calls
test_update_release_fetch_failure_exit2_no_calls
test_update_flash_happy_path_exit0               # update_fn -> flashed; make_client factory returns a FRESH DeviceClient(FakeTransport({0x55:[CFG55_REPLY], 0x20:[COMFORT_REPLY], 0x01:[NAME_REPLY], 0x18:[b"\x18" + b"\x00"*16]})) per call (verify + profile each consume one); assert rc==0, "flashed" in out, "profile:" in out (advisory status itself not asserted)
test_update_inventory_missing_exit2
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_update_cli.py -q`
Expected: FAIL (`unrecognized arguments` / unknown cmd).

- [ ] **Step 3: Implement CLI wiring**

1. Parser after `pin` block: `up = sub.add_parser("update", help="flash latest pvvx BLE firmware (LYWSD03MMC class; --yes required to flash)")`; args: `mac` nargs=`*`, `--check`, `--force`, `--yes`, `--inventory` default None.
2. `main()` signature: add keyword-only `ota_update_fn=None, fetch_release_fn=None`.
3. Dispatch: insert an `if args.cmd == "update":` block **before** the fallthrough `try: fleet_config = load_config()` (i.e. alongside `pin`), following its config/inv_dir resolution pattern, returning `_run_update(args, inv_dir, make_client, ota_update_fn=ota_update_fn, fetch_release_fn=fetch_release_fn)`.
4. `_run_update`:
   - `inv = _load_or_none(Path(inventory_dir))`; return 2 if None.
   - `targets = resolve_targets(inv, args.mac)`; `UsageError` → print to stderr, return 2.
   - If not `args.check` and not `args.yes`: print `update: flashing requires --yes (or use --check for a read-only report)` to stderr, return 2.
   - If not `args.check`: `info = (fetch_release_fn or fetch_release)()`; any exception → stderr `update: cannot fetch latest firmware info: {e}`, return 2. `release = (info.version, info.files)`; print `latest pvvx release: V{info.version >> 4}.{info.version & 15}`.
   - `update_fn = ota_update_fn or _default_ota_update()` where the default lazily does `from ._vendor.ble_ota import update`.
   - `code, _ = asyncio.run(run_update(targets=targets, inventory=inv, release=release, check=args.check, force=args.force, update_fn=update_fn, make_client=make_client))`; return code.
5. Banner: `engine.py:40` text becomes `"— consider updating (see 'atc-fleet update')"`. Grep tests for `Phase D` and update any exact-string expectations.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_update_cli.py -q`
Expected: PASS. Then full suite: `.venv/bin/python -m pytest -q` — all PASS (banner change included).

- [ ] **Step 5: Commit**

```bash
git add atc_fleet/cli.py atc_fleet/engine.py tests/test_update_cli.py
git commit -m "feat: atc-fleet update subcommand (--check/--force/--yes), banner points to it"
```

### Task 4: Hardware trial on the non-updated sensor

**Files:** none (read-only commands + possible `apply` writes reconverging profile).

**Interfaces:** Consumes Tasks 1–3 via `.venv/bin/python -m atc_fleet`. Target MAC passed on the command line only — never written into any tracked file.

- [ ] **Step 1: `--check` the stale sensor**

Run: `.venv/bin/python -m atc_fleet update --check <MAC>`
Expected: rc 0; output shows hardware id in `LYWSD03_HW_IDS` and installed `V5.1`; no OTA writes occur.

- [ ] **Step 2: Flash it**

Run: `.venv/bin/python -m atc_fleet update --yes <MAC>`
Expected: rc 0; `flashing bin/ATC_v59.bin`, progress to 100%, device reboots, verification passes (`_ver` = 5.9), profile line printed. If verification fails: stop, diagnose with `info`/`check` on that MAC before any retry; record outcome for Task 5.

- [ ] **Step 3: Confirm profile convergence**

Run: `.venv/bin/python -m atc_fleet check <MAC>`
Expected: `converged`. If `drift`: `.venv/bin/python -m atc_fleet apply <MAC>` then re-run `check` → `converged`.

- [ ] **Step 4: Fleet-wide `--check`**

Run: `.venv/bin/python -m atc_fleet update --check`
Expected: rc 0; all five sensors report installed versions (the other four already on the latest release).

### Task 5: Docs and close-out

**Files:**
- Modify: `README.md` (new `update` subsection under usage)
- Modify: `docs/verification-2026-12-21.md` (Phase D section, redacted: no MAC suffixes, no secrets — "the non-updated sensor" only)
- Modify: `docs/superpowers/specs/2026-12-22-full-webapp-port-roadmap-design.md` (Phase D bullet: mark done, one line)
- Modify: `docs/superpowers/specs/2026-12-22-phase-d-ota-design.md` (Status line → implemented)

**Interfaces:** none (documentation only).

- [ ] **Step 1: README `update` section**

Document: purpose (flash latest official pvvx BLE firmware, LYWSD03MMC class only), `--check` survey, `--yes` gate, `--force` reflash, post-flash verification + advisory profile check, exit codes 0/1/2, and the explicit non-goals with fallback: custom images, Zigbee/ExtOTA, and stock activation are **not** handled by `atc-fleet` — use upstream `ble_ota.py` or the web flasher. Vendored snapshot provenance + sync pointer (commit `d1ec3a1`, see `atc_fleet/_vendor/ble_ota.py` header).

- [ ] **Step 2: Verification log + status lines**

Record Task 4 outcomes redacted (fw 5.1 → 5.9 on the designated sensor, verification/profile results, fleet `--check` result). Update the two spec status lines.

- [ ] **Step 3: Hygiene scan + full suite**

```bash
git log feat/phase-d-ota --not main -p | grep -nE "<owner-real-MAC-suffix-pattern>" ; echo SCAN-DONE
.venv/bin/python -m pytest -q
```

Expected: no matches before `SCAN-DONE`; full suite PASS.

- [ ] **Step 4: Commit**

```bash
git add README.md docs/verification-2026-12-21.md docs/superpowers/specs/2026-12-22-full-webapp-port-roadmap-design.md docs/superpowers/specs/2026-12-22-phase-d-ota-design.md
git commit -m "docs: Phase D hardware verification (redacted) and update documentation"
```

---

## Self-review notes

- Spec coverage: vendoring+patches (Task 1), orchestration/gates/retry/verify/exit codes (Tasks 2–3), banner (Task 3), hardware trial on the stale sensor + fleet check (Task 4), docs/honesty scan (Task 5). Non-goals (`--file`, `--stock`, ExtOTA) are enforced by absence + unsupported reporting, tested via `UnsupportedImageError` paths.
- Review Focus items map to tests: ambiguous-failure retry (Task 2), `hw=None` (Tasks 1–2), unknown-MAC abort (Task 3), drift-advisory (Task 2), unsupported image (Tasks 1–2).
- Type consistency: `UpdateOutcome` fields and `update()` signature defined in Task 1 are consumed verbatim in Tasks 2–3; `run_update` kwargs are fixed in Task 2 and called identically in Task 3.
