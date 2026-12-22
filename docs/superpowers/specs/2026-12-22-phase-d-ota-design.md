# Phase D — OTA update design

Date: 2026-12-22
Status: implemented 2026-12-22 (hardware-verified on the non-updated
fleet sensor; see docs/verification-2026-12-21.md, Phase D section)

## Intent

Completing the roadmap: `atc-fleet` gains a firmware update path for its
fleet — the remedy the Phase A freshness banner points to — by wrapping
the upstream `utils/ble_ota.py` flasher, not reimplementing Telink BLE
OTA.

**Official scope (owner decision): pvvx BLE firmware only.** `atc-fleet
update` selects the latest pvvx BLE release image automatically by
hardware id (from upstream `firmware.json`) and flashes it only to
device classes whose configuration `atc-fleet` itself can later read
and write — the LYWSD03MMC class (`LYWSD03_HW_IDS` in
`atc_fleet/engine.py`, the same gate the engine already enforces).
Anyone wanting to batch-flash a custom image, a Zigbee/ExtOTA image,
or a stock-activation flow uses upstream `ble_ota.py` (or the web
flasher) directly; those paths are intentionally not exposed here.

## Non-goals

- Custom/local firmware images: no `--file` passthrough. (Upstream
  `ble_ota.py --file` remains the tool for this.)
- ExtOTA (`0x73`): >128 KB and Zigbee images. Devices whose release
  entry has no BLE `.bin` image are reported *unsupported*, with the
  web flasher named as fallback.
- Stock Xiaomi firmware activation (`--stock` / Mi register+login):
  upstream `ble_ota.py` only. Our inventory is a pvvx-fleet inventory;
  a stock device has no readable pvvx config to preflight against.
- The `TelinkOTA.html` old-protocol variant; THB2/iSearching
  (permanently out, roadmap decision).
- Auto-apply of the declarative profile after flashing: verification
  reports drift and suggests `apply`, never applies unprompted.

## Approaches

1. **Vendor + thin orchestration (chosen, roadmap decision).** Pin a
   snapshot of upstream `ble_ota.py` into
   `atc_fleet/_vendor/ble_ota.py` with minimal, documented patches;
   `atc_fleet/update.py` drives it per device from our inventory,
   adding gating, retry accounting, eligibility checks, and
   post-flash verification. The OTA wire protocol (block pacing,
   CRC, status polling, BlueZ/macOS quirks) stays upstream's problem,
   where it is actively maintained.
2. **Vendor verbatim, invoke as subprocess.** Rejected: output
   parsing to recover per-device status, no structured outcome for
   verification, and upstream's exit-code accounting is wrong
   (`RuntimeError` failures exit 0).
3. **Reimplement Telink OTA in our transport.** Rejected in the
   roadmap: duplicates the trickiest, least testable code we have,
   with no hardware diversity here to validate the quirks upstream
   already solved.

## Vendored module

`atc_fleet/_vendor/ble_ota.py`, snapshot of upstream
`ATC_MiThermometer/utils/ble_ota.py` at commit
`d1ec3a19fa5e8cabc7576c222b7c6a92593feab6` (2026-12-19), MIT —
provenance header at top of file (upstream repo/commit/date/license),
license text copied to `atc_fleet/_vendor/LICENSE-ble_ota.txt`, and a
sync procedure in the header (re-copy, re-apply the patches below,
re-run the preserved selftest vectors, update the commit/date).

Minimal patches, each listed in the header:

1. `check_image()` raises `ValueError` instead of `sys.exit`, so the
   wrapper can report per-device.
2. `update()` returns an `UpdateOutcome` dataclass
   (`status`: `checked | up-to-date | flashed`, `ver`, `hw`,
   `image_path`, `release_ver`) instead of only printing; prints to
   stdout are kept (progress/RSSI lines).
3. `update()` takes `allowed_hw_ids: set[int] | None = None`; after
   the `0x55` cfg read and **before any OTA write**, a hw id outside
   the set raises `UnsupportedDeviceError`.
4. No-BLE-image release entries (`?` / non-`.bin`) raise a dedicated
   `UnsupportedImageError` (subclass of `RuntimeError`).
5. The stock-activation path (`MiChannel`, `mi_activate`, `mi_frames`)
   and the upstream CLI `main()` are removed — out of scope above;
   the wrapper is the only entry point. `selftest()` is preserved
   (minus the `mi_frames` asserts) as importable vectors.

Everything else — `crc16_modbus`, `ota_packets`, `parse_cfg`,
`fetch` with its in-memory cache, the per-block status polling and
pacing — is verbatim upstream.

## Wrapper: `atc_fleet/update.py`

CLI: `atc-fleet update [MAC ...] [--check] [--force] [--yes]
[--inventory DIR]`, positional MACs like `check`/`apply`.

- **Targets**: no MACs = whole inventory, in inventory order;
  explicit MACs filter it. All explicit MACs are validated against
  the inventory *before any device is touched*: an unknown MAC is a
  usage error (exit 2, nothing flashed) — a typo in a fleet flash
  command must not flash the remaining sensors. Sequential only
  (one BLE radio).
- **Gates**: `--check` is read-only and needs no gate. Any flashing
  run requires `--yes`.
- **Release fetch**: when flashing (not `--check`), the wrapper
  fetches `firmware.json` once up front (HTTPS, timeout 20 s, same
  URL family as `version_check`); failure aborts before any device
  is touched (exit 2). `--check` fetches nothing (upstream parity).
  No disk cache for the image list; the image itself is fetched per
  hw id by the vendored `fetch()` and cached in-memory for the run.
