# ATC fleet configuration tool — design

Date: 2026-12-21
Status: approved 2026-12-21 (owner decisions incorporated: BTHome encrypted
fleet target, owner-held credentials in secrets.yaml, all-LYWSD03MMC fleet).
The repository is public: never commit secrets or reserved information
(real bindkeys/tokens, real device MACs/names, home-network details). The
tracked tree ships only `inventory/*.example.yaml` placeholders; the real
inventory lives locally and is gitignored.

## Intent and why

Five Xiaomi-style BLE temperature/humidity sensors run the pvvx custom
firmware (ATC_MiThermometer). Today they are configured one at a time through
the TelinkMiFlasher webapp, copying values by eye. The goal is a declarative,
programmatic, deterministic configuration of the whole fleet from the Linux
host that already has a Bluetooth adapter: the same base configuration for
all devices, small per-device overrides (device name, RF TX power, bindkeys),
and a `check` mode that proves reality matches the declared state.

The end goal of the project is a full port of the webapp's functionality to
the CLI. V1 is the first slice: fleet configuration of the device config.
Later phases (below) add the remaining webapp commands one group at a time,
using the same architecture.

## Goals, non-goals, anti-goals

Goals (V1):
- Read the live configuration of a device over BLE (characteristic `0x1F1F`
  of service `0x1F10`) and decode it into human-readable fields.
- Declare desired state in YAML: `common.yaml` shared by the fleet,
  one `<device>.yaml` per sensor that extends `common.yaml`, and a separate
  `secrets.yaml` holding bindkeys (BTHome EEP bindkey and Xiaomi
  token/bindkey are different credentials, see Protocol).
- `check`: connect (read-only), diff live vs desired, print a per-field
  table, exit non-zero on drift or unreachable device. No writes.
- `apply`: for each device, write only the commands whose desired state
  differs, then re-read and verify; report per-field result.
- `capture`: read one reference ("golden") device and emit `common.yaml`
  (and a per-device stub) so no value is ever transcribed by hand.
- Fleet target state (owner decision, 2026-12-21): **BTHome encrypted for
  every device** (`advertising_type: bthome`, `adv_crypto: true`, per-device
  EEP bindkey from `secrets.yaml`). MiHome/Xiaomi advertising is
  decommissioned for this fleet; Xiaomi token/bindkey support stays in the
  schema and tool (gated, roadmap Phase 3) but nothing in the fleet target
  enables it. Note the currently reachable reference device still advertises
  unencrypted, so the first fleet `apply` flips `adv_crypto` on: receivers
  (Home Assistant BTHome) must be given the bindkeys at the same time or
  they will stop decoding that sensor.
- `discover`: list reachable pvvx sensors (MAC, name, RSSI).
- Offline unit tests for every encode/decode path, using captured vectors.

Non-goals (V1): firmware OTA, sensor calibration coefficients, TRG/reed
switch, memo download, Mi-key management beyond setting token+bindkey when
explicitly enabled, LCD dump, debug flash commands. These are roadmap phases.

Anti-goals / failure modes to avoid:
- Writing a whole struct built from defaults for fields the user never
  declared. Partial desired state must overlay the live device state.
- Reinterpreting reserved/unknown bytes. Anything not modeled is preserved
  byte-for-byte from the live read.
- Printing or logging bindkeys/tokens in clear text (diffs show `set`/`unset`/
  `matches`/`differs`, never the value).
- Bricking a device by writing a layout for the wrong firmware/HW variant:
  the write format is derived from the device's own reported version, and
  unsupported versions/HW classes are refused (read/dump only).

## Constraints (verified against firmware and webapp sources)

Sources of truth used: `ATC_MiThermometer` master (`src/inc/app.h`,
`src/inc/cmd_parser.h`, `src/inc/sensor.h`, `utils/ble_ota.py`) and
`pvvx.github.io/ATC_MiThermometer/TelinkMiFlasher.html` (`CustomBlkParse`,
`SendCustomConfig`), plus a live read-only probe of device
`AA:BB:CC:DD:EE:FF` (fw 5.9) from this host.

