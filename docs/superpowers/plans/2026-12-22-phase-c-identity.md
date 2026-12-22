# Phase C Identity & Gated Operations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Port the identity/lifecycle commands (`0x10` MAC, `0x11–0x17` Mi keys, `0x56` defaults, `0x72` reboot, `0xDD` Long-Range reset) as explicit gated CLI operations, plus a simulated-only PIN placeholder (`0x70`) that never connects or writes.

**Architecture:** Pure codecs plus a staged Mi-key reader in the client (termination pinned by a read-only capture spike before coding the reader), single-attempt writes for one-shot ops with masked readback confirmation, and CLI operations that never touch inventory files except reading `secrets.yaml` directly by MAC for `mi-keys --write`.

**Tech Stack:** Python ≥3.11, `bleak`, `PyYAML`, `pytest`/`pytest-asyncio` (dev). No new runtime deps.

**Spec:** `docs/superpowers/specs/2026-12-22-phase-c-identity-design.md`

## Global Constraints

- PIN setting is simulated only in this phase: `pin` takes no `--mac`, never connects, never writes; it validates 6 digits and prints the payload that *would* be sent with the upstream lockout warnings. No flag may make it real.
- One-shot/destructive writes (`mi-keys --write/--erase/--restore`, `mac --set/--clean`, `defaults`, `lr-reset`) are single-attempt `write_no_reply` — never the retrying `request()` (a retry after a lost reply would swap Mi keys back on `--restore`). Confirmation is by masked readback; unknown-outcome exits 2 with `unknown outcome — re-check manually`.
- Gated ops without `--yes` issue zero BLE writes; previews are masked where secrets are involved (`mi-keys --write` prints command + byte lengths only, after loading/validating `secrets.yaml` presence).
- Secrets (token/bindkey) are never printed anywhere: `mi-keys --show` masks token/bindkey/cfg as `set (N bytes)`; DevNameID and MAC may be shown.
- `mac` set/clean never rewrite inventory files; post-write scan: `--set` looks for the known new MAC, `--clean` diffs pre/post `ATC_*` snapshots; not-found after an acknowledged write is a warning with exit 0.
- New operations do not participate in the Phase A firmware banner.
- Sensor naming by last three octets in prose; tracked files contain no real MACs/suffixes/secrets; repo text in English.
- Debug flash commands and THB2/iSearching remain permanently out of scope.

## Review Focus

- `pin` accidentally becoming a real write path (e.g. shared gated-write helper), or leaking the entered PIN/payload: pinned by a test asserting the client factory is never called and the sentinel PIN appears nowhere in output.
- `mi-keys --write` preview or `--show` output leaking token/bindkey bytes: pinned by sentinel-secret assertions on stdout+stderr.
- `--restore` double-swap on retry: single-attempt writes pinned by fake-transport write-count tests.
- `mac --set` making the sensor unreachable in HA/inventory silently: post-scan + explicit warnings pinned; inventory files untouched asserted.
- Staged Mi readback hanging or misreporting an empty key set as incomplete: spike-derived fixtures (healthy + empty) pin termination in Task 2 tests.

---

### Task 1: Read-only spike — pin the staged Mi-keys protocol

**Files:**
- Create: `/tmp/opencode/mi-spike/` scratch (raw captures stay outside the repo; only redacted structure is committed as fixtures)
- Test fixtures later in Task 2 (derived synthetic bytes, dummy secrets)

**Interfaces:**
- Consumes: existing `DeviceClient`/transport on one fleet sensor (read-only).
- Produces: a written protocol summary (in the Task 2 commit message/test comments): exact `[0x15]` request shape, chunk framing (`[cmd][total_len][data…]` accumulation per webapp `buf11`), block ids/order, completion condition (end-of-keys marker vs idle timeout), and empty-set behavior. Real secret bytes from the spike are **never** copied into the repo — fixtures use dummy values with identical lengths/framing.

- [ ] **Step 1:** Script (bleak, read-only): connect to one fleet sensor, subscribe `0x1F1F`, send `[0x15]`, log every notification (cmd byte, length, offset) for up to 20 s or until idle 3 s. Also capture `[0x10]` (MAC get) reply framing.
- [ ] **Step 2:** Cross-check the capture against firmware `get_mi_keys` stages (`cmd_parser.c`) and the webapp accumulator (`TelinkMiFlasher.html` ~1430–1510); write the protocol summary into Task 2 test docstrings. If the device returns no Mi blocks (empty set), record exactly what it sends instead.
- [ ] **Step 3:** No code committed from the spike itself except the summary note in Task 2's commit.

### Task 2: Codecs — MAC, PIN encode, Mi staged-block accumulator

**Files:**
- Modify: `atc_fleet/codec.py`, `atc_fleet/commands.py`
- Test: `tests/test_codec_identity.py`

