# Phase B — LYWSD03 useful commands (design)

Date: 2026-12-22
Status: builder-checked 2026-12-22; owner decided per-section skip
(incl. per-device-only `trsc`); precondition/memo/ext-data contracts
settled as builder calls below; awaiting human approval

## Intent

Port the low-risk, fleet-relevant remainder of the pvvx webapp command
surface (roadmap Phase B in `2026-12-22-full-webapp-port-roadmap-design.md`)
as **one** phase: device-info reads used for capability gating, sensor
calibration coefficients, TRG configuration, external LCD data, clock
delta, trigger-scan config, live measurement streaming and memo
(history) download/clear. Debug flash commands and THB2/iSearching stay
permanently out of scope (owner decision). OTA stays Phase D (batch
wrapper over vendored upstream `ble_ota.py`).

## Command inventory and shape of the work

Payloads below are from `cmd_parser.c` (firmware) cross-checked with
`TelinkMiFlasher.html` (`CustomBlkParse`, senders). Set payloads never
carry the reply-only version byte (the V1 lesson); each codec documents
its set format explicitly.

### Read-only info (new `info` operation + gating data)

- `0x00` dev info: reply `[0][revision][hw_version u16][sw_version u16]
  [dev_spec_data u16][services u32][bsensors u32…]`. `dev_spec_data`
  low/high bytes are sensor type ids 1/2. `services` is the
  `dev_services_t` bitmask (ota, ota_ext, pincode, bindkey, history,
  screen, long_range, ths, rds, key, out_pins, inp_pins, time_adj,
  hadr_clock, th_trg).
- `0x02` internal device addresses, `0x05` sensor ID (u32),
  `0x06` flash JEDEC ID, `0x03` I2C scan (diagnostic; reply is the scan
  result bytes as the webapp logs raw).
- These merge into one `info` CLI operation (human table or `--json`)
  and into `dump` raw output. `0x00` also upgrades engine gating: when
  the reply is available, section writes are gated on the services
  bitmask (e.g. `ths` for sensor config, `th_trg` for TRG, `history`
  for memo); when `0x00` times out (older firmware), the existing
  HW-id heuristic remains the fallback. Refusals keep the current
  `refused` status behavior.

### Declarative configuration (new inventory sections, overlay semantics)

Same partial-overlay-on-live-read model as V1 `device_config`/`comfort`:

- `sensor` (`0x25`): coefficients `temp_k u32, humi_k u32, temp_z i16,
  humi_z i16` (12-byte set payload after cmd). YAML in webapp *display
  units*: `temp_k`/`humi_k` are stored/100 (floats, e.g. the firmware
  slope 1.00 is stored as 65536 and displays as 655.36 — the codec must
  round-trip the stored integers exactly), `temp_z_c`/`humi_z_pct` are
  stored/100 degrees/percent. Reply additionally carries sensor `id`,
  I2C address and (fw ≥4.9) sensor type; those are read-only context,
  preserved in raw state, never written. **Precondition before any
  write**: capture `0x25` from all five fleet sensors read-only and
  sanity-check stored values against the per-sensor defaults in
  firmware (`sensors.c` tables) — the webapp display scaling vs the
  firmware `>>16` formula is exactly the kind of trap that corrupted a
  device in V1 testing. `0x26` (reset sensor coefficients to defaults)
  is *not* declarative: it is a gated CLI operation
  (`sensor-default --yes`) because it destroys calibration.
- `trg` (`0x44`): thresholds/hysteresis ×0.01, reed-switch type +
  report interval where the version supports them. Payload shape is
  version-dependent (pre-0x26: 7 bytes with ×0.1 hysteresis; 0x26–0x36:
  9 bytes; ≥0x37: +`rds_rpint u16` +`rds_type u8`). Encode from the
  *live* version like `0x55`. YAML: `temp_threshold_c`,
  `humidity_threshold_pct`, `temp_hysteresis_c`, `humidity_hysteresis_pct`,
  `reed_mode` (none|switch|counter), `reed_invert`, `reed_report_s`.
  `0x45` (set TRG output pin) is an operation (`trg-out 0|1`), not state.
