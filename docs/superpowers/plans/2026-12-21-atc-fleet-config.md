# ATC Fleet Configuration Tool (V1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Python CLI (`atc-fleet`) that declaratively configures the five pvvx-firmware BLE sensors from YAML inventory — `discover`, `capture`, `check` (read-only diff, exit code), `apply` (write only drift, re-read, verify), `dump` — with the fleet target of BTHome encrypted beacons.

**Architecture:** Pure offline codec/inventory layers (dicts in YAML human units ↔ wire bytes, per firmware layout), a small command registry over characteristic `0x1F1F`, and a fake-transport-testable BLE client that overlays desired state onto a fresh live read, writes only differing commands sequentially, and re-reads to verify (reconnecting if a radio-parameter write dropped the session).

**Tech Stack:** Python ≥3.11, `bleak`, `PyYAML`, `pytest` (dev). No other runtime dependencies.

**Spec:** `docs/superpowers/specs/2026-12-21-atc-fleet-config-design.md`

## Global Constraints

- Runtime deps are exactly `bleak` + `PyYAML`; Python ≥3.11.
- Partial desired state overlays the live device read; never default-fill undeclared fields. Unmodeled/reserved bytes (unknown `flg` bits, trailing reply bytes, `_raw` escape hatches) are preserved byte-for-byte from the live reply.
- Write format is derived from the device's own reported firmware version/HW id. Unsupported version or non-LYWSD03MMC HW class: read/dump allowed, writes refused.
- Fleet target: `advertising_type: bthome`, `adv_crypto: true`, per-device EEP bindkey (cmd `0x18`) from `secrets.yaml`. Xiaomi keys (cmd `0x12`, token 12 B + bindkey 16 B, preceded by MTU exchange `0x71 0x20`) are touched only when a device file sets `xiaomi.enabled: true`.
- Secrets (bindkeys/tokens) are never printed or logged; diffs show only `matches`/`differs`/`missing`/`set`. `secrets.yaml` is gitignored; loader warns if group/world-readable.
- Sequential device handling (one BLE adapter). Exit codes: 0 converged, 1 drift/verify-failed, 2 configuration/operational error; precedence 2 > 1 > 0. A CLI MAC absent from inventory is exit 2, not an ad-hoc target.
- RF TX power: exact lookup in the webapp code table (VANT codes 130–191, VBAT codes 23–63); a dBm value not in the table is an error, never rounded. VBAT > +3.23 dBm warns (stronger supply caveat).
- Radio-parameter writes may drop the session: after writing, re-read in-session; if gone, reconnect and re-read. Overlay-on-fresh-read makes every step idempotent.

## Review Focus

- Unknown/short `0x55` reply (fw layout not recognized): user expects a clear refusal/dump, not a crash or a guessed write — pinned in Task 1 tests.
- Enabling `adv_crypto` or changing `advertising_type` silently breaks HA decoding: `check`/`apply` must warn explicitly — pinned in Task 5 tests.
- Malformed secret (wrong hex length in `secrets.yaml`): must fail validation *before* any device is contacted — pinned in Task 3 tests.
- Session drops right after a `0x55` write: apply must reconnect, re-read, and still verify instead of reporting failure — pinned in Task 4/5 fake-transport tests.
- Typo'd YAML key (e.g. `advertising_intervall_ms`): must be rejected as unknown, never silently ignored — pinned in Task 3 tests.

---

### Task 1: Project skeleton, fixtures, and `0x55` device-config codec

