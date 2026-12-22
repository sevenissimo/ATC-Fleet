# atc-fleet

Declarative fleet configuration for BLE temperature/humidity sensors running
the [pvvx ATC_MiThermometer](https://github.com/pvvx/ATC_MiThermometer)
firmware, from Linux with `bleak`. This tool configures devices; for OTA
firmware updates use upstream `utils/ble_ota.py` (roadmap: see
`docs/superpowers/specs/`).

## Install

Recommended (isolated tool environment, binary on PATH):

```bash
uv tool install .
atc-fleet --help
```

Alternative with a classic venv (also used for development):

```bash
uv venv .venv
uv pip install -e ".[dev]"
.venv/bin/atc-fleet --help
```

## Persistent configuration

Optional defaults live in `$XDG_CONFIG_HOME/atc-fleet/config.toml`
(default `~/.config/atc-fleet/config.toml`):

```toml
inventory = "/path/to/your/inventory"
no_version_check = false
debug = false
```

Precedence: CLI flag > environment variable > config file > built-in
default. Without any of these, the fleet inventory is expected at
`$XDG_CONFIG_HOME/atc-fleet/inventory/` (default
`~/.config/atc-fleet/inventory/`) — real fleet files therefore live
outside the repository; the repo-root `inventory/` directory only
holds the tracked `*.example.yaml` templates. The firmware-version
cache stays in the XDG cache directory (`~/.cache/atc-fleet/`).

## Inventory (local only — never commit)

The tracked tree ships placeholders only (`inventory/common.example.yaml`,
`inventory/secrets.example.yaml`). Your real inventory lives outside the
repository in the XDG inventory directory
(`~/.config/atc-fleet/inventory/` by default):

```
~/.config/atc-fleet/inventory/
  common.yaml          # fleet-wide desired state
  <MAC without colons>.yaml   # per device: extends common.yaml + overrides
  secrets.yaml         # per-device bindkeys (chmod 600, NEVER commit)
```

Start from a reference device instead of typing values:

```bash
atc-fleet capture --mac AA:BB:CC:DD:EE:FF   # writes common.yaml + device stub
```

Bindkey rule: on first capture the bindkey is extracted **from the device**
(default; `--no-capture-secrets` to skip) into the local `secrets.yaml` —
the device is the source of truth. Cross-check the extracted value against
whatever your receiver (e.g. Home Assistant) holds locally before trusting
it: stale or hashed receiver-side copies cannot be recovered, and a device
that has "lost" its encoding will show up in `check` as `adv_crypto` drift
and/or a bindkey mismatch — treat it as unprovisioned and re-apply.

`secrets.yaml` holds, per MAC, `bthome_bindkey` (32 hex chars) and,
for Xiaomi-enabled devices only, `xiaomi_token` (24) + `xiaomi_bindkey` (32).

## Usage

## Sensor naming

Sensors are referred to by the last three MAC octets, matching their BLE
names (`ATC_XXXXXX`) and the physical labels on the devices — e.g.
`DD:EE:FF` (`ATC_DDEEFF`, placeholder). Real device suffixes are kept in
the owner's local, gitignored inventory only. See
`docs/power-and-settings-guide.md` for power/settings rationale.

```bash
atc-fleet discover                       # reachable sensors + RSSI
atc-fleet check                          # read-only diff vs inventory (exit 1 = drift, 2 = unreachable/config error)
atc-fleet apply [MAC ...]                # write only drift, re-read, verify
atc-fleet apply --set-time               # also send host UTC time (0x23)
atc-fleet dump --mac AA:BB:CC:DD:EE:FF   # raw replies, secrets masked
atc-fleet update --check                 # report installed firmware per sensor (read-only)
atc-fleet update AA:BB:CC:DD:EE:FF --yes # flash latest pvvx BLE firmware to one sensor
```

`check`/`apply` accept zero or more MACs (default: whole inventory).
Undeclared fields are never touched: desired state overlays a fresh live
read, and unmodeled bytes are preserved.

## Firmware freshness banner

Interactive `check`/`apply`/`capture`/`dump` runs may fetch upstream
`firmware.json` from GitHub (cached 24 h in `~/.cache/atc-fleet/`) and warn
on stderr when a device runs older firmware than the latest release.
Opt out with `--no-version-check` or `ATC_FLEET_NO_VERSION_CHECK=1`;
force the banner with `--version-check`. Fetch failures are silent.

## Firmware updates

`atc-fleet update` flashes the latest official pvvx **BLE** firmware,
selected automatically by hardware id and restricted to the
LYWSD03MMC class this tool configures. It is a thin fleet wrapper over
a vendored, pinned snapshot of upstream `utils/ble_ota.py` (MIT;
provenance in `atc_fleet/_vendor/ble_ota.py`, snapshot commit
`d1ec3a1`). `--check` is read-only; flashing requires `--yes`;
`--force` reflashes even when already current. After flashing, the
tool verifies the reported firmware version and prints (but never
applies) the declarative profile state. Exit codes: 0 ok,
1 any device failed/unsupported/unverified, 2 usage/precondition
error (nothing is touched).

Expect a large firmware jump to reset the device to factory defaults
— profile and bindkey included. The salvaged bindkey in your local
`secrets.yaml` restores convergence with a plain `atc-fleet apply`
afterwards.

Deliberately **not** handled here: custom/local firmware images,
stock Xiaomi activation, and ExtOTA/Zigbee images. For those, use
upstream `ble_ota.py` or the pvvx web flasher directly.

## Encrypted beacons

The fleet target is BTHome v2 with encrypted beacons (`adv_crypto: true`).
When you apply that to a device, Home Assistant (or any BTHome receiver)
must be given the same per-device bindkey from your local `secrets.yaml`
at the same time, or it will stop decoding that sensor. Bindkeys are never
printed by this tool.

## Development

```bash
uv venv .venv
uv pip install -e ".[dev]"
.venv/bin/python -m pytest -q
```

## Security notes

- Never commit `inventory/secrets.yaml`, real inventory files, or any
  MAC/name identifying your home setup; this repository is public.
- `check` never writes. `apply` writes only differing settings and then
  verifies by re-reading; if a radio-parameter write drops the BLE
  session, it reconnects and re-reads.
