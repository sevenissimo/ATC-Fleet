# Phase C — Identity & gated operations (design)

Date: 2026-12-22
Status: awaiting human approval

## Intent

Port the identity/key/lifecycle commands of the pvvx webapp as explicit,
gated CLI **operations** (not declarative inventory state): MAC
get/set/clean, full Xiaomi Mi-key readback/write/erase/restore, factory
default config, reboot-on-disconnect, Long-Range reset — and a
**simulated-only PIN command** (interactive double entry, mandatory
save to local `secrets.yaml`) that never writes to a device.

Owner constraints: no real PIN setting in this phase (a forgotten PIN
would require USB-TTL flashing to recover, and there is no time for
that now); nothing here is part of fleet `apply` (identity changes
break Home Assistant addressing and are per-device decisions).

## Operations

### `mac` — get / set / clean (`0x10`)

- Get: send `[0x10]`; reply `[0x10][0x08][mac 6 reversed][rand 2]`
  (byte order per webapp `mikeys.mac` handling). Print colon MAC + rand.
- Set: `[0x10][len=6|8][mac reversed][rand2?]`, from `--set AA:BB:...`
  (12 hex) or with `--rand XX` (16 hex total). Firmware reboots the
  device on disconnect after a MAC change. Gated by `--yes` (without it:
  print the would-be payload and exit 2, zero writes — same pattern as
  other gated ops).
- Clean: `[0x10][0x00]` restores the default MAC (flash sector erase +
  reboot on disconnect). Also `--yes`-gated.
- Post-write scan (on by default, `--no-scan` to skip, 30 s): for
  `--set` it looks for the known new MAC; for `--clean` it snapshots
  `ATC_*` advertisers before the write and reports any *new* MAC that
  appears after (the restored default is not knowable in advance).
  Not-found after a device-acknowledged write is a warning with exit
  0 (the write succeeded; the device may simply be slow to reappear),
  never a silent success. It does **not** rewrite inventory files
  (the device file is named by MAC; the owner renames it deliberately).

### `mi-keys` — show / write / erase / restore (`0x15/0x12/0x17/0x16`, plus `0x11/0x13/0x14` readback)

- Show: send `[0x15]`; read back the staged multi-frame protocol the
  webapp accumulates (`buf11`: each chunk carries total length then
  data; blocks keyed by command id `0x10` MAC, `0x11` DevNameID,
  `0x12` token+bindkey, `0x13` cfg, `0x14` deleted-keys marks).
  Output is **masked**: DevNameID string shown (not secret), MAC shown,
  token/bindkey/cfg shown only as `set (N bytes)` — never values.
  Incomplete staging (timeout mid-sequence) → partial report + exit 2.
- Write: `[0x71 0x20]` MTU exchange then `[0x12][token 12B][bindkey 16B]`
  from the local inventory `secrets.yaml` (`xiaomi_token`,
  `xiaomi_bindkey`); missing keys → exit 2 before connecting. `--yes`
  gated. Secrets are located by reading `secrets.yaml` directly from
  the resolved inventory directory (flag > config > XDG default) by
  MAC — the full inventory is not loaded, `xiaomi_enabled` in the
  device file is not required (the explicit `--yes` operation is the
  intent), and a MAC absent from inventory is a valid target (recovery
  use-case, like `info`/`dump`). The no-`--yes` preview is **masked**:
  it loads/validates the secrets (presence + lengths) but prints only
  `would send 0x12 token+bindkey (<N>+<M> bytes)` — never the payload hex.
- Erase: `[0x17]` then readback-confirm absent. `--yes` gated.
- Restore: `[0x16]` swaps to previous token+bindkey. `--yes` gated.

### `defaults` — factory device config (`0x56`)

Send `[0x56]` (firmware copies `def_cfg` to `cfg`, persists, replies
with the new config), then print the resulting device_config summary.
Resets **only** `device_config` (bindkey/Mi keys untouched — verified
in firmware: `flash_write_cfg(&cfg, EEP_ID_CFG, ...)` only).
`--yes` gated, with an explicit warning that comfort/sensor/TRG
sections in inventory will show drift afterwards.

### `reboot` — reboot on disconnect (`0x72`)

Send `[0x72]`; firmware sets the reboot-on-disconnect flag (no payload
semantics beyond that). Print that the device will reboot when this
connection drops. No `--yes` (non-destructive to state), still an
explicit user-invoked operation only.

### `lr-reset` — Long Range reset (`0xDD`)

Send `[0xDD]` (any payload other than `[0xDD,0x01]`): firmware clears
`longrange`+`bt5phy` in `cfg`, **persists to flash**, replies with the
new config, and reboots on disconnect if those bits changed. Print the
before/after `bt5phy/longrange` state. Not `--yes`-gated beyond being
an explicit operation (its effect is also expressible via `apply`, but
this is the one-shot recovery path for a coded-PHY-stuck sensor).

Recovery (why this persisted write is acceptable, owner-confirmed):
the change is fully reversible — re-apply a config with
`bt5phy/longrange: true` via `apply`, send `[0xDD,0x01]` (firmware sets
both bits), send factory defaults (`0x56`), or manually write the same
frames to characteristic `0x1F1F` from a phone app such as nRFConnect
per the upstream README instructions. No lockout state is reachable
through this command alone (contrast `0x70` PIN, simulated only).

### `pin` — SIMULATED ONLY (`0x70`)

- Codec `encode_pin(value: int) -> bytes` = `[0x70][u32 LE]`, tested.
- CLI `pin --mac <MAC>`: **requires `--mac`** (it selects which entry
  of the local `secrets.yaml` the PIN is mandatory-saved under; it is
  never used to connect). The PIN is entered **interactively twice**
  (no-echo prompt, Unix `passwd` style); a mismatch aborts with exit 2
  and saves nothing. Exactly 6 decimal digits are validated
  (`000000`..`999999`, `000000` = disable semantics documented).