- Config transport: service `0x1F10`, characteristic `0x1F1F` (notify +
  write-without-response). First byte = command id; replies are notified
  back on the same characteristic. Command ids are defined in
  `cmd_parser.h` (0x01 name, 0x10 MAC, 0x11–0x17 Xiaomi keys, 0x18 EEP
  bindkey, 0x20 comfort, 0x22 ext LCD data, 0x23 time, 0x24 time delta,
  0x25/0x26 TH-sensor config, 0x33 measures notify, 0x35/0x36 memo,
  0x44/0x45 TRG, 0x55 device config, 0x56 config default, 0x70 PIN,
  0x71 MTU, 0x72 reboot-on-disconnect, 0x73 ExtOTA, 0xDD LR reset, plus
  debug ids 0xD1–0xDE).
- `0x55` payload = firmware version byte followed by the packed `cfg_t`
  struct (firmware `app.h`): `flg`, `flg2`, then bytes 4–5 whose meaning
  depends on version (pre-0x47: signed `temp_offset`/`humi_offset` in 0.1
  units; ≥0x47: `flg3` bitfield + `event_adv_cnt`), then
  `advertising_interval` (×62.5 ms), `measure_interval` (multiplier),
  `rf_tx_power` (code, see below), `connect_latency` ((n+1)×20 ms),
  `min_step_time_update_lcd` (×0.05 s), `hw_ver` (read-only, echoed back),
  `averaging_measurements` (memo averaging count, ≥ fw 0x20 layouts).
  Shorter replies exist for fw < 0x20 (no `hw_ver`/`averaging`).
- Bit meanings in `flg`/`flg2` depend on board class (LYWSD03MMC vs
  MJWSD05MMC vs LYWSD02MMC…): e.g. bit 3 is show-clock on LYWSD03MMC but
  x100 on MJWSD05MMC; bit 5 is show-battery vs AM/PM. V1 knows the
  LYWSD03MMC class; other HW ids decode to raw bits and are refused for
  writes until their class is implemented. HW id comes from reply byte 11
  with the version-dependent decoding already used by `ble_ota.py`
  (`parse_cfg`): direct id for fw ≥ 0x48, low nibble/extended-id schemes
  below that.
- `advertising_type` (flg bits 0–1): 0 ATC1441, 1 Custom (pvvx), 2 MIJIA
  (MiHome), 3 BTHome. (Older firmware maps 3 to BTHome v1; the enum name in
  YAML is `bthome`, capture records the raw code too.)
- RF TX power is a code, not a dBm number: VANT codes 130–191
  (−25.18…+3.01 dBm) and VBAT codes 23–63 (+3.23…+10.46 dBm), per the
  webapp select table. YAML takes `rf_tx_power_dbm` plus `rf_tx_supply:
  vant|vbat` (default `vant`) and maps through that exact table; a dBm
  value not in the table is an error, never rounded. VBAT codes above
  +3 dBm carry the firmware's own "needs a stronger supply" caveat and
  produce a warning.
- Two different credentials, both in `secrets.yaml`:
  - BTHome/EEP beacon bindkey: command `0x18`, 16 bytes (32 hex chars).
    Used when `adv_crypto` is set for BTHome/Custom beacons.
  - Xiaomi Mi keys: command `0x12`, token (12 bytes) + bindkey (16 bytes),
    sent as one 29-byte block, and the webapp first requests MTU exchange
    (`0x71 0x20`). Only relevant for `advertising_type: mijia`.
  Writing Xiaomi keys can break an existing MiHome binding; V1 only touches
  them when the device file explicitly enables it.
- Credential provenance (owner decision): the owner already holds the
  per-device keys and places them in `secrets.yaml` himself. The tool
  applies them and, for `check`, reads the device value back internally
  and compares without printing it; it does not need to recover keys from
  devices or generate new ones in V1 (`capture --capture-secrets` remains
  an optional convenience, not the provisioning path).
- Connectivity is flaky by design: pvvx devices are connectable only
  intermittently (scan first, then connect, retry), and BlueZ connections
  time out sometimes. `ble_ota.py` already encodes this pattern (scan via
  `find_device_by_filter` up to 60 s, sleep-and-retry the first write,
  3 attempts per device). V1 reuses that approach; one device failed to
  connect on the first probe attempt and succeeded on retry patterns used
  for the other.
