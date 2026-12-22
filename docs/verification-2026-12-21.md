# Hardware verification log (2026-12-21) — REDACTED public copy

Real MACs, device names and inventory values live only in the owner's
local, gitignored inventory. This log uses placeholders:
device A = `AA:BB:CC:DD:EE:FF`, others `...EE:01/02/...`.

## Automated tests

- Full suite: 56 passed (`pytest -q`), including codec vectors captured
  read-only from device A during design.

## Read-only verification (device A)

- `discover`: device A visible (~-63 dBm at 3 m; improves when moved closer).
- `capture` from device A into the local inventory: OK (after adding
  connect retries — BlueZ connects to these devices time out intermittently).
- `check` against the captured inventory: **converged**, exit 0, no writes.

## Trial apply incident (device A) — root cause and fix

- A one-field trial change (`memo_averaging`) was applied and the
  re-read showed many unrelated fields changed ("verify-failed").
- Root cause (confirmed against firmware `cmd_parser.c`:
  `memcpy(&cfg, &req->dat[1], len)`): our `0x55` *set* payload included
  the version byte that only the *get* reply carries, shifting every
  field by one byte. The device stored the shifted struct.
- Fix: set payload is now cmd + struct starting at `flg` (no version
  byte); regression tests pin the exact byte layout. 54 tests pass.
- Recovery: the original captured config was re-sent in the correct
  format. **Restore verified**: a later readback shows the original
  values exactly (fw 5.9, hw id 4, BTHome, advertising 2.5 s, measure x4,
  TX vant/+0.04 dBm, bindkey present). Early post-restore GATT sessions
  returned `Unlikely Error`/disconnects; sessions stabilised once the
  devices were physically moved next to the adapter.

## Battery note

The fleet runs on LIR2032 rechargeable cells whose voltage swings
wildly (reported ~2.5–4.7 V); the firmware's battery % derived from
that voltage is therefore **not** used as a device-health criterion
anywhere in this tool or in verification.

## Multi-device verification (later same day, devices moved close)

- Three further sensors are advertising; read-only `read_state` succeeded
  on two of them. Captured into the owner's local inventory (bindkeys
  extracted from the devices, matched on re-check):
  - device B: fw 5.1, hw B1.4, BTHome encrypted already on, adv 5 s,
  - device C: BTHome encrypted already on, adv 10 s, different TX power,
  - device A: re-captured after restore, bindkey extracted.
  Each device checked against its own captured inventory: **converged**
  (including bindkey `match`), exit 0, no writes performed.
- One advertising sensor consistently refuses GATT connection
  (`connect failed after retries`) while its beacon is strong. Hypothesis:
  LE Long Range/coded-PHY advertising is enabled on it (per upstream
  docs a battery power-cycle resets Long Range to plain BLE 4.2
  connectable). Owner action: power-cycle that unit, then retry capture.
- 4 of 5 sensors powered during verification; 1 unpowered by the owner.

## Fleet apply (production profile) — completed

- All five sensors powered and captured (bindkeys extracted from the
  devices into the owner's local `secrets.yaml`).
- Fleet `apply` of the production profile (BTHome encrypted,
  advertising 5 s, measurement 60 s, flash history 30 min, TX ≈0 dBm
  except one sensor kept at −1.42 dBm): **all five applied**, each
  verified by re-read.
- One sensor (the coded-PHY/BT5 one) lost/replaced its bindkey after
  the apply (known low-voltage defect); a background retry performed a
  targeted re-apply of the salvaged bindkey and reached convergence.
- Final fleet `check`: **5/5 converged**, bindkey match on all five,
  exit 0.
- Desk comparison with all sensors side by side: temperatures within a
  narrow band (two sensors read on average +0.05…+0.1 °C vs. the group,
  inside SHT sensor tolerance — no calibration applied). RSSI varies
  −60…−72 dBm even for a stationary sensor. Battery voltages span the
  LIR2032 range; per the operating rule they are not used as a health
  criterion (one cell at ~2.7 V is near discharge and flagged for the
  owner's attention only).

## Phase A smoke (firmware freshness banner)

- On the fw 5.1 sensor: `check --version-check` printed
  `warning: firmware 5.1 < latest 5.9 …` on stderr, exit 0, device
  converged. A plain piped `check` printed no banner (stderr empty),
  same exit code.
- The 24 h cache file was created outside the repository with the
  latest release version fetched from upstream `firmware.json`.

## Phase B hardware verification

- `info` read-only pass works on the fleet (devinfo, internal I2C
  addresses, sensor/flash IDs, I2C scan).
- Sensor precondition (0x25): captured coefficients on all five sensors
  match the firmware defaults exactly for their detected sensor types
  (SHT4x: temp_k 17500, humi_k 12500, temp_z -4500, humi_z -600;
  SHTC3: 17500/10000/-4500/0). Declarative sensor writes are therefore
  allowed behind `--allow-sensor-writes`.
- Read-only TRG/clock/TrSc reads, a short live-listen and a short memo
  download all succeeded on the test sensor. Memo timestamps follow
  the device clock (never re-set recently, so their epoch origin is
  arbitrary; relative deltas are consistent — CSV conversion is
  faithful to device time).
- One-device reversible write trials (sensor zero offset −0.1 °C,
  clock delta, TRG threshold): each applied, verified converged on
  re-read, then restored to the previous value.

## Phase C hardware verification

- `mac` get succeeded on all five sensors.
- `mi-keys --show` (masked output only) completed on all five after a
  burst-frame loss bug in the multi-queue reader was found and fixed
  (unified notification queue; regression test pins burst delivery).
  All five carry a token+bindkey block from their original binding;
  no secret values are recorded here.
- `pin` simulation smoke on the owner-designated test sensor
  (identified only in-session, never in tracked docs) against a
  scratch inventory: double entry accepted, `pin_code` saved locally,
  no BLE connection attempted.
- `lr-reset` was not issued during verification: the previously
  coded-PHY-stuck sensor already runs with BT5 PHY off after the
  fleet apply, so the operation would be a no-op write; its
  reversibility paths (re-apply, `0xDD 0x01`, defaults, manual phone
  app per upstream README) are documented in the Phase C design.
## Phase D hardware verification (OTA)

- Trial sensor: the one fleet unit still on firmware 5.1 (identified
  only in-session, never in tracked docs). `update --check` reported
  hardware id in the LYWSD03MMC class and installed V5.1, exit 0.
- `update --yes` flashed the latest pvvx BLE release (V5.9): full
  transfer, device rebooted, post-flash version verification passed,
  exit 0. The new firmware came up at factory defaults (profile
  drift, bindkey replaced) — expected across a large firmware jump.
- A plain `apply` then reconverged the sensor using the salvaged
  bindkey from the local `secrets.yaml`: `applied`, bindkey match,
  follow-up `check` converged, exit 0.
- Fleet-wide `update --check`: all five sensors report V5.9, exit 0.

- [ ] Bindkeys are extracted from the devices on first capture (source of
      truth; an all-zero readback counts as "unset" and is rejected, never
      written). The owner cross-checks extracted values locally against
      Home Assistant's copies (only hashed/stale copies available there —
      plaintext cannot be recovered from HA, and stale keys are not
      trusted). A device that lost its encoding/bindkey must surface in
      `check` as `adv_crypto` drift and/or secret mismatch and be treated
      as unprovisioned. Owner keeps real keys only in local
      `inventory/secrets.yaml` (chmod 600, never committed) and updates
      Home Assistant BTHome receivers when encrypted beacons are first
      applied fleet-wide.
