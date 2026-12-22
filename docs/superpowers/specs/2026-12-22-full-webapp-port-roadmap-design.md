# Full webapp port — roadmap design (Phase A detailed)

Date: 2026-12-22
Status: builder-checked 2026-12-22 (4 points settled as builder calls in
Phase A: banner-only TTY gating via `DeviceReport.fw_warning`, shared
helper for capture/dump, flag precedence, stale-cache fallback);
awaiting human approval

## Intent

V1 (done) covers declarative fleet configuration of the device config
(`0x55`), comfort, name, bindkeys and time. The project goal is to port
**all settings/commands of the pvvx webapp** (`TelinkMiFlasher.html` and
siblings) to this CLI. That is several independent sub-projects; they will
be delivered in phases, each with its own spec/plan cycle. This document
fixes the roadmap and the architecture they share, and designs Phase A in
detail. THB2/iSearching (different SoC, different protocol) is assessed
for feasibility and explicitly deferred to its own spec.

## Command inventory (firmware `cmd_parser.h` + webapp extras)

Already implemented: `0x01` name, `0x12` Xiaomi keys (write + MTU),
`0x18` EEP bindkey, `0x20` comfort, `0x23` time (set on apply), `0x55`
device config.

Not yet implemented, grouped:

- Device info/debug reads: `0x00` dev id (hw/sw version, sensor types,
  services bitmask), `0x02` internal device addresses, `0x03` I2C scan,
  `0x04` I2C universal transaction, `0x05` sensor ID, `0x06` flash JEDEC.
- Identity & keys: `0x10` MAC, `0x11` Mi DevNameID, `0x13` Mi cfg,
  `0x14` Mi deleted-keys mark, `0x15` get all Mi keys, `0x16` restore
  prev Mi keys, `0x17` erase all Mi keys.
- Display/time: `0x21` TrSc (external trigger scan) config, `0x22`
  external LCD data, `0x24` clock delta (+calculate), `0x60/0x61` LCD
  buffer dump/stream.
- Sensors: `0x25/0x26` TH sensor coef/default, `0x27/0x28` MY18B20,
  `0x29` RH config, `0x2A` RH calibration, `0x2B` KZ2, `0x2C` KZ3,
  `0x2D` XBR818, `0x2E/0x2F` SCD41 config/default (webapp), `0x49`
  HX71X, `0x68` SDM DAC.
- Triggers: `0x40` reed-switch config (DIY), `0x44/0x45` TRG config/output.
- Data: `0x33` live measures notify, `0x35` memo read, `0x36` memo clear.
- Lifecycle: `0x56` factory-default config, `0x70` PIN code,
  `0x71` MTU exchange (already used internally), `0x72` reboot on
  disconnect, `0x73` ExtOTA (BigOTA/Zigbee images), `0x77` SCD41
  functions (webapp), `0xDD` long-range reset.
