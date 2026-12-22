# Phase B Commands (Info/Sensor/TRG/Clock/TrSc/Memo/Listen) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Port the Phase B webapp command surface — device-info reads with capability gating, sensor coefficients, TRG, clock delta, TrSc, ext-LCD data, live measures and memo download/clear — as declarative inventory sections plus CLI operations, validated read-only on the fleet before any new write path is used.

**Architecture:** New pure codecs per command in `codec.py` (set payloads never carry reply-only bytes; version-shaped encodings derive from the live reply), registry entries in `commands.py`, best-effort dev-info (`0x00`) gating with per-section skip semantics in the engine, and streaming readers in the client for memo/live operations behind new CLI subcommands.

**Tech Stack:** Python ≥3.11, `bleak`, `PyYAML`, `pytest`/`pytest-asyncio` (dev). No new runtime deps.

**Spec:** `docs/superpowers/specs/2026-12-22-phase-b-commands-design.md`

## Global Constraints

- Partial desired state overlays a fresh live read; unmodeled bytes preserved. Unsupported/unreadable declared sections are **skipped per-section with a report warning** (other sections proceed); whole-device `refused` remains only for unrecognized `0x55` layout / unknown HW class (V1 behavior).
- `trsc` is per-device only: presence in `common.yaml` is an inventory validation error.
- `0x25` precondition: capture all fleet sensors read-only first and check stored coefficients against firmware defaults (`sensors.c` tables) using the firmware formula `(reg * k) >> 16 + z` as authority over webapp display scaling. On mismatch, declarative `sensor` writes halt phase-wide (section read-only + warning); everything else proceeds.
- Destructive operations (`sensor-default` = `0x26`, memo clear `0x36`, PIN-class ops) require explicit `--yes` and are never part of declarative `apply` unless inventory explicitly declares the section (`0x36` clear is never declarative).
- Sensor YAML units are webapp display units: `temp_k`/`humi_k` = stored/100 floats, `temp_z_c`/`humi_z_pct` = stored/100; stored integers are the round-trip authority.
- `memo`: default 50 records, CSV columns `count,timestamp,temp_c,humidity_pct,battery_mv` (timestamp ISO-8601 UTC), `--json` optional; interrupted stream keeps partial rows, warns on stderr, exits 2.
- Secrets never printed/committed; sensor naming by last three octets in prose; tracked files contain no real MACs/suffixes; repo text in English.
- Debug flash commands (`0xD1–0xDE`) and THB2/iSearching are permanently out of scope.

## Review Focus

- `0x25` scaling trap (display/100 vs firmware `>>16`): wrong units would silently corrupt calibration — precondition check + Task 2 tests pin it.
- `trg` payload written with the wrong version shape corrupts thresholds/reed config — Task 3 round-trips all three shapes from live-version-driven encoding.
- `trsc` declared on the fw-5.1 sensor: must skip with warning, never refuse the whole device or write — Task 4 engine test pins it.
- Interrupted memo stream: partial CSV kept + exit 2, never silent success — Task 5 tests pin it.
- `sensor-default`/memo-clear without `--yes` must issue zero BLE writes — Task 5 CLI tests pin it.

---

### Task 1: Info codecs (`0x00/0x02/0x05/0x06/0x03`) + services bitmask

**Files:**
- Modify: `atc_fleet/codec.py`, `atc_fleet/commands.py`, `atc_fleet/client.py`
- Test: `tests/test_codec_info.py`, `tests/test_client.py` (extend)

**Interfaces:**
- Consumes: existing `CodecError`, registry, transport.
- Produces:
  - `SERVICE_BITS: dict[str,int]` from `cmd_parser.h` `dev_services_t` order (ota, ota_ext, pincode, bindkey, history, screen, long_range, ths, rds, key, out_pins, inp_pins, time_adj, hadr_clock, th_trg) and `service_names(mask: int) -> list[str]`.
  - `parse_devinfo(data: bytes) -> dict` keys: `revision`, `hw_version`, `sw_version`, `sensor1`, `sensor2`, `services` (int), `services_named` (list), `bsensors` (int | None when reply short). Raises `CodecError` on short reply (<13 bytes after cmd).
  - `parse_internal_addrs(data) -> dict` per webapp `0x02` handler (read `TelinkMiFlasher.html` ~1668 in this task; return named addresses), `parse_sensor_id(data) -> int` (`0x05`, u32 LE after cmd), `parse_flash_id(data) -> str` (`0x06`, hex of id bytes), `parse_i2c_scan(data) -> list[int]` (`0x03`, present-address list per webapp raw handling).
  - Registry specs sections `devinfo`, `internal_addrs`, `sensor_id`, `flash_id`, `i2c_scan` (all read-only; parse callables above).
  - `DeviceClient.read_devinfo(timeout=1.5) -> dict | None`: single write+wait (no request retries), `None` on timeout/parse error — best-effort gating input.