- `clock` (`0x24`): `delta` i16 (tick-step adjustment, 1/16 µs per second
  in the webapp's units). One integer field; set payload `[0x24][i16]`.
- `trsc` (`0x21`): `interval_s` u32 + target `mac`. Written only where
  the webapp enables it (LYWSD03 HW ids 0/3/4/5/10/14 and fw ≥0x53);
  otherwise skipped per-section (see Refusal scope). `trsc` is a
  **per-device section only**: putting it in `common.yaml` is an
  inventory validation error. Disable on a device by omitting the
  section (no declared state → unmanaged); there is no null-mac
  sentinel in V1 of this phase.

### Operations (CLI subcommands, not inventory state)

- `memo` (`0x35` read / `0x36` clear): read up to N records (default
  50, webapp button default; webapp cap 19632; each record: count u16,
  timestamp u32, temp i16 ×0.01, humidity u16 ×0.01, battery mV u16,
  streamed as notifications until the end marker). Output CSV by
  default (columns: `count,timestamp,temp_c,humidity_pct,battery_mv`;
  timestamp as ISO-8601 UTC converted from the u32 epoch, battery as
  stored mV), `--json` for structured; `--out FILE` optional (stdout
  otherwise). Fewer records than N (early end marker) is success with
  what arrived. An interrupted stream (timeout/disconnect before the
  end marker) keeps the partial rows already emitted, warns on stderr,
  and exits 2 — partial data is never discarded silently, which keeps
  it usable for the later calibration idea. Clear requires `--yes`
  (firmware itself requires the `0x12 0x34` magic after the command).
- `listen` (`0x33`): start/stop live measurement notifications for a
  bounded duration or count; human lines by default, `--jsonl` for
  machine consumption. Parses the standard (non-CO2/EPD-variant)
  measure frame; unsupported variants are reported, not guessed.
- `ext-data` (`0x22`): set external LCD number(s) with validity
  seconds. CLI mirrors the webapp fields: `--big` (float, ×0.1 stored),
  `--small` (int), `--valid-secs` (u16, default 60), `--flags` (u8,
  default 0). LYWSD03 format only (big i16 ×0.1, small i16, vtime u16,
  flags u8); ranges validated against the i16/u16 fields; other HW
  classes refused until their format is implemented.
- `info`: as above. `dump` gains the new read commands' raw replies.

## Architecture changes

- `codec.py`: new pure functions per command (parse/encode), all
  version-shaped from the live reply where applicable.
- `commands.py`: register `0x00, 0x02, 0x03, 0x05, 0x06` (info),
  `0x21, 0x22, 0x24, 0x25, 0x33, 0x35, 0x36, 0x44, 0x45` with
  `section=` for the declarative ones (`sensor`, `trg`, `clock`,
  `trsc`) and operation specs for the rest.
- `client.py`: `read_state()` optionally includes dev-info (`0x00`)
  with a short timeout and silent fallback; memo streaming needs a
  multi-reply reader (collect notifications until end marker/timeout).
- `engine.py`: overlay/diff extends to the new sections generically
  (same partial-state rules); services-bitmask gating replaces/augments
  the HW-id refusal; write order: existing order with bindkey still
  before `0x55`; new sections written after `0x55` (sensor coefficients
  affect readings, TRG/clock/trsc are independent SETs).
- `inventory.py`: allowlist + validation for `sensor`, `trg`, `clock`,
  `trsc` sections (ranges per webapp/firmware limits); unknown keys
  still rejected everywhere.
- `cli.py`: new subcommands `info`, `memo`, `listen`, `ext-data`,
  `trg-out`, `sensor-default`; `check/apply` automatically cover the
  new declarative sections; banner (Phase A) unchanged.

## Verification

1. Codec unit tests for every new command: round-trips and fixtures
   derived byte-by-byte from webapp parse/send code; version-variant
   payloads for `0x44` (three shapes) and `0x25` reply extensions.
2. Read-only hardware pass on all five fleet sensors: `info`, sensor
   coefficients capture (the precondition above), TRG/clock/trsc
   reads, short `listen`, short `memo` read — compare against webapp
   semantics and firmware defaults tables. No writes in this pass.
3. One-device write trials, reversible first: sensor zero-offset small
   change → re-read shows exactly it → restore; clock delta set →
   readback; TRG threshold change → readback → restore. Then fleet
   `apply` of the new sections only where the owner declares them.
4. Memo clear and sensor-default are tested only via fake transport +
   (optionally) one explicit owner-confirmed run; never in fleet apply
   by default.

## Out of scope (Phase B)

OTA/ExtOTA (Phase D), identity/Mi-key full set/PIN/MAC/defaults
(Phase C), debug flash commands (permanent), THB2/iSearching
(permanent), other sensor families' coefficient commands
(`0x27/0x28, 0x29, 0x2A, 0x2B, 0x2C, 0x2D, 0x49, 0x68`, SCD41
`0x2E/0x77`) — codecs may be added later per family; here they are
refused by gating, never guessed.

## Refusal scope (owner decision, builder-check)

Unsupported/unreadable declared sections are **skipped per-section**
with an explicit warning in the device report; all other sections of
that device are checked/written normally, and the device status is
computed from the handled sections. This applies to services-bitmask
gating, firmware-version gating (e.g. `reed_*` fields pre-0x37 are
dropped from the *encoding* for that firmware while the rest of `trg`
still applies), and read timeouts on old firmware (fall back to the
HW-id heuristic). The one exception remains whole-device `refused` for
an unrecognized `0x55` layout / unknown HW class (V1 behavior), where
no section can be trusted. `read_state()` therefore reads a section
only when it is declared in inventory or needed for gating (dev-info
is attempted best-effort always, with silent fallback).

## `0x25` precondition pass criteria (builder call)

Passing means: captured stored coefficients for each fleet sensor are
consistent with the firmware defaults for its detected sensor type
(`sensors.c` tables) after applying the documented conversions, OR
the stored values are self-consistent round-trip values from a prior
webapp session. The firmware struct/formula (`(reg_k * k) >> 16 + z`)
is the authority over webapp display scaling if they disagree. On
mismatch: declarative `sensor` writes are halted phase-wide (the
section stays read-only and warns), while all other Phase B work
proceeds; zero-offset-only writes are not a silent fallback.

## Builder calls (settled here)

- YAML sensor units are webapp display units (k/100, z ×0.01 float);
  stored integers are the round-trip authority.
- `memo` defaults to CSV on stdout; `listen` human lines, `--jsonl` opt-in.
- `ext-data`, `trg-out`, `sensor-default`, memo-clear are operations,
  never inventory state; sensor-default and memo-clear need `--yes`.
- `0x00` gating is best-effort: timeout → existing HW-id heuristic,
  never a hard failure of `check`.