**Files:**
- Create: `pyproject.toml`, `atc_fleet/__init__.py`, `atc_fleet/codec.py`
- Create: `tests/fixtures/atc_example.py` (captured reply vectors), `tests/test_codec_cfg55.py`
- Modify: `.gitignore` (create: `secrets.yaml`, `inventory/secrets.yaml`, `__pycache__/`, `.venv/`)

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `RF_TABLE: list[tuple[int, str, float]]` — (code, supply, dBm) transcribed from the TelinkMiFlasher select options (VANT 130–191, VBAT 23–63).
  - `rf_code(supply: str, dbm: float) -> int` (raises `ValueError` on no exact float match after `round(dbm, 2)`), `rf_label(code: int) -> tuple[str, float]`.
  - `decode_hw_id(ver: int, b10: int | None, b11: int | None) -> int | None` — port of `ble_ota.parse_cfg` logic (direct id ≥0x48; `b11 & 0x87` <0x36; low nibble, extended `16 + (b10 & 0x7F)` when nibble is 0x0F).
  - `parse_cfg55(data: bytes) -> dict` — requires `data[0] == 0x55`; returns YAML-shaped `device_config` fields (below) plus private keys `_ver`, `_hw_id`, `_flg`, `_flg2`, `_b4`, `_b5`, `_b10`, `_b11` (raw reply bytes 10/11, absent on short layouts), `_trailing` (bytes after the last modeled field), `_reply_len`. Raises `CodecError` on short/unknown layouts (fw <0x20 layouts parse with absent `hw_ver`/`memo_averaging` keys instead of guessing).
  - `encode_cfg55(current: dict, overlay: dict) -> bytes` — full `0x55` set-payload: starts from `current`, applies overlay keys, rebuilds `flg`/`flg2` from named booleans preserving unmodeled bits from `_flg`/`_flg2`, echoes the raw `_b10`/`_b11` bytes and `_trailing`, emits the length/fw-form of `current` (pre-0x20 short form, ≥0x20 with `hw_ver`, ≥0x47 byte semantics). Validates ranges (advertising_multiple of 62.5 ms in 62.5..10000 → code 1..160; `connect_latency_ms` = 20·(n+1), cap 49 for fw >0x40 else 200; `lcd_min_step_s` 0.5..12.75 step 0.05).
  - Named fields (LYWSD03MMC class): `advertising_type` (0 atc1441, 1 custom, 2 mijia, 3 bthome + keep `_adv_type_code`), `comfort_smiley`, `show_clock`, `temp_unit_fahrenheit`, `show_battery`, `tx_measures`, `lp_measures`, `smiley`, `adv_crypto`, `adv_flags`, `bt5phy`, `longrange`, `screen_off` (modeled only if `_ver >= 0x43`; below that the bit is preserved from `_flg2` and an overlay setting `screen_off` raises `CodecError`), offsets for `_ver < 0x47` (`temp_offset_c`, `humi_offset_c`, ×0.1, −12.7..12.7), `adv_interval_delay`/`event_adv_cnt` for `_ver >= 0x47` (flg3 low nibble; event count ≥5, values <6 clamp to 5 exactly as webapp), `advertising_interval_ms`, `measure_interval`, `rf_tx_power_dbm`, `rf_tx_supply`, `connect_latency_ms`, `lcd_min_step_s`, `memo_averaging` (≥0x20).
  - `class CodecError(ValueError)`.

- [ ] **Step 1: Write failing tests** — vectors from the design-session probe of `AA:BB:CC:DD:EE:FF`: `0x55` reply `555987100a062804a9313104b400` (fw 5.9: adv 2500 ms, measure ×4, rf code 169 → vant/0.04, latency 1000 ms, hw_id 4, adv_type bthome), plus synthetic pre-0x47 and pre-0x20 replies built byte-by-byte from `cfg_t`. Tests: parse fixture to exact dict subset; `encode_cfg55(parsed, {}) == original bytes` (round-trip incl. trailing byte); overlay `{rf_tx_power_dbm: -5.03, rf_tx_supply: vant}` changes only byte 8 to 150; overlay `{temp_offset_c: -0.4}` on the 5.9 fixture raises `CodecError` (field not applicable ≥0x47); unknown dBm raises `ValueError`; truncated reply raises `CodecError`.
- [ ] **Step 2: Run tests, verify failure** (`pytest tests/test_codec_cfg55.py -v` → ImportError).
- [ ] **Step 3: Implement** `codec.py` per Interfaces; transcribe `RF_TABLE` from the webapp select (values in spec Constraints). If no git repo exists, `git init` and commit the spec/plan first.
- [ ] **Step 4: Run tests** → PASS.
- [ ] **Step 5: Commit** `feat: 0x55 device-config codec with firmware-version layouts`.

### Task 2: Remaining V1 codecs (comfort, name, bindkeys) + generic diff

**Files:**
- Create: `atc_fleet/diff.py`, `tests/test_codec_misc.py`, `tests/test_diff.py`
- Modify: `atc_fleet/codec.py`