- [ ] **Step 1: Write failing tests** — construct replies byte-by-byte from `cmd_parser.c` send layouts + webapp parse offsets: devinfo fixture (hw 4, sw BCD, sensor types 1/2, services mask with `ths|history|screen` bits → named list), short devinfo raises; sensor-id/flash-id/i2c-scan fixtures from webapp handlers. Client: fake transport without `0x00` queued → `read_devinfo()` returns `None` (no raise); with queued reply → parsed dict.
- [ ] **Step 2: Run tests, verify failure.**
- [ ] **Step 3: Implement** per Interfaces (read the cited webapp/`cmd_parser.c` sections first; do not guess offsets).
- [ ] **Step 4: Run tests** (`test_codec_info.py`, `test_client.py`) → PASS.
- [ ] **Step 5: Commit** `feat: device-info codecs (0x00/0x02/0x03/0x05/0x06) and services gating data`.

### Task 2: Sensor coefficients (`0x25`/`0x26`) codec + precondition helper

**Files:**
- Modify: `atc_fleet/codec.py`, `atc_fleet/commands.py`
- Test: `tests/test_codec_sensor.py`

**Interfaces:**
- Consumes: Task 1 registry patterns.
- Produces:
  - `parse_sensor_cfg(data: bytes) -> dict`: stored ints `temp_k_stored u32@1, humi_k_stored u32@5, temp_z_stored i16@9, humi_z_stored i16@11`, display floats `temp_k`, `humi_k` (=stored/100), `temp_z_c`, `humi_z_pct` (=stored/100), context `_id u32@13`, `_i2c_addr u8@17`, `_sentype u8@18 | None` (only when reply long enough, per webapp ≥4.9 layout). `CodecError` if len < 14.
  - `encode_sensor_cfg(current: dict, overlay: dict) -> bytes`: set payload `[0x25]` + 12 bytes (temp_k u32, humi_k u32, temp_z i16, humi_z i16) from merged display floats (`round(v*100)`), preserving stored values for undeclared fields. No id/addr bytes ever written.
  - `sensor_defaults_match(captured_stored: dict, expected_stored: dict) -> bool`: compares the four stored ints; used by the precondition check (Task 6 hardware step supplies `expected_stored` from `sensors.c` ptabinit defaults for the detected sensor type).
  - Registry: section `sensor` (0x25, parse above); `0x26` registered as operation spec `sensor_default` (no parse beyond reply passthrough).

- [ ] **Step 1: Write failing tests** — fixture reply built from webapp offsets with stored k=65536/65536, z=0/0: parse yields display `655.36/655.36/0.0/0.0`; encode with `{}` overlay returns the exact 13-byte set payload `25 + struct(temp_k,humi_k,temp_z,humi_z)`; overlay `temp_z_c=-0.4` changes only z bytes to `-40`; short reply raises; `sensor_defaults_match` true/false cases.
- [ ] **Step 2: Run tests, verify failure.**
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run tests** → PASS.
- [ ] **Step 5: Commit** `feat: TH sensor coefficient codec (0x25) with defaults precondition helper`.

### Task 3: TRG (`0x44/0x45`), clock delta (`0x24`), TrSc (`0x21`), ext-data (`0x22`) codecs

**Files:**
- Modify: `atc_fleet/codec.py`, `atc_fleet/commands.py`
- Test: `tests/test_codec_trg_clock.py`, `tests/test_codec_ext_trsc.py`