- Observed fleet state at design time: only 2 of 5 sensors visible from
  this host (RSSI −79…−86 dBm): `AA:BB:CC:DD:EE:02` (`ATC_EE0002`) and
  `AA:BB:CC:DD:EE:FF` (`ATC_DDEEFF`, fw 5.9, hw id 4, advertising 2.5 s,
  measure ×4, tx code 169 = VANT +0.04 dBm, comfort at defaults
  21–26 °C / 30–60 %). The other three must be brought into range (or their
  advertise/connect windows awaited) before `apply`; `check` reports them
  as unreachable rather than guessing.
- Fleet composition (owner decision): all five sensors are LYWSD03MMC
  (HW revision may still differ, e.g. B1.4 vs B1.9, which the per-device
  `hw_ver` echo handles). V1 acceptance is therefore: tool built and
  verified on the reachable subset first, then `apply`+`check` on all
  five once they are in range. No other board class is in the V1 fleet.

## Approaches considered

1. **Dedicated Python CLI with `bleak`, declarative YAML inventory**
   (chosen by the human partner for V1, full webapp port as end goal).
   Pure codec modules + a thin BLE client + a command registry so each
   later phase is "add a command spec + YAML section", not a rewrite.
2. Full port of the webapp config surface in one go. Rejected for V1:
   large, mixes risky commands (PIN, Mi-key erase, debug flash) with the
   daily fleet-config need; but it remains the project roadmap.
3. Automate TelinkMiFlasher.html in a headless browser via Web Bluetooth.
   Rejected: fragile, slow, hard to test, no diff/check semantics.

## Inventory design (declarative state)

Directory layout (default `inventory/`, overridable with `--inventory`):

```
inventory/
  common.yaml          # fleet-wide desired state (versioned in git)
  AABBCCDDEEFF.yaml    # per-device: extends common, overrides (git)
  ... one file per sensor, named by MAC without colons, uppercase
  secrets.yaml         # bindkeys per MAC (NEVER versioned; gitignored)
```

`common.yaml` (V1 fields, human units; only fields present are enforced):

```yaml
device_config:            # command 0x55
  advertising_type: bthome        # atc1441|custom|mijia|bthome
  adv_crypto: true                # flg2.adv_crypto (beacon encrypted)
  adv_flags: true                 # flg2.adv_flags
  bt5phy: false
  longrange: false                # CAUTION: resets on power cycle (fw)
  comfort_smiley: true            # flg bit2
  show_clock: true                # flg bit3 (LYWSD03MMC class)
  show_battery: false             # flg bit5 (LYWSD03MMC class)
  temp_unit_fahrenheit: false     # flg bit4
  tx_measures: true               # flg bit6
  lp_measures: false              # flg bit7
  smiley: 5                       # flg2 bits0-2, used if not comfort_smiley
  advertising_interval_ms: 2500   # multiple of 62.5, 62.5..10000
  measure_interval: 4             # multiplier of advertising interval
  rf_tx_power_dbm: 0.04           # exact table lookup, see Constraints
  rf_tx_supply: vant
  connect_latency_ms: 1000        # (n+1)*20, capped per fw version
  lcd_min_step_s: 2.5             # x0.05 s, 0.5..12.75
  memo_averaging: 60              # 0 = memo off
  # fw < 0x47 only:
  # temp_offset_c: -0.4           # x0.1, -12.5..12.5
  # humi_offset_c: 0.6
  # fw >= 0x47 only:
  # adv_interval_delay: 0         # flg3 low nibble
  # event_adv_cnt: 5              # >=5
comfort:                  # command 0x20, x0.01 units in YAML as floats
  temp_lo_c: 21.0
  temp_hi_c: 26.0
  humi_lo_pct: 30.0
  humi_hi_pct: 60.0
```

`<device>.yaml`: a top-level `extends: common.yaml` (relative to the
inventory dir; the only supported base in V1, deep-merged: mappings merge
recursively, scalars/lists replace, explicit `null` deletes a key inherited
from common), plus identity and overrides:

```yaml
extends: common.yaml
device:
  mac: AA:BB:CC:DD:EE:FF
  name: ATC_DDEEFF        # desired 0x01 name; omitted = do not manage name
device_config:
  rf_tx_power_dbm: -5.03  # per-device TX power (example)
secrets_ref: secrets.yaml # which file holds this device's credentials
xiaomi:
  enabled: false          # gate for touching Mi token/bindkey (0x12)
```

`secrets.yaml` (mode 0600 recommended; loader warns if world-readable):

