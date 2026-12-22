# Power consumption and settings guide (pvvx firmware)

How the `0x55` device-config fields interact, which combinations are
recommended, and which to avoid — with primary sources. This guide is the
reference for the fleet's shared `common.yaml`; per-device overrides should
stay limited to name, RF TX power (range) and bindkey.

## The three periods that actually matter

The webapp exposes raw multipliers; the physical periods are products:

```
measurement period  = advertising_interval × measure_interval
memo (flash) period = measurement period × memo_averaging
advertising events  = 86400 / advertising_interval_s   per day
```

Firmware defaults (LYWSD03MMC, `src/app.c`): advertising 2.5 s,
measure ×4 → measurement every 10 s, memo averaging 180 → one flash
record every 30 min. Note how the defaults keep the memo period at
1800 s by construction: if you change advertising/measure intervals,
recompute `memo_averaging` from the *period* you want, not the count.

Firmware clamps to be aware of (`test_config()` in `src/app.c`):

- `measure_interval` minimum 2, and measurement period is capped at
  250 s (higher multipliers are silently reduced).
- `advertising_interval` maximum 160 × 62.5 ms = 10 s.
- `event_adv_cnt` minimum 6 (smaller values are forced to 6).
- `connect_latency` is capped at the default (1000 ms) when the battery
  voltage is low, whatever you configured.

## Measured anchors (upstream)