**Interfaces:**
- Produces: `parse_comfort(data)->dict` / `encode_comfort(current, overlay)->bytes` (cmd `0x20`, four int16 LE ×0.01: `temp_lo_c`, `temp_hi_c`, `humi_lo_pct`, `humi_hi_pct`); `parse_name(data)->str` (cmd `0x01`, reply is `b"\x01"+utf8`, empty suffix = default name), `encode_name(name)->bytes`, `validate_name(name, ver)->None` (1..18 chars; empty string means "reset to default" and is only encoded via explicit `name: ""`); `encode_bthome_bindkey(hexstr)->bytes` (`0x18` + 16 B, requires exactly 32 hex chars), `parse_bthome_bindkey(data)->str` (lowercase hex); `encode_xiaomi_keys(token_hex, bind_hex)->bytes` (`0x12` + token 12 B + bindkey 16 B = 29 B payload, webapp layout), `MTU_EXCHANGE = b"\x71\x20"`; `deep_diff(current: dict, desired: dict) -> list[DiffEntry]` in `diff.py` with `DiffEntry(path: str, current, desired, kind)` where kind ∈ {`same`, `drift`, `secret-match`, `secret-differ`, `secret-missing`}; `render_diff(entries)->str` never rendering values whose path is under a `secret` marker — callers pass secret sections pre-masked as the literal strings `"matches"` etc.

- [ ] **Step 1: Write failing tests** — comfort fixture `203408280ab80b7017` → 21.0/26.0/30.0/60.0 and round-trip; name fixture `014154435f444445454646` → `ATC_DDEEFF`; bindkey hex length errors; xiaomi block length 29 and byte order (token first); diff on nested dicts reports only changed leaves, secret paths render without values.
- [ ] **Step 2: Run, verify failure.**
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run tests** → PASS.
- [ ] **Step 5: Commit** `feat: comfort/name/bindkey codecs and masked diff`.

### Task 3: YAML inventory loader (`common.yaml` + device files + `secrets.yaml`)

**Files:**
- Create: `atc_fleet/inventory.py`, `tests/test_inventory.py`
- Create: `inventory/common.yaml`, `inventory/secrets.example.yaml` (placeholders, no real keys), `.gitignore` entry for `inventory/secrets.yaml`

**Interfaces:**
- Produces:
  - `@dataclass DeviceDesired`: `mac: str` (normalized uppercase colon form), `name: str | None`, `sections: dict[str, dict]` (merged `device_config`/`comfort`), `secrets: dict` (keys `bthome_bindkey`, `xiaomi_token`, `xiaomi_bindkey`), `xiaomi_enabled: bool`, `source: str` (device filename).
  - `load_inventory(dir: Path) -> dict[str, DeviceDesired]` keyed by MAC; raises `InventoryError` (message names file+key) on: unreadable/missing `common.yaml`, bad MAC, filename≠`mac` field, unknown top-level or section keys (allowlist per spec schema), bad ranges (reuse codec validators), secret hex-length violations, `advertising_type` in {bthome with adv_crypto, mijia} but required secret absent, duplicate MAC across files.
  - `deep_merge(base, overlay)`: mappings merge recursively, scalars/lists replace, explicit `None` deletes the key.
  - Device file schema: `extends: common.yaml` (optional; default when absent is `common.yaml` if present), `device: {mac, name?}`, `xiaomi: {enabled: bool}`, `secrets_ref:` must equal `secrets.yaml` if present (only supported value in V1).
  - `warn_if_secrets_permissive(path) -> str | None` (mode & 0o077 check).
  - `emit_common_yaml(live: dict) -> str`, `emit_device_yaml(mac, live) -> str` — used by `capture` (Task 6); deterministic key order matching spec example; secrets never emitted here.

- [ ] **Step 1: Write failing tests** with `tmp_path` inventories: merge override + `null`-delete; device without `extends`; unknown key rejected; bad bindkey length rejected *before* any device access (assert loader raises); missing credential for `adv_crypto: true` rejected; MAC/filename mismatch rejected; permissive-mode warning returned for 0o644 secrets (skip on non-POSIX).
- [ ] **Step 2: Run, verify failure.**
- [ ] **Step 3: Implement** per Interfaces; ship `inventory/common.yaml` set to the fleet target (bthome + adv_crypto true + golden-probe values for the rest) and `secrets.example.yaml` with `<32 hex chars>` placeholders.
- [ ] **Step 4: Run tests** → PASS.
- [ ] **Step 5: Commit** `feat: declarative YAML inventory with secrets handling`.

### Task 4: Command registry + BLE transport/client with fake-transport tests

**Files:**
- Create: `atc_fleet/commands.py`, `atc_fleet/client.py`, `tests/test_client.py`

