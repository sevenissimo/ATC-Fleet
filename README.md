# atc-fleet

Manage a small fleet of Bluetooth temperature/humidity sensors from one
Linux computer: describe the settings you want once, then check what
actually differs on each sensor and apply corrections whenever needed —
and update sensor firmware when a new release appears.

`atc-fleet` is built for [Xiaomi LYWSD03MMC](https://www.mi.com/global/product/xiaomi-mi-temperature-and-humidity-monitor-2/)
sensors (and compatible models) running the
[pvvx ATC_MiThermometer](https://github.com/pvvx/ATC_MiThermometer)
custom firmware. You write the desired configuration in plain YAML
files on your computer; the tool talks to each sensor over Bluetooth
to compare (`check`, read-only) and to write only what differs
(`apply`, verified by reading back). It also reports firmware
versions and flashes official pvvx firmware updates (`update`).

> `atc-fleet` configures your sensors; it does not replace your
> home-automation hub. Sensors keep broadcasting measurements
> regardless — this tool is for setting them up and keeping them
> consistent.

## Quick start

You need: a Linux host with a Bluetooth adapter, your sensors nearby
(within radio range during setup), and [uv](https://docs.astral.sh/uv/)
to install the tool.

**1. Install**

```bash
git clone https://github.com/sevenissimo/ATC-Fleet.git
cd ATC-Fleet
uv tool install .
atc-fleet --help
```

**2. Find your sensors**

```bash
atc-fleet discover
```

This lists reachable sensors by name (`ATC_XXXXXX`) and signal strength.

**3. Capture a reference sensor**

Pick one sensor you have already configured to your liking (or a fresh
one with factory settings), bring it close to the computer, and
capture it:

```bash
atc-fleet capture --mac AA:BB:CC:DD:EE:FF   # full MAC of the reference sensor
```

This creates your fleet inventory in `~/.config/atc-fleet/inventory/`
(`common.yaml` with the captured settings, plus a per-sensor file)
and saves the sensor's encryption bindkey into a private local
`secrets.yaml` (see [Your files](#your-files-config-and-privacy)).

**4. Describe what you want**

Open `~/.config/atc-fleet/inventory/common.yaml` and adjust the values
to your fleet's desired state: advertising interval, measurement
period, display options, comfort temperature range, radio power, and
so on. The shipped `inventory/common.example.yaml` in this repository
is a balanced starting profile with comments explaining each setting;
see `docs/power-and-settings-guide.md` for the full rationale,
especially around battery life.

**5. Check, then apply**

```bash
atc-fleet check    # what would change? (read-only)
atc-fleet apply    # write only the differences, then verify by re-reading
atc-fleet check    # apply succeeded when everything reports "converged"
```

**6. Keep firmware current**

```bash
atc-fleet update --check                  # installed firmware everywhere
atc-fleet update --yes AA:BB:CC:DD:EE:FF  # flash the latest release to one sensor
```

See [Updating firmware](#updating-firmware) for details and caveats.

## Everyday use: keeping the fleet in sync

The daily loop is `check` → fix drift with `apply`:

- `atc-fleet check` connects to each sensor, reads its current
  settings, and reports `converged` (everything matches your files)
  or `drift` (lists exactly which settings differ). It never writes.
- `atc-fleet apply` writes only the differing settings and reads them
  back to confirm. If a settings write drops the Bluetooth session,
  it reconnects and re-reads automatically.

Exit codes are made for scripting and cron jobs:

| Code | Meaning |
|---|---|
| 0 | Everything checked converged / applied successfully |
| 1 | Drift detected, verification failed, or an update failed |
| 2 | A sensor was unreachable, or a configuration problem |

Both commands accept zero or more full MAC addresses to limit the run
to specific sensors (`atc-fleet check AA:BB:CC:DD:EE:FF`); with none,
the whole inventory is processed. Settings you do not declare in your
files are never touched — undeclared values always stay as the sensor
has them.

Options worth knowing:

- `apply --set-time` also sends your computer's UTC time to the
  sensors (their clocks drift slowly otherwise).
- `--allow-sensor-writes` permits applying custom temperature/humidity
  calibration coefficients (`sensor:` section) after a safety check;
  without it, calibration sections are reported but not written.
- `--inventory DIR` uses a different inventory directory than the
  default (see [Your files](#your-files-config-and-privacy)).

### Reading guidance in the output

Away from the terse status lines, pay attention to warnings: for
example, enabling encrypted beacons (`adv_crypto`) warns that your
receiver must receive the bindkey at the same time, and a firmware
banner may tell you a sensor runs older firmware than the latest
release (opt out with `--no-version-check` or
`ATC_FLEET_NO_VERSION_CHECK=1`; force it with `--version-check`).

## Updating firmware

`atc-fleet update` flashes the latest official pvvx **BLE** firmware,
selected automatically for each sensor's hardware revision, and
restricted to the sensor class this tool can configure afterwards.

```bash
atc-fleet update --check                  # report installed versions (read-only)
atc-fleet update --yes                    # update every outdated sensor in the fleet
atc-fleet update --yes AA:BB:CC:DD:EE:FF  # one sensor
atc-fleet update --yes --force <MAC>      # reflash even if already current
```

Flashing always requires `--yes`. After a sensor flashes and reboots,
the tool reconnects, verifies the new firmware version, and reports
whether the declarative profile still matches.

> ⚠️ A large firmware jump resets the sensor to factory defaults —
> settings *and* encryption bindkey. That is expected: run
> `atc-fleet apply` afterwards and the profile (including the salvaged
> bindkey from your `secrets.yaml`) is restored.

Exit codes: 0 = all sensors checked/flashed/verified; 1 = at least
one sensor failed, is unsupported, or could not be verified;
2 = usage error (nothing was touched — for example a mistyped MAC).

Deliberately **not** handled here: custom or local firmware images,
activation from stock Xiaomi firmware, and large/Zigbee images
(ExtOTA). For those, use upstream
[`ble_ota.py`](https://github.com/pvvx/ATC_MiThermometer/blob/master/utils/ble_ota.py)
or the pvvx web flasher directly.

## Looking at your sensors' data

- `atc-fleet info --mac <MAC>` — hardware/firmware details, internal
  addresses, sensor and flash IDs, I²C scan. Add `--json` for scripts.
- `atc-fleet memo --mac <MAC> --count 100` — download the sensor's
  stored measurement history (CSV by default; `--json` or `--out FILE`
  for files).
- `atc-fleet listen --mac <MAC> --seconds 60` — stream live
  measurements for a bounded time (`--jsonl` for machine-readable
  output).
- `atc-fleet dump --mac <MAC>` — raw settings replies, secrets masked.
  Useful when asking for help — but note it contains full MAC
  addresses, so redact before posting publicly.

## Special operations

These commands are **not** part of everyday `check`/`apply`. Most
writes require an explicit `--yes`. Read the warnings before using
them.

- `mac` — read, change, or clean the sensor's Bluetooth MAC address.
  Changing it can make the sensor hard to find afterwards, and
  `atc-fleet` does **not** update your inventory files for you; a
  post-write scan reports the new address so you can update them by
  hand.
- `mi-keys` — inspect (masked), write, erase, or restore the sensor's
  Xiaomi binding keys. Confirmation is by masked readback; key
  material is never printed.
- `defaults --yes` — reset the sensor's settings to factory defaults.
- `memo-clear --yes` — erase the stored measurement history.
- `sensor-default --yes` — reset temperature/humidity calibration
  coefficients to firmware defaults (only if you had customised them).
- `reboot` — flag the sensor to reboot the next time it disconnects.
- `lr-reset` — undo stuck Long Range / BT5 PHY radio settings;
  re-applying your profile afterwards restores normal settings.
- `ext-data` / `trg-out` — controls for external LCD/trigger hardware
  on supported models; niche features, see `--help`.
- `pin` — ⚠️ **simulated only.** This command records a PIN code
  locally in your `secrets.yaml`; it never contacts or changes any
  sensor, and `atc-fleet` never sets a real device PIN. (On this
  firmware family a forgotten real PIN can only be recovered with
  hardware programming tools.)

## Your files, config, and privacy

Everything `atc-fleet` needs lives outside this repository, by
default in `~/.config/atc-fleet/`:

```
~/.config/atc-fleet/inventory/
  common.yaml               # fleet-wide desired settings (you edit this)
  <MAC-without-colons>.yaml # per-sensor overrides extending common.yaml
  secrets.yaml              # per-sensor bindkeys — private, never share
```

Optional defaults can be set once in `~/.config/atc-fleet/config.toml`:

```toml
inventory = "/path/to/your/inventory"
no_version_check = false
debug = false
```

Precedence: command-line flag > environment variable > config file >
built-in default. The tracked repository tree only contains
placeholder templates (`inventory/common.example.yaml`,
`inventory/secrets.example.yaml`) — never commit real inventory
files, and never commit `secrets.yaml`.

About bindkeys: on first `capture`, the bindkey is extracted **from
the device** into your local `secrets.yaml` (created with restrictive
`600` permissions) — the sensor itself is the source of truth. If you
also run a receiver such as Home Assistant, compare its copy locally
before trusting it; stale receiver-side keys cannot be recovered and
are never trusted over the extracted one. `atc-fleet` never prints
bindkeys or tokens — reports only say `match`, `differ`, or `missing`.

### Naming sensors

In conversation and docs, sensors are referred to by the **last three
octets** of their MAC, matching the labels printing them and their
BLE names — e.g. `DD:EE:FF` (`ATC_DDEEFF`, placeholder). On the
command line, most commands need the full MAC address.

## Encrypted beacons and Home Assistant

The recommended profile uses BTHome v2 with encrypted beacons
(`adv_crypto: true`): any receiver (Home Assistant or other) then
needs each sensor's bindkey from your local `secrets.yaml`, at the
same time you apply the setting — otherwise it stops decoding that
sensor. If a sensor later shows `bindkey: differ` in `check`, it has
lost or replaced its key (see Troubleshooting); `apply` restores the
salvaged key.

## Troubleshooting

**A sensor is unreachable.** Bluetooth connections to these sensors
are intermittent by nature — they advertise only periodically and are
connectable only part of the time. The tool retries internally;
additionally: move the sensor closer, run `discover` first to confirm
it is heard, and retry. A short button press on the sensor opens a
connectable window on pvvx firmware. (Avoid long presses: holding
the button for over ~20 seconds resets the sensor to defaults.)

**Everything drifted after a battery swap or charging.** When a
cell's voltage collapses (during swaps/charging), a sensor can reset
to factory defaults and lose its bindkey. `check` shows this as drift
plus `bindkey: differ`; running `apply` restores both the profile and
the bindkey salvaged in your `secrets.yaml`. If no salvaged copy
exists, treat the sensor as new: capture it again (back up your
inventory folder first) and give your receiver the newly captured
key.

**Battery percentage jumps around wildly.** On rechargeable LIR2032
cells the reported percentage/voltage swings (roughly 2.5–4.7 V) and
is not a reliable health indicator — do not judge a sensor by it.
Judge it by whether it reports data and passes `check`.

**The firmware banner keeps appearing.** Interactive runs may check
GitHub for the latest pvvx release (cached 24 h in
`~/.cache/atc-fleet/`). Opt out with `--no-version-check` or
`ATC_FLEET_NO_VERSION_CHECK=1`; failures to fetch are always silent
and never break a run.

## Safety summary

- `check` and `update --check` never write anything.
- `apply` writes only settings that differ from your files, then
  verifies by re-reading.
- Firmware flashing and the special operations above require
  explicit confirmation (`--yes`), per run.
- Bindkeys and tokens are never printed; `secrets.yaml` is created
  with `600` permissions and must stay private.
- This repository is public: keep real inventory files, MAC
  addresses, and home-network details out of anything you commit.

## Development

Setting up a development environment, running the test suite, and
repository internals live in [CONTRIBUTING.md](CONTRIBUTING.md).