- Default settings (adv 2.5 s, measure 10 s, TX +3.1 dBm, LCD refresh
  2.45 s incl. battery/clock pages, memo every 60 s in that test):
  **14.8 µA advertising mode**, 12.99 µA connected
  ([CustPower.html](https://pvvx.github.io/ATC_MiThermometer/CustPower.html),
  firmware v2.1). Reading all 19632 memo blocks over BLE draws
  **3.89 mA** sustained — frequent memo reads are a battery cost.
- pvvx's own optimisation experiment (issue #23): advertising 10 s,
  measure 100 s, TX 0 dBm, no battery page on LCD → **−53.2 %**
  consumption vs. defaults.
- Battery *measurement* itself: ≤200 µs at 4 mA every 10 s ≈ 80 nA
  average. LCD refresh: <1 ms at 4 mA; at a 2.45 s refresh cadence
  ≈ 1.6 µA worst case (issue #23). Display pages/clock/battery are
  energetically almost free on LCD models — with one exception below.
- "Sensor in Low Power mode" (`lp_measures`): about **4 %** consumption
  reduction, at the cost of less accurate temperature/humidity readings
  (issue #23). The firmware *default* is `lp_measures = true`.

## Why some "conservative" settings backfire

1. **Long advertising interval (5–10 s) hurts connectability, not
   battery.** Consumption goes *down* (measured −53 % at 10 s/100 s),
   but pvvx warns that above ~3 s not all devices can connect
   (old Bluetooth hardware, Apple stacks, some drivers, issue #23), and
   the 2.5 s default is already "on the verge of compatibility".
   In a noisy RF environment ~8 % of beacons are lost to collisions, so
   at 10 s each loss is a 10 s hole in Home Assistant; ESP32-based
   BLE proxies miss far more (issues #23, #596). For a fleet you must
   *configure over GATT*, long intervals also make every config session
   slow and flaky. This, not consumption, is the reason not to blindly
   set 10 s.
2. **Raising TX power above +3 dBm (VBAT codes) can increase average
   consumption** on a coin cell: the TX pulse sags the cell voltage
   (CR2032 pulse capability is the dominant limit on LYWSD03MMC —
   effective capacity varies >3× by cell brand/age/temperature,
   issue #596). The device can brown-out/reset during transmission and
   re-advertise, spending *more* energy for *less* delivered data.
   Upstream explicitly warns +3…+10 dBm "requires a more powerful
   power supply". Conversely, lowering TX power saves very little
   (issue #23: "very little dependence") — TX energy is dominated by
   radio/MCU start-up per event, not the final dBm.
3. **LE Long Range / BT5 PHY multiplies airtime.** Coded PHY (S=8)
   stretches every packet ~8×; pvvx reports 2–3× consumption for a
   Long-Range device (issue #596). It also breaks plain BLE 4.2
   centrals. On one of our sensors, advertising with BT5 PHY enabled
   correlates with GATT connections consistently failing while legacy
   devices connect fine (upstream note: removing/inserting the battery
   resets Long Range to BLE 4.2 connectable mode).
4. **`lp_measures` trades accuracy for ~4 %.** A "battery saver" that
   costs measurement quality for almost nothing. Also note the LCD
   exception: `screen_off` can double battery life *on models whose
   LCD controller supports sleep* (B1.9; on B2.0 "several times",
   issue #596) — on B1.4/B1.5/B1.6 the controller has no sleep command
   and the gain is absent (upstream README hardware table). Blindly
   enabling screen-off fleet-wide is a no-op at best.
5. **Short intervals compound.** Advertising 62.5 ms with
   `measure_interval = 2` means a sensor measurement every 125 ms —
   the sensor/MCU never sleep. The multiplier fields must always be
   converted to periods before judging them.
6. **`connect_latency = 0`** derives the connection interval from the
   advertising interval (down to 20 ms): while connected, the radio
   wakes constantly. With the default 1000 ms latency the peripheral
   skips most connection events. Frequent long connections (memo
   downloads, ESPHome proxies holding connections) cost far more than
   any advertising setting.

## Recommended fleet profile (balanced)

Aligned to the firmware defaults' intent, halving radio events vs.
default while staying connectable, encrypted BTHome, accuracy first:

| Field | Value | Why |
|---|---|---|
| `advertising_type` | `bthome` | Native HA BTHome support |
| `adv_crypto` | `true` | Encrypted beacons; per-device bindkey from the device into local `secrets.yaml`. AES cost is negligible next to radio start-up |
| `adv_flags` | `true` | LE discoverable flags; negligible airtime, better compatibility |
| `bt5phy`, `longrange` | `false`, `false` | Avoid coded-PHY airtime (2–3×) and connect failures |
| `advertising_interval_ms` | `5000` | Half the radio events of default; devices at 5 s connect reliably here. Drop to 2500 if a central struggles |
| `measure_interval` | `4` | Measurement every 20 s — ample for room climate, sensor mostly asleep |
| `memo_averaging` | `90` | Keeps the 30 min flash-record cadence at the new measurement period (1800 s). Use `0` only if flash history is unwanted |
| `rf_tx_power` | `vant`, +0.04 dBm | Firmware default code; lowering/raising dBm changes consumption little, >+3 dBm risks brown-out on coin/LIR2032 cells |
| `connect_latency_ms` | `1000` | Default cap; big savings during any long connection |
| `lp_measures` | `false` | Full accuracy; the low-power sensor mode saves only ~4 % |
| `lcd_min_step_s` | `12.75` | Max refresh interval; cost is tiny either way, free win |
| `adv_interval_delay` | `10` | Pseudo-random jitter de-synchronises fleet collisions; negligible energy |
| `event_adv_cnt` | `6` | Firmware minimum; only affects trigger/reed events |
| `tx_measures` | `false` | No notify flood when a central connects; measurements still go out in beacons |
| `screen_off` | per-device only | Enable only on HW whose LCD supports sleep (B1.9-class); see hardware table in upstream README |

`inventory/common.example.yaml` mirrors this profile.

### Max-battery profile (when update latency is acceptable)

Advertising 10000 ms, measure ×10 (100 s), TX vant/+0.04 dBm,
`memo_averaging` 18 (still 30 min), everything else as above.
Measured by upstream at −53 % vs. defaults (issue #23). Accept the
trade-offs: slower/flakier GATT config sessions on some centrals,
10 s+ data gaps in HA whenever a beacon collides, and ~100 s sensor
granularity.

### Avoid

- `bt5phy`/`longrange` on coin-cell devices unless range is critical
  and the power supply is oversized.
- VBAT TX power above +3 dBm on CR2032/LIR2032 (voltage sag → resets).
- Advertising < 1 s, or any combination whose *measurement period*
  is under ~2 s.
- Advertising 10 s when the fleet must be configured via old
  Bluetooth 4.x adapters / Apple-grade stacks, or read through ESP32
  proxies that drop many beacons.
- `connect_latency_ms` 0 together with long-lived connections.
- `lp_measures=true` when measurement accuracy matters more than ~4 %.
- Fleet-wide `screen_off` without checking the HW revision's LCD
  controller first.
- Small `memo_averaging` with fast measurement periods (flash writes
  every few minutes instead of every 30 min), and frequent full memo
  downloads (3.89 mA sustained).

## Battery chemistry notes (CR2032 vs LIR2032)

- The firmware's battery % is a linear voltage mapping tuned for
  CR2032 (≈2.2–3.1 V, issue #204) and CR2032 voltage is strongly
  temperature-dependent. With rechargeable LIR2032 cells (≈2.5–4.2 V
  swing, ~1/5 the capacity of CR2032 at much lower internal
  resistance) the reported % is meaningless — do not use it as a
  health criterion (this fleet's operating rule).
- Series resistance/pulse capability, not the settings, bounds
  LYWSD03MMC life on CR2032: upstream estimates ~1 year typical,
  >2 years requires ~30 min advertising cadence (issue #596) — i.e.
  settings alone cannot turn an LYWSD03MMC into a multi-year device;
  a supply capacitor modification or a CR2450/2×AAA host does more
  than any register setting.
- LIR2032's lower internal resistance tolerates TX pulses better,
  but its small capacity means the *average* current (dominated by
  events/day and measurement period, above) is what decides life:
  `life ≈ capacity / average_current`. Halving the advertising rate
  roughly halves the radio share of that average.

## Sources

- Upstream README (power table, HW table, command IDs):
  https://github.com/pvvx/ATC_MiThermometer
- CustPower measurements: https://pvvx.github.io/ATC_MiThermometer/CustPower.html
- Issue #23 (intervals, TX power, LP mode, LCD/battery measurement costs, −53 % config)
- Issue #596 (battery optimisation guide; CR2032 pulse limits, display-off by HW, Long Range 2–3×)
- Issue #204 (battery % voltage mapping, CR2032 temperature dependence)
- Issue #477 (supply modifications; CR2032 cannot sustain raised TX power)
- Firmware `src/app.c` (`def_cfg`, `test_config()` clamps) and
  `src/inc/app.h` (`cfg_t`).
