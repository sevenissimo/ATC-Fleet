# AGENTS.md — working conventions for this repository

## Documentation audiences

- `README.md` is for end users managing a sensor fleet (not
  necessarily developers): keep it task-oriented and safe to follow
  without reading code.
- Development setup/internals go in `CONTRIBUTING.md`; agent/owner
  conventions, fleet facts, and protocol traps belong here in
  `AGENTS.md`, not in the README.

## Language

- Everything committed to this public repository (code comments, README,
  docs) is in English.
- Conversation with the owner may be in Italian; repository text never is.

## Sensor naming (always use this form)

Refer to sensors by the **last three octets** of their MAC, matching both
the physical labels on the devices and their BLE names `ATC_XXXXXX`.
Example (placeholder): `AA:BB:CC:DD:EE:FF` → `DD:EE:FF` (`ATC_DDEEFF`).

Do not use the full MAC or the last two octets in prose, docs, or logs
unless a command line explicitly needs the full address. Tracked files
must never contain real MAC addresses or their suffixes — use placeholders
such as `AA:BB:CC:DD:EE:FF` in examples, fixtures and docs. Real device
identifiers live only in the owner's local, gitignored inventory.

## Secrets and privacy (hard rules)

- This repository is public. Never commit secrets or reserved information:
  no real bindkeys/tokens, no real inventory (`inventory/*` is gitignored
  except `*.example.yaml`), no home-network details.
- Never print a bindkey or token in chat, logs, or CLI output. Report only
  its state: `match` / `differ` / `missing` / `set` / `zero`.
- Bindkeys are extracted **from the devices** on first capture into the
  local `secrets.yaml` (mode 0600) inside the XDG inventory directory
  (`~/.config/atc-fleet/inventory/`), which is outside the repository.
  That is the source of truth. Receiver-side copies (e.g. Home Assistant,
  where only hashes or stale values may be available) are only a local
  cross-check by the owner; stale keys are never trusted.
- An all-zero bindkey readback means "unset" (the device lost it), never a
  usable key; the tool rejects it.

## Fleet facts

- Five sensors, all LYWSD03MMC-class, powered by rechargeable LIR2032
  cells. Reported battery %/voltage swing wildly (≈2.5–4.7 V) and must
  **never** be used as a health criterion.
- Known defect: when cell voltage collapses (e.g. during battery swaps /
  charging), a sensor can reset to factory defaults and lose/replace its
  bindkey. `check` must surface this as drift + bindkey mismatch; recovery
  is re-applying the profile and the salvaged bindkey from `secrets.yaml`.
- Power settings rationale lives in `docs/power-and-settings-guide.md`.
  Production profile: BTHome encrypted, advertising 5 s, measurement
  every 60 s, flash history every 30 min, TX ≈0 dBm (except one sensor
  whose captured working config uses −1.42 dBm).
- One fleet sensor advertises strongly and is connectable via a different
  host/adapter (Home Assistant), but GATT connection from the main host
  times out at the LE layer — suspected coded-PHY/Long-Range advertising.
  A short button press opens a BLE 4.2 connect window on pvvx firmware;
  a >20 s press resets settings to defaults (avoid, it also loses the
  configuration). Battery power-cycle resets Long Range mode.

## Protocol traps (learned the hard way)

- The `0x55` **set** payload is cmd + `cfg` struct starting at `flg` —
  **no version byte**. The version byte exists only in the get reply.
  Including it shifts every field by one byte and corrupts the device
  configuration (caught by verify re-read during hardware testing).
- Write the bindkey (`0x18`) **before** flipping `adv_crypto` in `0x55`,
  so an interrupted session never leaves a sensor beaconing encrypted
  with the old key.
- Connections to these devices are intermittent: scan first, expect
  timeouts, retry. Advertising intervals above ~3 s make GATT access
  flaky on some centrals.