**Interfaces:**
- Consumes: Task 1 protocol summary.
- Produces:
  - `parse_mac_reply(data) -> dict` (`{"mac": "AA:..", "rand": "XX"}`) from `[0x10][0x08][mac rev][rand2]` per spike/webapp byte order.
  - `encode_mac_set(mac: str, rand: str | None = None) -> bytes` (`[0x10][6|8][reversed mac][rand?]`) and `encode_mac_clean() -> bytes` (`[0x10, 0x00]`); bad MAC/rand hex → `CodecError`.
  - `encode_pin(value: int) -> bytes` (`[0x70][u32 LE]`); `validate_pin_str(s: str) -> int` (exactly 6 digits → int 0..999999, else `CodecError`).
  - `class MiBlockAccumulator`: `feed(data: bytes) -> bool` (True when the readback is complete per the spike-pinned condition), `blocks: dict[int, bytes]`; malformed framing raises `CodecError`. Chunk semantics per webapp: byte0 chunk cmd id, byte1 total block length, following bytes append to that block's buffer until total reached.
  - Registry: `0x10 mac`, `0x15 mi_keys_all`, `0x16 mi_restore`, `0x17 mi_erase`, `0x56 defaults`, `0x72 reboot`, `0xDD lr_reset`, `0x70 pin` (parse None).

- [ ] **Step 1: Write failing tests** — MAC reply/set round-trip with placeholder MAC; clean payload exact; pin encode `123456 -> 70 40 e2 01 00`, validate rejects `12345`, `1234567`, `12a456`; accumulator: spike-derived synthetic chunk sequence (dummy secret bytes) completes and yields expected block ids/lengths; truncated sequence → not complete; garbage framing → `CodecError`.
- [ ] **Step 2: Run tests, verify failure.**
- [ ] **Step 3: Implement** per Interfaces + spike summary.
- [ ] **Step 4: Run tests** → PASS.
- [ ] **Step 5: Commit** `feat: identity codecs (MAC/PIN encode, staged Mi-key accumulator)`.

### Task 3: Client staged Mi reader + single-attempt identity writes

**Files:**
- Modify: `atc_fleet/client.py`
- Test: `tests/test_client_identity.py`

**Interfaces:**
- Consumes: Task 2 accumulator/codecs; existing transport.
- Produces:
  - `class MiKeysIncomplete(Exception)` with `.partial: dict[int, bytes]`.
  - `DeviceClient.read_mi_keys_all(timeout=10.0, idle=3.0) -> dict[int, bytes]`: writes `[0x15]` once, feeds notifications into `MiBlockAccumulator` until complete; timeout/idle → `MiKeysIncomplete(partial)`. Never retries the request.
  - `DeviceClient.get_mac() -> dict` (request `[0x10]`, parse reply).
  - Writes are plain `write_no_reply` payloads built by CLI/engine-free helpers in cli (no new client write methods beyond `write_xiaomi_keys` reuse for the `0x12` block + MTU).

- [ ] **Step 1: Write failing tests** — fake transport with spike-shaped chunk sequence → reader returns all blocks; truncated sequence → `MiKeysIncomplete` with partial blocks, exactly one `[0x15]` write recorded; `get_mac` parse.
- [ ] **Step 2: Run tests, verify failure.**
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run tests** → PASS.
- [ ] **Step 5: Commit** `feat: staged Mi-key reader and MAC get in client`.

### Task 4: CLI operations — `mac`, `mi-keys`, `defaults`, `reboot`, `lr-reset`

**Files:**
- Modify: `atc_fleet/cli.py`, `atc_fleet/inventory.py` (secrets-by-MAC loader helper only)
- Test: `tests/test_ops_identity_cli.py`

**Interfaces:**
- Consumes: Tasks 2–3; existing `_connect` pattern from Phase B ops and inventory resolution (flag > config > XDG default).
- Produces:
  - `load_secrets_for_mac(inventory_dir: Path, mac: str) -> dict` in `inventory.py`: reads `<dir>/secrets.yaml` directly (missing file/mac/key → `InventoryError`), validates via existing secret validators; does **not** load the full inventory.
  - `mac --mac X [--set MAC[:RAND]] [--clean] [--yes] [--no-scan]`: no action flags → get (print MAC+rand). `--set/--clean` without `--yes` → print would-be payload hex, exit 2, zero writes. With `--yes`: single write, disconnect, post-scan (snapshot diff for clean, target search for set; scan via injected `discover_fn` defaulting to the discover implementation, 30 s), warn-not-fail on not-found (exit 0). Never rewrites inventory files.
  - `mi-keys --mac X (--show|--write|--erase|--restore) [--yes] [--inventory DIR]`: show → staged readback, masked report (DevNameID/MAC clear, token/bindkey/cfg as `set (N bytes)`/`absent`); write → masked preview when no `--yes` (loads+validates secrets first, prints lengths only), with `--yes` sends MTU+`0x12` once then masked readback verify; erase `--yes` → `[0x17]` once + readback-confirm absent; restore `--yes` → `[0x16]` once + masked readback. Any post-write verify failure → exit 2 `unknown outcome — re-check manually`.
  - `defaults --mac X --yes`: sends `[0x56]` once, re-reads config, prints summary + drift warning vs inventory. Without `--yes`: print payload `56`, exit 2, zero writes.
  - `reboot --mac X`: sends `[0x72]`, prints reboot-on-disconnect notice. `lr-reset --mac X`: sends `[0xDD]` once, re-reads config, prints before/after `bt5phy/longrange`.
  - All connecting ops: open/retry path, exceptions → stderr + exit 2, no tracebacks, no banner.