- **Eligibility**: the wrapper passes `allowed_hw_ids=LYWSD03_HW_IDS`
  to the vendored `update()`. The gate fires at the point where a
  flash would actually start — after the cfg read, after the
  `--check` and already-up-to-date returns. `--check` therefore
  still surveys any hw id (useful inventory/version report), and an
  already-current non-LYWSD03 device reports `up-to-date` with its hw
  noted; only an actual pending flash on an unsupported hw raises
  `UnsupportedDeviceError` — flash those with upstream `ble_ota.py`.
  A `hw=None` cfg reply (short/garbled notify) is classified as a
  transient read failure (retryable), not as unsupported.
- **Per-device execution**: call vendored `update(mac, release, None,
  check, force)`; retry up to 3 attempts total on transient errors
  (timeouts, BLE/OS errors). `RuntimeError`/`ValueError` families
  (OTA errors, unsupported device/image, bad image) are not retried.
  A retry is safe: it restarts from the cfg read, and a device that
  already rebooted into the new firmware reports `up-to-date`.
  `--force` applies to the first attempt only — a retry never
  reflashes an image that may already have landed; instead, an
  `up-to-date` outcome reached after a failed attempt still goes
  through post-flash verification below.
- **Post-flash verification** (on `flashed` outcome, or `up-to-date`
  reached after a failed attempt): poll with fresh single-connection
  `DeviceClient` attempts (after the device's CRC-check reboot) with
  a soft 120 s deadline checked between attempts; assert
  `device_config._ver == release_ver`. Timeout/mismatch marks the
  device failed with "flash sent but verification failed — re-check",
  never a silent success. If the device is in inventory, additionally
  run the existing engine `check_device` read-only and print its
  status. The update outcome is decided by flash + version verify
  only: profile drift/refused/unreachable at this stage is reported
  (with `atc-fleet apply <MAC>` suggested on drift) but never changes
  the device's success/failure accounting or the exit code.
- **Exit codes**: 0 = every target checked/flashed/up-to-date and
  verified; 1 = any device failed, unsupported, or unverified
  (others still processed); 2 = usage/precondition errors (no
  `--yes`, unknown MAC, release fetch failure, empty target set).
- Per-device header lines reuse the inventory device name where
  available; a summary (checked/flashed/up-to-date/failed/
  unsupported counts) closes the run.

The runner is injectable (`update_fn`, `make_client`, `fetch_release`)
for tests, mirroring `main()`'s existing test seams.

## Banner text

`firmware_warning` in `engine.py` drops the "(see 'atc-fleet update',
Phase D)" tail — the command now exists.

## Verification

Unit tests:

- Vendored vectors preserved: CRC16 check value, `ota_packets`
  framing/end marker, `parse_cfg` (new + legacy extended hw id,
  short reply) — ported from upstream `selftest()`.
- Wrapper with fake `update_fn`: target resolution (all/filter/
  unknown=exit 2), `--yes` gate, release-fetch failure touches no
  device, retry accounting (transient ×3 then failed=exit 1;
  `RuntimeError` not retried and still exit 1 — the upstream bug we
  do not inherit), unsupported device/image reported per-device
  without aborting the fleet, `--check` never flashes, `--force`
  passthrough.
- Post-flash verification with fake client: version match = ok;
  mismatch/timeout = failed; profile drift reported, not applied.
- Eligibility: fake outcome/exception for hw outside
  `LYWSD03_HW_IDS` never reaches a flash.

Hardware trial on the owner's designated non-updated sensor
(firmware 5.1, identity known only in-session, never in tracked
files), in order:

1. `atc-fleet update --check <MAC>` — reports hw id + 5.1, no writes.
2. `atc-fleet update --yes <MAC>` — flashes latest release (5.9),
   post-flash verification passes.
3. `atc-fleet check <MAC>` — converged, or `apply` then converged.
4. `atc-fleet update --check` (fleet) — all five report installed
   versions; the other four already current.

Docs: README `update` section (scope statement above, in plain
terms), verification log entry (redacted identifiers), roadmap
Phase D marked done.

## Builder calls (settled here)

- No `--file`, no `--stock`, no cryptography dependency: removing the
  stock path from the vendored copy also removes the only
  `cryptography` import, so `bleak` + PyYAML stay the only deps.
- Eligibility gate lives in the vendored `update()` (pre-write),
  not in a wrapper preflight connection: one connection, one cfg
  read, no double-scan of an intermittently connectable device.
- Flash-failure accounting is the wrapper's, exit 1 — deliberately
  stricter than upstream's.
- Verification deadline 120 s: generous for CRC-check + reboot +
  advertise cycle at 5 s advertising, still bounded for scripts.
- `--check` for an explicit non-inventory MAC is refused like flash
  (uniform target rule); upstream `ble_ota.py --check` covers the
  ad-hoc case.
- Builder-check rulings (2026-12-22): eligibility gate fires only at
  actual flash time (`--check`/up-to-date still survey any hw);
  `hw=None` cfg replies are transient-retryable, never "unsupported";
  `--force` is first-attempt-only and retry-reached `up-to-date`
  still gets verified; the 120 s verification deadline is soft
  (checked between single-connection poll attempts); the post-flash
  profile check is advisory and never alters exit codes; unknown
  explicit MACs abort the run before any device is touched.