- On match, the PIN is **mandatorily saved** as `pin_code` (string,
  preserving leading zeros) into the resolved inventory directory's
  `secrets.yaml` (created mode 0600 if absent, atomic rewrite merged
  with existing entries); a save failure exits 2.
- Output: one simulated-operation line on stderr (device shown by last
  three octets) plus the upstream warnings (enabling/disabling erases
  all pairing info and reboots; a forgotten PIN requires hardware
  flashing). Neither the PIN nor its encoded payload hex is ever
  printed. Exit 0.
- **Never connects, never writes to the device.** There is no flag in
  this phase that makes it real; the handler does not even build a
  BLE client. A future phase may revisit real PIN setting only with
  an explicit owner decision and a recovery plan.

## Retry/confirmation matrix (builder call)

- One-shot/destructive writes (`mi-keys --write/--erase/--restore`,
  `mac --set/--clean`, `defaults`, `lr-reset`): **single-attempt**
  `write_no_reply` — never the retrying `request()` (a retry after a
  lost reply would e.g. swap Mi keys twice on `--restore`).
- Confirmation: `defaults`/`lr-reset` re-read `0x55` and print the
  resulting summary; `mi-keys --write/--restore` verify via masked
  readback (presence/lengths match); `mi-keys --erase` verifies the
  token/bindkey block is absent; `mac` verifies via the post-scan.
- A timeout *after* a write whose acknowledgement was lost counts as
  "unknown": the confirmation read decides the outcome; if that also
  fails, exit 2 with `unknown outcome — re-check manually`, never a
  blind retry of the destructive write.

## Banner (builder call)

The new operations do **not** participate in the Phase A firmware
banner (consistent with Phase B ops `info`/`memo`/`listen`): no
version fetch, no banner; `check/apply/capture/dump` remain the
banner surface.

## Staged Mi-keys readback termination (builder call)

Before coding the reader, a read-only discovery spike captures the raw
staged replies from a fleet sensor (`[0x15]` request, no writes) and
pins the completion condition from the actual byte stream cross-checked
with firmware `get_mi_keys` stages and the webapp accumulator (block
`0x14` completion / end-of-keys marker vs idle timeout). The captured
frames become test fixtures. An empty/deleted key set is whatever the
spike shows the device answers (short/absent blocks), represented as
explicit `absent` entries in the masked report — never as an error.

## Architecture

- `codec.py`: `parse_mac_reply`, `encode_mac_set(mac, rand=None)`,
  `encode_mac_clean`, `encode_pin`, Mi-keys staged-block parser
  (`parse_mi_block(cmd_id,total,data) -> dict` accumulation helper is
  stateful — implemented as a small `MiKeyReader` class in client or
  codec; plan decides), `parse_defaults_reply` reuses `parse_cfg55`.
- `commands.py`: specs for `0x10` (mac), `0x15/0x16/0x17` (mi ops),
  `0x56` (defaults), `0x72` (reboot), `0xDD` (lr_reset), `0x70` (pin,
  parse None — simulated).
- `client.py`: `read_mi_keys_all(timeout)` staged reader returning
  `{cmd_id: bytes}` or raising `MiKeysIncomplete(partial)`;
  single-write helpers reuse `write_no_reply`/`request`.
- `cli.py`: subcommands `mac`, `mi-keys` (sub-actions
  `--show|--write|--erase|--restore`), `defaults`, `reboot`,
  `lr-reset`, `pin`. Connecting ops reuse the open/retry path (no
  banner, per above); gated ops without `--yes` print the would-be
  payload — **masked for `mi-keys --write`** (lengths only), hex for
  the non-secret ops — and exit 2 with zero BLE writes.
- `inventory.py`: no schema change (Mi keys already in `secrets.yaml`
  from V1). `mac` operations never rewrite inventory files.

## Verification

1. Codec tests for every payload above, byte-exact from webapp senders
   and firmware handlers; staged Mi readback accumulation incl.
   truncated-stream failure.
2. Fake-transport CLI tests: every gated op without `--yes` issues
   zero writes; `pin` never connects (factory never called) and prints
   the simulated payload; `mi-keys --show` output contains no secret
   bytes (assert sentinel secret not in stdout).
3. Hardware read-only pass: `mac` get + `mi-keys --show` + `lr-reset`
   *status* readback comparison on the fleet (masked output only).
   `defaults`, MAC set/clean, Mi erase/restore/write are **not**
   executed on fleet hardware in this phase without a separate
   owner-confirmed run; `lr-reset` may be trial-run on the
   coded-PHY-stuck sensor only (its config is already bt5phy=false
   via apply, so the operation is expected to be a no-op confirmation).

## Out of scope

Real PIN setting (owner decision, this phase), declarative identity in
`apply`, OTA (Phase D), debug flash commands and THB2/iSearching
(permanent), other sensor-family commands (Phase B leftovers by design).

## Builder calls (settled here)

- `pin` requires `--mac` (save target only) and never connects;
  simulation is structural (handler builds no BLE client at all).
  Double-entry interactive prompt; mandatory save to `secrets.yaml`
  as `pin_code`; neither PIN nor payload hex is ever printed.
- `mac` set/clean do not rename inventory files automatically.
- Mi-keys show masks token/bindkey/cfg as `set (N bytes)`; DevNameID
  and MAC are shown in clear (not secrets).
- `defaults` output summarizes resulting device_config; it does not
  clear comfort/sensor/TRG sections on the device (firmware only
  rewrites `cfg`), and the CLI warns they will drift vs inventory.