- OTA: standard Telink BLE OTA + Mi `Do Activation` for stock firmware
  (the webapp's main flow; upstream `utils/ble_ota.py` already ports it).
- Debug (dangerous): `0xD1` OTA clear, `0xD3` write flash block,
  `0xD4` read flash block, `0xD5` erase sector, `0xD7` change boot,
  `0xDC` EEP read/write, `0xDE` debug.

## Approaches considered

1. **Phased port on the existing registry architecture (chosen).**
   Each phase adds `CmdSpec` entries + codecs + inventory sections,
   reuses transport/diff/engine, and is validated offline (vectors from
   the webapp/firmware) plus on the owner's five LYWSD03MMC where the
   command applies. Hardware we do not own (SCD41, MY18B20, HX71X, DAC,
   reed/TRG-equipped boards, EPD models…) gets codec-level tests only,
   gated by the `0x00` services bitmask / HW id so writes are refused
   on unsupported classes.
2. **Big-bang**: one spec for everything. Rejected: ~45 commands with
   wildly different risk (PIN lockout, flash erase, Mi-key erase) cannot
   be validated as one unit, and most have no hardware here to test on.
3. **THB2/iSearching driver first**: rejected for now (see Feasibility);
   it serves neither the owner's fleet nor the Telink command surface.

## Roadmap

- **Phase A — firmware freshness banner** (detailed below). Small,
  immediate, orthogonal.
- **Phase B — useful, low-risk LYWSD03 commands**: `0x00` dev info
  (also upgrades gating from HW-id heuristics to the services bitmask),
  `0x25/0x26` sensor coefficients (where fw ≥0x47 offsets actually live),
  `0x44/0x45` TRG, `0x22` ext LCD data, `0x21` TrSc, `0x24` clock delta,
  `0x33` live measures, `0x35/0x36` memo read/clear, `0x02/0x05/0x06`
  info reads, `0x03` I2C scan (read-only diagnostic).
- **Phase C — identity & dangerous operations, explicitly gated**:
  `0x10` MAC, full Mi-key set `0x11–0x17` (readback staged protocol,
  erase/restore behind confirmation), `0x70` PIN (with the firmware's
  "forgotten PIN = hardware flasher only" warning), `0x56` factory
  defaults (confirmation flag), `0x72` reboot-on-disconnect,
  `0xDD` long-range reset. Each destructive op requires `--yes`-style
  explicit opt-in per device and is never part of declarative `apply`
  unless the inventory section explicitly enables it.
- **Phase D — OTA as a batch wrapper over upstream `ble_ota.py`** (done
  2026-12-22; scope narrowed by owner decision to official pvvx BLE
  firmware for LYWSD03MMC-class devices only — see the Phase D spec):
  verified 2026-12-22 — upstream `utils/ble_ota.py` is actively
  maintained (last commits 2026-10-28 / 2026-11-21, webapp updated
  2026-11-23) and covers the standard Telink BLE OTA path: release
  selection by HW id from `firmware.json`, `--check`, `--file`,
  `--force`, device-list file, and `--stock` Mi activation
  (register+login). The only webapp OTA features it lacks are ExtOTA
  (`0x73`, >128 KB / Zigbee images) and the `TelinkOTA.html`
  old-protocol variant. `atc_fleet` will therefore **vendor a pinned
  snapshot** of `ble_ota.py` (MIT licensed; provenance header with
  upstream commit SHA and date, plus a sync procedure) and expose it
  as an `update` subcommand driven by our YAML inventory: sequential
  per-device status/reporting for the whole fleet, `--check` for all,
  passthrough of `--file/--force/--stock`. Devices needing ExtOTA are
  reported as unsupported by the wrapper (with the web flasher named
  as fallback) rather than silently mishandled; porting `0x73` is a
  possible later addition, not part of the wrapper. The Phase A
  banner then points to a real remedy.
- **Debug commands `0xD1–0xDE`**: out of scope, permanently for this
  project (owner decision). No flash-block read/write/erase commands
  will be implemented.
- **Other webapp pages** (GraphMemo/GraphAtc/DevPoint/Advertising) are
  views over Phase B data (memo read, live measures, passive scan);
  a `listen`/`memo` output (CSV/JSON) covers them without cloning pages.
  `USBCOMFlashTx` (USB-UART programming) is not BLE and stays out.

Each phase gets its own spec/plan; this document is the shared frame.

## Phase A design: firmware freshness banner

Goal: in interactive use, warn when a connected device's firmware is
older than the latest pvvx release, so `check`/`apply` users notice
before relying on version-specific encodings.

Facts:
- Device firmware version is already parsed: byte 1 of the `0x55`
  reply (`_ver`, e.g. 0x59 = 5.9). `0x00` dev-info (Phase B) will add
  the BCD `sw_version` for ZB/other classes later; Phase A uses `0x55`.
- Latest release: upstream `firmware.json`
  (`https://raw.githubusercontent.com/pvvx/ATC_MiThermometer/master/firmware.json`)
  has integer fields `version` (release, e.g. 89 = 0x59) and `betaver`.
  `ble_ota.py` already fetches this file the same way.

Behavior:
- A `VersionChecker` fetches `firmware.json` (timeout 5 s) unless
  disabled. Result cached on disk
  (`~/.cache/atc-fleet/firmware.json`, TTL 24 h, written atomically);
  in-memory thereafter. Cache policy: a corrupt cache is treated as
  missing and triggers one refetch; if the fetch then fails and an
  expired-but-valid cache exists, the stale value is used (advisory
  only); otherwise `latest = None`.
- Flag/environment precedence (builder call): `--no-version-check`
  (skip network entirely) > `ATC_FLEET_NO_VERSION_CHECK=1` >
  `--version-check` (force banner printing). `--version-check` only
  forces *printing*; it never re-enables fetching when opted out.
  Passing both `--version-check` and `--no-version-check` is a CLI
  error (argparse conflict, exit 2).
- The checker is injectable: engine functions take
  `latest_fw: int | None = None`. Tests always pass explicit values;
  no network in tests, ever.
- Shared helper `firmware_warning(ver: int | None, latest: int | None) -> str | None`
  lives in the engine module and is used by every path, including
  `capture`/`dump`, which call `read_state()` directly and therefore
  print the banner themselves (stderr, same gating) from
  `live["device_config"]["_ver"]` when present. No HW-class restriction
  on the banner itself: any device reporting a parsable version byte
  can be warned about.
- When `live._ver < latest`, the warning text is:
  `firmware 5.1 < latest 5.9 — consider updating (see 'atc-fleet update', Phase D)`.
  Devices on beta (`_ver >= betaver > latest`) get no warning.
- Output gating (builder call): **only the firmware warning** is
  TTY-gated. It is carried on `DeviceReport` as a dedicated
  `fw_warning` field (not in `warnings`), printed by the CLI to
  **stderr only when stderr is a TTY** (interactive use) or when
  `--version-check` forces it. All pre-existing warnings
  (`adv_crypto` flips etc.) keep their current unconditional stdout
  behavior — scripts and `--json` consumers are unaffected, and
  stdout is never polluted by the banner. `--no-version-check`
  skips the network entirely. Privacy note in README: the check
  contacts GitHub raw content; opt out with the flag/env.
- Network/cache failures are silent (no warning, no error): freshness
  is advisory, never a failure mode. A debug line is available behind
  `ATC_FLEET_DEBUG=1` on stderr.
- Applies to `check`, `apply`, `capture`, `dump` in interactive mode.
  `discover` does not connect, hence no version available and no
  banner there.

Verification: unit tests with injected `latest_fw` (older/equal/newer/
beta-on-device, `None` = silent) for the shared helper; fake-transport
engine test asserting the warning lands in `DeviceReport.fw_warning`
(and not in `warnings`); CLI tests with a stub checker asserting the
TTY-gated stderr banner on check/capture/dump, `--version-check`
forcing, flag-conflict exit 2, and `--no-version-check` skipping the
fetch; cache TTL/corruption/stale-fallback tests with `tmp_path`.

## THB2 / iSearching: out of scope, definitively

Owner decision (2026-12-22): do **not** implement THB2/iSearching (or
other PHY622x2/ST17H66B families) in this project. They use different
SoCs, a different GATT config service (`0xFCD2`, numeric service
commands in `PHY62x2BTHome.html`) and a different OTA with USB-COM
first-flash; they belong to a separate tool/repo if ever pursued.

## Future idea (backlog, not yet designed): inter-sensor calibration

The owner has not used the webapp's graph/memo pages yet and will study
them. A later phase could use *statistical co-location calibration*:
place several sensors together for N hours, collect simultaneous
readings (memo download / live measures from Phase B), compute each
sensor's offset against the fleet median (robust statistics), and
apply corrections via the sensor coefficients (`0x25`, Phase B).
Prerequisites: Phase B memo/live data access. Minimum co-location
duration, sample count, and outlier handling are to be designed when
that phase is scoped; it is not part of this roadmap's commitments.

## Constraints carried over (all phases)

- Secrets never printed/committed; destructive ops gated; writes refused
  on unsupported HW/fw classes (prefer `0x00` services bitmask gating
  from Phase B onward).
- Every codec round-trips against webapp/firmware-derived vectors;
  every write path is exercised on the owner's LYWSD03MMC fleet when the
  command applies to it, one device first, before fleet-wide use.
- Public-repo hygiene: English in tracked files, no real MACs/suffixes,
  placeholder examples only.

## Builder calls (settled here)

- Phase A compares against the *release* field only; beta devices newer
  than release are never warned.
- Banner channel is stderr + TTY-gated **for the firmware warning
  only** (`DeviceReport.fw_warning`); existing warnings keep
  unconditional stdout; `--json` unchanged.
- Cache TTL 24 h in the user cache dir; expired cache is a fallback
  when refetch fails, corrupt/insane-timestamp cache triggers one
  refetch. Fetching happens only when the banner could be shown
  (TTY stderr or `--version-check`): piped/cron runs never contact
  GitHub (final-review ruling, superseding the earlier
  fetch-anyway-for-cache behavior).
- Flag precedence: `--no-version-check` > env opt-out >
  `--version-check` (force print only); both flags together = CLI error.
- Debug flash commands (`0xD1–0xDE`) are permanently out of scope.
- THB2/iSearching support is permanently out of scope for this repo.
- Phase D vendors upstream `ble_ota.py` (pinned snapshot + provenance)
  instead of reimplementing OTA; ExtOTA `0x73` support is a possible
  later addition only.