- [ ] **Step 1: Write failing tests** — fake transports: mac get prints placeholder MAC; mac set/clean without `--yes` → exit 2 + zero writes + payload printed; mi-keys show masks sentinel secret bytes (assert sentinel not in stdout+stderr); mi-keys write without `--yes` → masked preview contains lengths but not sentinel hex, zero writes; write with `--yes` → exactly one MTU + one `0x12` write, readback verify; erase/restore single-write counts; gated-op missing secrets → exit 2 before connecting (factory never called for write).
- [ ] **Step 2: Run tests, verify failure.**
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run tests + full suite** → PASS.
- [ ] **Step 5: Commit** `feat: gated identity operations (mac/mi-keys/defaults/reboot/lr-reset)`.

### Task 5: PIN simulated-only subcommand (interactive double entry + mandatory secrets save)

**Files:**
- Modify: `atc_fleet/cli.py`, `atc_fleet/inventory.py` (`store_pin_code` helper, `pin_code` in secret validation)
- Test: `tests/test_pin_simulation.py`

**Interfaces:**
- Consumes: Task 2 `encode_pin`/`validate_pin_str`; inventory resolution (flag > config > XDG default).
- Produces:
  - `store_pin_code(inventory_dir: Path, mac: str, pin: str) -> Path` in `inventory.py`: loads existing `secrets.yaml` if present (must be a mapping), sets `pin_code` (6-digit string) for the MAC, writes atomically mode 0600 (tmp+`os.replace`, `O_CREAT` 0600), returns the path. Creates the inventory dir if needed.
  - `_SECRET_KEYS` gains `pin_code`; `_validate_secrets` requires exactly 6 decimal digits for it.
  - `main(..., pin_input_fn=None)`: defaults to `getpass.getpass`. `pin --mac <MAC>` handler: prompt twice via `pin_input_fn` (`"New PIN: "` / `"Confirm PIN: "`), mismatch or invalid format → stderr error exit 2, nothing saved. On match: `store_pin_code(...)`, then print to stderr one simulated line (device by last three octets, `simulated only — not sent`) plus upstream warnings. **Neither PIN nor payload hex is ever printed.** The handler builds no BLE client (factory-injection counter stays zero in tests).

- [ ] **Step 1: Write failing tests** — fake `pin_input_fn` sequence: match → exit 0, `secrets.yaml` in tmp inventory contains `pin_code` for the MAC with mode 0600, factory calls == 0, sentinel PIN string not in stdout+stderr; mismatch → exit 2, no file written/changed; invalid format → exit 2; save merges with pre-existing other secrets without dropping them.
- [ ] **Step 2: Run tests, verify failure.**
- [ ] **Step 3: Implement** per Interfaces. No BLE code path reachable from this handler.
- [ ] **Step 4: Run tests** → PASS.
- [ ] **Step 5: Commit** `feat: simulated-only PIN subcommand (interactive double entry, mandatory secrets save)`.

### Task 6: Hardware verification (read-only + lr-reset confirmation)

**Files:**
- Modify: `docs/verification-2026-12-21.md` (append Phase C section, redacted)
- No code expected unless a hardware-only defect appears (fix via Tasks 2–5 tests first)

- [ ] **Step 1:** `mac` get on all five sensors (read-only) — compare with inventory filenames/known addresses.
- [ ] **Step 2:** `mi-keys --show` on all five (masked) — record which blocks exist per sensor type; confirm no secret material in output.
- [ ] **Step 3:** `lr-reset` status-only confirmation: read config, run `lr-reset` on the formerly coded-PHY sensor (already bt5phy=false via fleet apply → expected no-op change), re-read and confirm bits unchanged. Owner-confirmed before running.
- [ ] **Step 4:** `pin` simulation smoke on the owner-designated test sensor (chosen for its stable cell voltage and predictable behaviour; identified only in-session, never in tracked docs): interactive double entry via injected input, confirm exit 0, `pin_code` saved in the local XDG `secrets.yaml`, and no BLE connection attempted (factory counter / no device traffic).
- [ ] **Step 5:** Append redacted results; full suite green.
- [ ] **Step 6: Commit** `docs: Phase C hardware verification (masked readbacks)`.

## Self-review notes

- Spec coverage: MAC get/set/clean + post-scan (T4), Mi show/write/erase/restore with staged reader pinned by spike (T1–T4), defaults/reboot/lr-reset (T4), PIN simulation structural (T5), retry/confirmation matrix (T3/T4), banner exclusion (no wiring), hardware verification incl. masked outputs (T6).
- Type consistency: `MiBlockAccumulator.feed()`, `read_mi_keys_all()`, `MiKeysIncomplete(partial)`, `load_secrets_for_mac()` used identically across tasks; `encode_pin`/`validate_pin_str` only in codec + pin CLI.
- Proportion: 6 tasks; the spike (T1) exists because staged-protocol termination cannot be pinned from docs alone.
