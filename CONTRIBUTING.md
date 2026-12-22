# Contributing / development

`README.md` is written for end users managing a sensor fleet.
Development setup, repository layout, and internal procedures live
here; agent/owner working conventions live in `AGENTS.md`.

## Setup and tests

```bash
uv venv .venv
uv pip install -e ".[dev]"
.venv/bin/python -m pytest -q
```

The test suite (200+ tests) is fully offline and hardware-free:
BLE transports are scripted fakes (`tests/fake_transport.py`) and
reply fixtures are captured vectors with placeholder MACs
(`tests/fixtures/`). Never add tests that need network or hardware;
hardware verification is done manually and logged, redacted, in
`docs/verification-2026-12-21.md`.

## Repository layout

| Path | Role |
|---|---|
| `atc_fleet/cli.py` | argparse CLI, command handlers, exit-code mapping |
| `atc_fleet/client.py` | `BleakTransport` + `DeviceClient` (requests, staged Mi-key reader, memo/listen streaming) |
| `atc_fleet/codec.py`, `commands.py` | command payload codecs + registry |
| `atc_fleet/engine.py` | check/apply engine, section gating, firmware-warning helper |
| `atc_fleet/inventory.py` | YAML inventory + guarded `secrets.yaml` writes (mode 0600) |
| `atc_fleet/config.py` | XDG config (`~/.config/atc-fleet/config.toml`) |
| `atc_fleet/version_check.py` | advisory latest-firmware lookup with disk cache |
| `atc_fleet/update.py` | Phase D OTA orchestration (targets, retries, verification) |
| `atc_fleet/_vendor/ble_ota.py` | vendored upstream OTA flasher (see its header) |
| `inventory/*.example.yaml` | tracked placeholder templates only |
| `docs/superpowers/specs/`, `plans/` | per-phase design docs and implementation plans |
| `docs/power-and-settings-guide.md` | settings rationale referenced by the README |

## Conventions

See `AGENTS.md` — it is normative for everything committed here:

- All tracked text in English.
- Sensors named by last three MAC octets in prose; placeholders
  (`AA:BB:CC:DD:EE:FF`) in examples/fixtures. No real MAC suffixes,
  bindkeys, tokens, or home-network details in tracked files or git
  history (scan before pushing: `git log -p | grep <suffix-pattern>`).
- Secrets never printed; report only `match`/`differ`/`missing`/
  `set`/`zero`. Device-extracted bindkeys in local `secrets.yaml`
  are the source of truth.
- Protocol traps in `AGENTS.md` (the `0x55` set payload carries no
  version byte; bindkey is written before flipping `adv_crypto`) are
  load-bearing — do not "fix" codecs against them without hardware
  evidence.

## Syncing the vendored `ble_ota.py`

Follow the procedure in the header of `atc_fleet/_vendor/ble_ota.py`:
re-copy upstream `utils/ble_ota.py`, re-apply the numbered local
patches, update the snapshot commit/date, and run
`tests/test_vendor_ble_ota.py`. The OTA wire protocol must stay
byte-identical to upstream unless a patch is documented in the
header.

## Documentation audiences

- `README.md` — end users: fleet tasks, warnings, troubleshooting.
  No protocol internals beyond what users must know to act safely.
- `CONTRIBUTING.md` (this file) — developers: setup, layout, syncs.
- `AGENTS.md` — coding agents and the owner: conventions, fleet
  facts, protocol traps.
- `docs/superpowers/` — phase specs/plans: design history, not
  user documentation.