**Interfaces:**
- Consumes: Task 2 patterns.
- Produces:
  - `parse_trg(data, ver) -> dict` / `encode_trg(current, overlay, ver) -> bytes`: shapes by fw — `<0x26`: `[44][thr_t i16][thr_h u16][hst_t i8 =val*10][hst_h i8]`; `0x26..0x36`: hysteresis ×100 i16; `>=0x37`: + `rds_rpint u16` + `rds_type u8` (bits: mode lo2, mode2 next2, invert 0x10/0x20 per webapp `sendTrg`/`UpdTrg`). YAML keys: `temp_threshold_c`, `humidity_threshold_pct`, `temp_hysteresis_c`, `humidity_hysteresis_pct`, `reed_mode` (none|switch|counter), `reed_invert`, `reed_report_s`. Encode uses the *live* version from `current["_ver"]` (passed in current dict by engine, mirroring `encode_cfg55`).
  - `parse_clock_delta(data) -> int` / `encode_clock_delta(delta: int) -> bytes`: reply `[0x24][step u32]` per webapp handler (~1585: derive delta from step vs `CLOCK_16M_SYS_TIMER_CLK_1S` constant as firmware `cmd_parser.c` TADJUST does); set payload `[0x24][delta i16]`. (Implementer reads both sources in this task and pins the conversion in tests.)
  - `parse_trsc(data) -> dict` (`interval_s u32@1`, `mac` reversed bytes@5..11 → colon MAC) / `encode_trsc(interval_s, mac) -> bytes`.
  - `parse_extdata(data, hw_id) -> dict` / `encode_extdata(big: float, small: int, valid_s: int, flags: int = 0) -> bytes`: LYWSD03 format only (big i16 ×0.1 `@1`, small i16 `@3`, vtime u16 `@5`, flg u8 `@7`); other HW classes → `CodecError` in parse-driver use (engine refuses by gating).
  - Registry sections: `trg` (0x44), `clock` (0x24), `trsc` (0x21); operations `trg_out` (0x45), `extdata` (0x22).

- [ ] **Step 1: Write failing tests** — trg fixtures for all three version shapes (round-trip encode==webapp set bytes for the same values); clock delta fixture from webapp handler semantics; trsc round-trip (mac byte order reversed); extdata LYWSD03 fixture + range validation (big out of i16×0.1 range raises).
- [ ] **Step 2: Run tests, verify failure.**
- [ ] **Step 3: Implement** per Interfaces (read the cited webapp sections first).
- [ ] **Step 4: Run tests** → PASS.
- [ ] **Step 5: Commit** `feat: TRG/clock-delta/TrSc/ext-data codecs with version-shaped payloads`.

### Task 4: Inventory sections + engine per-section skip/gating

**Files:**
- Modify: `atc_fleet/inventory.py`, `atc_fleet/engine.py`, `atc_fleet/client.py` (`read_state` gains declared-section reads)
- Test: `tests/test_inventory_phaseb.py`, `tests/test_engine_phaseb.py`

**Interfaces:**
- Consumes: Tasks 1–3 codecs/registry.
- Produces:
  - Inventory allowlists: `sensor {temp_k,humi_k,temp_z_c,humi_z_pct}`, `trg {...keys from Task 3}`, `clock {delta}`, `trsc {interval_s,mac}` with range validation; `trsc` present in the common base → `InventoryError` (per-device only, owner decision).
  - `read_state(include_bindkey=True, sections=(...))`: always reads device_config/comfort/name (+bindkey per flag), devinfo best-effort, plus each declared section present in inventory; missing/failed declared-section reads land in `_parse_errors[section]` (existing mechanism).
  - Engine gating map: `sensor→ths`, `trg→th_trg`, `clock→time_adj`, `trsc→(fw>=0x53 and hw in LYWSD03 set)`; when devinfo is available its bitmask decides, else HW/fw heuristic. Unsupported declared section → warning `section '<name>' unsupported on this device (skipped)`, no diff entries for it, other sections proceed. `sensor` writes additionally require the precondition flag (see Task 6): engine takes `sensor_writes_allowed: bool = False`; when False and `sensor` declared → skip + warning `sensor coefficients not verified (precondition) — skipped`.
  - Write order in `_build_payloads`: bindkey, device_config, comfort, sensor, trg, clock, trsc, name, xiaomi, time. All pre-encoded; `CodecError` → `config-error` with zero writes (existing behavior).

- [ ] **Step 1: Write failing tests** — inventory: `trsc` in common rejected; bad ranges rejected (temp_k <=0, hysteresis beyond i16×0.01, clock delta out of i16). Engine with fake transport: (a) trsc declared, fw 5.1 fixture → section skipped with warning, status from other sections, zero `0x21` writes; (b) sensor declared + `sensor_writes_allowed=False` → skipped with precondition warning, zero `0x25` writes; (c) sensor declared + allowed + drift → exactly one `0x25` set payload written, re-read converged; (d) bitmask without `ths` + sensor declared → skipped.
- [ ] **Step 2: Run tests, verify failure.**
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run tests** + full suite → PASS.
- [ ] **Step 5: Commit** `feat: Phase B inventory sections with per-section skip/gating in engine`.

### Task 5: Operations CLI — `info`, `memo`, `listen`, `ext-data`, `trg-out`, `sensor-default`

**Files:**
- Modify: `atc_fleet/client.py` (streaming readers), `atc_fleet/cli.py`
- Test: `tests/test_ops_cli.py`