```yaml
AA:BB:CC:DD:EE:FF:
  bthome_bindkey: "<32 hex>"        # command 0x18 (EEP bindkey)
  xiaomi_token: "<24 hex>"          # command 0x12, only if xiaomi.enabled
  xiaomi_bindkey: "<32 hex>"        # command 0x12
```

Rules: secrets are merged last and only into the matching MAC section;
they are never printed (diffs show `matches`/`differs`/`missing`);
`capture` writes secrets only with an explicit `--capture-secrets` flag;
a device whose `advertising_type` needs a credential that is absent in
secrets is reported as a configuration error in `check`, not silently
skipped. Loader validation: MAC format, MAC↔filename match, hex lengths
(32/24 chars), unknown keys rejected (typos must not silently no-op),
value ranges per Constraints.

`capture <mac>` emits: `common.yaml` from the golden device's live
`0x55`+`0x20` (fields it could decode; raw bits preserved in a
`_raw:` escape hatch per section for anything unmodeled), the device file
with `rf_tx_power`/`name` as overrides, and (opt-in) the device's current
bindkeys via `0x18`/Mi-key readback into `secrets.yaml`. Caveat given the
fleet target above: capture faithfully records the golden device's
*current* (unencrypted) state, so the generated `common.yaml` must then be
edited to the target (`advertising_type: bthome`, `adv_crypto: true`)
before the first fleet `apply` — `check` will show exactly that diff.

## Commands (V1 CLI)

```
atc-fleet discover [--timeout s] [--json]
atc-fleet capture --mac MAC [--capture-secrets] [--force]
atc-fleet check [--inventory DIR] [MAC ...]        # read-only diff, exit 1 drift, 2 unreachable/error detail in output
atc-fleet apply [--inventory DIR] [MAC ...]        # write diffs only, re-read, verify
atc-fleet dump --mac MAC                           # raw hex of every V1 command reply (debugging, mask secrets)
```

`apply` per device: scan→connect (retry policy from Constraints) → read
live state → build desired = live overlaid with merged YAML → encode per
reported fw/HW → write only commands that differ, in fixed order (0x55,
0x20, 0x01, 0x18, then gated 0x12 with preceding `0x71 0x20`) → re-read
everything → compare → print field table. Writes that change radio
parameters (0x55) may drop or reboot the session on some firmware: this
has not been verified against a real write, so the client treats the
transaction as *reconnectable* — after writing it tries to re-read in the
same session, and if the session is gone it reconnects (same retry
policy) and re-reads there. Because desired state is a pure overlay of a
fresh live read, re-running any step is idempotent; the first hardware
`apply` (Verification §3) is the occasion that confirms this behavior.
`check` additionally warns explicitly when applying would flip
`adv_crypto` or `advertising_type` (receiver-breaking changes).
Setting the clock is intentionally not declarative state in V1 (time is
volatile); `--set-time` on `apply` additionally sends `0x23` with host UTC
time. Sensible builder call, flagged here.

## Architecture (extensible to the full port)

Single Python ≥3.11 package, dependencies `bleak` + `PyYAML` only:

- `atc_fleet/codec.py` — pure, offline-testable encode/decode: `0x55`
  struct per fw layout (pre-0x20, 0x20+, ≥0x47 field repurposing),
  `0x20` comfort, `0x01` name, `0x18` bindkey, `0x12` Mi block, RF-power
  table, HW-id decoding (ported from `ble_ota.parse_cfg`). Vectors:
  the captured replies of `DDEEFF` from the design-session probe
  (`0x55`: `555987100a062804a9313104b400`, `0x01`: `014154435f444445454646`,
  `0x20`: `203408280ab80b7017`) — the plan's first task saves these as
  fixtures under `tests/fixtures/`. Firmware layouts that no currently
  reachable device exercises (pre-0x20, pre-0x47 offsets) get synthetic
  vectors derived from `CustomBlkParse`/`cfg_t` in the upstream sources
  (local clones were made under `/tmp/opencode/` during design; the plan
  re-fetches them if absent rather than vendoring upstream code).
- `atc_fleet/inventory.py` — YAML load, `extends` deep-merge, secrets
  merge, validation, masking; `capture` emitters.
- `atc_fleet/commands.py` — command registry: each spec has id, name,
  YAML section, parser, builder, min-fw/HW-class gating, secret flag.
  V1 registers 0x01/0x12/0x18/0x20/0x23/0x55; every later phase is a new
  registry entry + tests, reusing transport and diff machinery.