**Interfaces:**
- Consumes: Task 1–2 codec functions.
- Produces:
  - `@dataclass CmdSpec`: `cmd_id: int`, `name: str`, `section: str | None` (`device_config`→0x55, `comfort`→0x20, `name`→0x01, `bthome_bindkey`→0x18, `xiaomi`→0x12), `parse: Callable[[bytes], Any]`, `encode: Callable[..., bytes]`, `secret: bool = False`, `needs_mtu_first: bool = False` (only 0x12). `REGISTRY: dict[str, CmdSpec]`, `spec_for(cmd_id)`.
  - `Transport` protocol: `async find(timeout)->bool`, `async connect()`, `async write(data: bytes, with_response: bool)`, `async read_reply(cmd_id: int, timeout: float) -> bytes`, `async close()`, `is_connected: bool`.
  - `BleakTransport(mac: str, scan_timeout=60)`: scan via `BleakScanner.find_device_by_filter` (address match, collect RSSI), connect with `BleakClient(timeout=30)`, subscribe notify on `0x1F1F` routed by `data[0]`, write-response iff characteristic allows `write` (pattern from `ble_ota.write`), 1 s settle + up to 3 retries on first write after connect.
  - `DeviceClient(transport)`: `async read_state() -> dict` returning `{section: parsed, "_raw": {cmd_id: bytes}}` for sections device_config/comfort/name/bthome_bindkey (bindkey value kept internal-only under key `_secret_bthome_bindkey`); `async write_command(section, payload)` handling `needs_mtu_first`; `async reconnect()` delegating to transport.
  - `DeviceUnreachable(Exception)`, `ReplyTimeout(Exception)`.

- [ ] **Step 1: Write failing tests** with a `FakeTransport` scripted queue: notify routing ignores replies for other cmd ids; `read_state` parses fixture replies into sections; first-write retry (fake drops first reply, second succeeds); timeout raises `ReplyTimeout`; `write_command("xiaomi", …)` emits MTU exchange bytes before the 29-byte block.
- [ ] **Step 2: Run, verify failure.**
- [ ] **Step 3: Implement** per Interfaces (adapt scan/write patterns from upstream `utils/ble_ota.py`; do not vendor the file).
- [ ] **Step 4: Run tests** → PASS.
- [ ] **Step 5: Commit** `feat: command registry and BLE client transport`.

### Task 5: Check/apply engine (overlay, write-only-drift, verify, reconnect)

**Files:**
- Create: `atc_fleet/engine.py`, `tests/test_engine.py`

**Interfaces:**
- Consumes: `DeviceDesired` (Task 3), `DeviceClient` (Task 4), codecs/diff (Tasks 1–2).
- Produces:
  - `@dataclass DeviceReport`: `mac`, `status` ∈ {`converged`, `drift`, `applied`, `verify-failed`, `unreachable`, `config-error`, `refused`}, `entries: list[DiffEntry]`, `warnings: list[str]`, `error: str | None`.
  - `async check_device(desired: DeviceDesired, make_client: Callable[[str], DeviceClient]) -> DeviceReport` — connect, read, overlay (`desired.sections` over live; `name` only if not None; secrets compared internally), diff; secret sections in report carry masked kinds only. `refused` when live `_hw_id`/class is not LYWSD03MMC-class (hw ids 0,3,4,5,10,14) or fw layout unknown: no writes attempted.
  - `async apply_device(desired, make_client, *, set_time: bool = False) -> DeviceReport` — as `check`, then writes differing sections in order 0x55, 0x20, 0x01, 0x18, 0x12(gated; skip entirely unless `xiaomi_enabled`), optional `0x23` UTC time last; catches session drop after a write → `reconnect()` → fresh read → re-overlay → (re-write if still differing, max 2 passes) → final read compare → `applied`/`verify-failed`. Warnings list includes explicit text when `adv_crypto` flips false→true or `advertising_type` changes.
  - `desired_for(live, desired) -> dict` pure helper (overlay semantics) — unit-tested directly.

- [ ] **Step 1: Write failing tests** with `FakeTransport` (from Task 4, extended in test code): converged device → zero writes recorded; one-field drift → exactly one write with the overlay-encoded payload, then `applied`; session-drop fake (transport closes after first write, `reconnect` restores) → still `applied`; non-LYWSD03MMC hw fixture → `refused`, zero writes; `adv_crypto` flip → warning text present; secret differs → report entries contain no hex substring of the secret.
- [ ] **Step 2: Run, verify failure.**
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run tests** → PASS.
- [ ] **Step 5: Commit** `feat: check/apply engine with reconnect-safe verify`.