**Interfaces:**
- Consumes: Tasks 1–4.
- Produces:
  - Client: `async def read_memo(client, count: int, start: int = 0)` async-generator of record dicts ending on the end-marker reply; raises `MemoIncomplete(partial: list[dict])` on timeout/disconnect. `async def listen_measures(client, duration_s: float, on_record)` writes the start payload (per webapp `0x33` sender) and invokes `on_record(parsed)` per notification until duration elapses, then writes stop.
  - `parse_measure(data: bytes) -> dict` (in codec, standard frame: vbat_mv, temp_c, humi_pct, count, flags) used by `listen`; unsupported variants → `CodecError` surfaced as a warning line, not a crash.
  - CLI subcommands: `info --mac [--json]` (devinfo+internal addrs+sensor id+flash id+i2c scan, human table default); `memo --mac [--count N=50] [--out FILE] [--json]` (CSV default, ISO-8601 UTC timestamps); `memo-clear --mac --yes`; `listen --mac [--seconds N] [--jsonl]`; `ext-data --mac --big X [--small N] [--valid-secs N] [--flags N]`; `trg-out --mac 0|1`; `sensor-default --mac --yes`. All connect via the existing open/retry path; banner wiring (Phase A) applies to the connecting commands as before.
  - Exit codes: memo complete → 0; interrupted stream → partial output kept + stderr warning + exit 2; gated ops without `--yes` → exit 2 with usage error and **zero BLE writes** (asserted in tests).

- [ ] **Step 1: Write failing tests** — fake transport memo stream (2 records + end marker) → CSV rows exact (ISO timestamps, mV raw); interrupted stream (reply queue empties) → partial rows + `MemoIncomplete` → CLI exit 2; `memo-clear`/`sensor-default` without `--yes` → exit 2 and zero set-writes recorded; `listen` with scripted measure notifications → parsed lines, stop payload written; `info` fixture → human/JSON shape.
- [ ] **Step 2: Run tests, verify failure.**
- [ ] **Step 3: Implement** per Interfaces (read webapp `0x33` sender + memo handler in this task for exact start/stop bytes).
- [ ] **Step 4: Run tests + full suite** → PASS.
- [ ] **Step 5: Commit** `feat: info/memo/listen/ext-data/trg-out/sensor-default operations`.

### Task 6: Hardware verification (read-only pass, then one-device write trials)

**Files:**
- Modify: `docs/verification-2026-12-21.md` (append Phase B section, redacted)
- No code expected unless a hardware-only defect appears (fix via Tasks 1–5 tests first)

**Interfaces:**
- Consumes: Tasks 1–5 CLI on the owner's five LYWSD03MMC sensors.

- [ ] **Step 1:** `info` + sensor-coefficient capture on all five (read-only): record stored coefficients per sensor type; compare with `sensors.c` defaults via `sensor_defaults_match`. If mismatch: halt declarative `sensor` writes phase-wide (per spec), keep the rest of Phase B.
- [ ] **Step 2:** Read-only pass: TRG/clock/TrSc reads (where gated in), short `listen` (30 s), short `memo` (50 records) — compare values with webapp semantics.
- [ ] **Step 3:** One-device reversible write trials, in order: small sensor zero-offset (`temp_z_c` ±0.1) → re-read → restore; clock delta set → readback; TRG threshold change → readback → restore. Each trial only on one sensor, restored immediately.
- [ ] **Step 4:** If Step 1 passed, declare the precondition in the verification log (`sensor_writes_allowed` basis: captured values + defaults source) so fleet `apply` may include the `sensor` section; otherwise leave it read-only.
- [ ] **Step 5:** Append redacted results to the verification doc; full suite green.
- [ ] **Step 6: Commit** `docs: Phase B hardware verification (sensor precondition + write trials)`.

## Self-review notes

- Spec coverage: info+gating (T1/T4), sensor coef + precondition (T2/T4/T6), trg/clock/trsc/ext-data (T3/T5), memo/listen (T5), per-section skip (T4), gated destructive ops (T5), verification incl. hardware trials (T6). Phase C/D items remain out of this plan by design.
- Type consistency: section names `sensor/trg/clock/trsc`; codec names `parse_sensor_cfg/encode_sensor_cfg`, `parse_trg/encode_trg`, `parse_clock_delta/encode_clock_delta`, `parse_trsc/encode_trsc`, `parse_extdata/encode_extdata`, `parse_measure`, `parse_devinfo` used identically across tasks.
- Proportion: 6 tasks for ~10 commands — the weight is in version-shaped payloads, gating semantics, and streaming readers, each directly from the spec.