- `atc_fleet/client.py` — `BleakTransport` (scan/connect/notify/write with
  the retry and first-write pacing patterns from `ble_ota.py`) behind a
  small protocol so tests inject a fake transport; notify routing by
  command id with timeouts and reply-length checks.
- `atc_fleet/cli.py` — argparse commands above; sequential fleet handling.
  Exit-code contract (builder call): 0 = every selected device converged;
  1 = drift or verify-failed; 2 = configuration/operational error
  (invalid inventory, missing secret, unreachable device). Precedence on
  mixed fleets is **2 > 1 > 0**; per-device status lines are always
  printed so partial success is visible regardless. A MAC passed on the
  CLI that is absent from the inventory is a configuration error (2),
  not an ad-hoc target: the inventory is the only source of desired state.

Reused verbatim/adapted from upstream `utils/ble_ota.py` (MIT-licensed
project, same author ecosystem): scan-then-connect flow, write-response
selection, `parse_cfg` HW decoding, CRC table where OTA lands in Phase 4.
No upstream code is vendored wholesale in V1; OTA itself is a later phase.

## Roadmap to the full webapp port (post-V1, for orientation)

- Phase 2 — calibration & triggers: `0x25/0x26` sensor coefficients
  (incl. the fw ≥0x47 world where offsets live here, not in `0x55`),
  `0x44/0x45` TRG + reed switch, `0x22` ext LCD data, `0x24` clock delta,
  `0x33` live measures, `0x35/0x36` memo read/clear (GraphMemo data),
  `0x21` TrSc config.
- Phase 3 — identity & keys: `0x10` MAC, full Mi-key set `0x11–0x17`
  (readback, delete, restore — all gated), `0x70` PIN (gated, with the
  firmware's "forgotten PIN = hardware flasher" warning), `0x72`
  reboot-on-disconnect, `0x56` factory-default config (explicit
  confirmation flag), `0xDD` long-range reset.
- Phase 4 — firmware & exotic: standard OTA + ExtOTA `0x73` (port of
  `ble_ota.py` incl. `--stock` activation), LCD dump `0x60/0x61`,
  per-sensor extras (`0x27` MY18B20, `0x29` RH, `0x2e/0x77` SCD41,
  `0x49` HX71X) gated by the `0x00` device-info services bitmask, and
  finally the debug flash ids `0xD1–0xDE` behind an explicit
  `--dangerous` flag. Other webapp pages (Advertising/Graph*) are
  read-only views over Phases 2–3 data, not separate protocols.

## Verification (how V1 success is checked)

1. Unit tests (offline): codec round-trips for every fw layout branch
   using the captured vectors; RF table exact-match/miss; inventory merge
   (override, `null`-delete, unknown-key rejection); secrets masking
   (no secret substring in any rendered output); fake-transport
   client tests for retry/timeout/no-reply paths.
2. Hardware smoke (read-only first): `discover` finds the reachable
   sensors; `dump` on `DDEEFF` reproduces the probe values from the
   design session; `capture` from `DDEEFF` → `check` against itself
   reports zero drift.
3. Hardware apply on **one** device: change one harmless field
   (e.g. `memo_averaging`), `apply`, re-read shows exactly that change
   and nothing else; then restore. Only after that, fleet `apply` +
   final `check` exit 0 for every reachable device; unreachable ones are
   listed explicitly (expected until all 5 are in range).
4. Regression: `check` is idempotent — running it twice, and running
   `apply` when already converged, writes nothing (asserted via the
   write log in test mode and by identical re-reads on hardware).

## Builder calls (settled here, do not re-ask)

- Partial-state overlay on live reads (never default-fill undeclared
  fields); unmodeled/reserved bytes preserved from the live reply.
- `rf_tx_power_dbm` is an exact table lookup; capture emits the exact
  dBm label of the live code so round-trip is lossless.
- YAML numbers are human units (ms, °C, %); the inventory schema above
  is normative for V1.
- Secrets never logged/printed; `secrets.yaml` gitignored, permission
  warning if group/world-readable.
- Sequential (not parallel) device handling: one BLE adapter, and the
  devices are connectable only intermittently.
- `--set-time` is an `apply` option, not declarative state.
- GW: devices whose HW class is not LYWSD03MMC-class decode read-only
  (raw bits shown) and refuse writes until their class lands.