### Task 6: CLI (`discover/capture/check/apply/dump`) + example inventory

**Files:**
- Create: `atc_fleet/cli.py`, `atc_fleet/__main__.py`, `tests/test_cli.py`
- Modify: `pyproject.toml` (`[project.scripts] atc-fleet = "atc_fleet.cli:main"`), `README.md` (create: usage, inventory layout, receiver note for adv_crypto)

**Interfaces:**
- Consumes: Tasks 1–5.
- Produces: `main(argv=None) -> int` implementing the five subcommands from the spec; exit-code precedence 2 > 1 > 0 across the fleet; `check`/`apply` accept zero or more MAC args (default: all inventory devices); unknown MAC → error line + contributes exit 2; `discover` prints MAC/name/RSSI and names `ATC_*`/`LYWSD03*` matches first; `capture --mac` writes `common.yaml` (refuses overwrite without `--force`), device stub, and secrets only with `--capture-secrets`; `dump --mac` prints raw hex per command with secret replies masked (`<masked len=N>`); `--json` on discover/check prints machine-readable reports (secrets still masked).

- [ ] **Step 1: Write failing tests** (monkeypatched client factory / fake transports): `check` converged → 0; drift → 1; one unreachable + one drift → 2 with both lines printed; unknown CLI MAC → 2; `dump` output contains no bindkey hex; `capture` refuses overwrite without `--force`.
- [ ] **Step 2: Run, verify failure.**
- [ ] **Step 3: Implement** per Interfaces; README documents the HA step required when `adv_crypto` is enabled (add per-device bindkey from `secrets.yaml` to the BTHome integration).
- [ ] **Step 4: Run full suite** (`pytest -q`) → PASS.
- [ ] **Step 5: Commit** `feat: atc-fleet CLI with discover/capture/check/apply/dump`.

### Task 7: Hardware verification (reachable subset, then fleet)

**Files:**
- Create: `docs/verification-2026-12-21.md` (run log)
- Modify: `inventory/common.yaml` / device stubs as produced by `capture` (no real secrets in git)

**Interfaces:**
- Consumes: Task 6 CLI.
- Produces: evidence in the run log that the tool works against real hardware; no code unless a hardware-only defect is found (fix goes through Tasks 1–6 tests first).

- [ ] **Step 1:** `atc-fleet discover` — record reachable MACs/RSSI (expected at design time: `ATC_EE0002`, `ATC_DDEEFF`; bring the remaining three into range).
- [ ] **Step 2:** `atc-fleet capture --mac AA:BB:CC:DD:EE:FF` → edit generated `common.yaml` to fleet target (`adv_crypto: true`); create device files for all five (names: current device names unless owner renames); owner places real bindkeys in `inventory/secrets.yaml` (chmod 600).
- [ ] **Step 3:** `atc-fleet check` (all five) — expect drift only on `adv_crypto`/bindkey until applied; record output.
- [ ] **Step 4:** Single-device harmless trial first: apply to `DDEEFF` with only `memo_averaging` changed in a scratch inventory copy → re-read shows exactly that change → restore. This confirms/denies the session-drop assumption (Task 5).
- [ ] **Step 5:** Fleet `apply`, then fleet `check` → exit 0 for every in-range device; update HA BTHome bindkeys from `secrets.yaml` *before/with* the crypto flip; unreachable devices listed explicitly (not counted pass).
- [ ] **Step 6:** Idempotence: run `apply` again → reports converged with zero writes; run `check` twice → identical output.
- [ ] **Step 7: Commit** `docs: hardware verification run log and fleet inventory`.

## Self-review notes

- Spec coverage: inventory schema → Tasks 3/6/7; codecs incl. fw layouts, RF table, HW decoding → Tasks 1–2; two-credential handling + gating → Tasks 2/3/5; reconnectable transaction → Tasks 4–5 + Task 7 Step 4; exit codes and unknown-MAC rule → Task 6; capture caveat re golden unencrypted state → Tasks 3/6/7; verification §1–4 of spec → Tasks 1–6 tests + Task 7. Roadmap phases 2–4 intentionally out of scope.
- Type consistency: `DeviceDesired`, `DeviceReport`, `CmdSpec`, `Transport`, `DeviceClient` are defined once (Tasks 3–5) and consumed unchanged later; codec dict keys match the spec's YAML example verbatim.
- No git remote exists yet; commits are local. Secrets never enter git at any step (`.gitignore` lands in Task 1, example file in Task 3).
