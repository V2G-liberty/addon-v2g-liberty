# Dev Tools

AppDaemon apps for the development environment. These are **not included in production** — the `dev_tools` directory is excluded via `exclude_dirs` in `appdaemon.yaml`.

## Grid & PV Emulator

`grid_pv_emulator.py` — Creates emulated smart meter and PV inverter sensor entities in Home Assistant. Useful for testing the grid connection settings, entity validation, and charger phase detection without real hardware.

### What it does

Updates sensor entities every ~10 seconds with realistic values:

- **Household load** per phase, with a day profile (peak morning and evening, low at night) and the errors of the world below
- **Charger impact** — reads `sensor.charger_real_charging_power` and adds it to the correct phase based on `CHARGER_CONNECTED_TO_PHASE`
- **PV production** — per panel, as the solar panel settings describe it (see [Panels](#panels)): the latest FlexMeasures forecast for the panel's sensor (see [Following the PV forecast](#following-the-pv-forecast)), or without one a clear sky at the world's location. Nothing between sunset and sunrise either way
- **Grid feed-in** — when PV surplus exceeds consumption on a phase, production entity increases

All values are in whole watts, matching real smart meter (P1/DSMR) behaviour.

### Entities created

| Entity | Description |
|--------|-------------|
| `sensor.emulated_grid_consumption_l1..l3` | Grid consumption per phase (W) |
| `sensor.emulated_grid_production_l1..l3` | Grid feed-in per phase (W) |
| `sensor.emulated_pv_power_1..n` | PV inverter power per panel (W) |
| `sensor.emulated_fuse_threshold_l1` | Fuse threshold / connection capacity (A) |
| `input_boolean.emulator_paused` | Toggle to pause/resume the emulator |

Entities are created on-the-fly via `set_state()` — no HA configuration needed. They appear in Developer Tools → States after the first update cycle (~10 sec after start).

### Configuration

Edit `dev_tools/apps.yaml`:

```yaml
grid_pv_emulator:
  module: dev_tools.grid_pv_emulator
  class: GridPvEmulator
  update_interval: 10        # seconds between updates
  pv_panels:
    - peak_wp: 3200           # panel 1: 3.2 kWp, single phase on L1
      phases: 1
      connected_to_phase: 1
    - peak_wp: 3600           # panel 2: 3.6 kWp, single phase on L2
      phases: 1
      connected_to_phase: 2
  base_load:
    l1: 300                   # base household load per phase (W)
    l2: 300
    l3: 300
  fuse_threshold: 25          # capacity per phase in ampere
  seed: 47                    # optional; without it one is chosen and logged
  world:                      # optional; any of the world's settings below
    house_drift_w: 400
```

### The world

The meter measures a world (`emulator_world.py`) built so that a forecaster trained on it learns something real, and the reaction engine then sees a forecast error with the structure of a real one rather than white noise:

- **The PV forecast**, for a panel that has one (see [Following the PV forecast](#following-the-pv-forecast)), or else **a clear sky** over Utrecht by default (`latitude`, `longitude`; the weather station whose irradiance FlexMeasures uses for its PV forecasts), on panels tilted 21° to the south-west (`panel_tilt_deg`, `panel_azimuth_deg`; the orientation of the PV history FlexMeasures trained on): the direct sun, weakened by the air it passes, on the panels' plane, plus a tenth of it as light from the sky. Under the clear sky PV = peak power × 0.85 × that irradiance in kW/m². Either way never more than 1.05 × peak power × the clear-sky irradiance.
- **A slow drift**: a process with a correlation time of 20 minutes (`drift_tau_s`), with a spread of 20 % of the PV (`pv_drift`, one sky for all panels) and 400 W on the house (`house_drift_w`, the three phases together). It moves about 50 W per tick and 120 W per minute, by the time since the previous tick, so after a pause it has had the time to forget.
- **Clouds** that take 20–80 % of the PV for 1–10 minutes, about 2 an hour (`clouds_per_hour`), only with the sun above 5°.
- **A kettle** (about 2 kW for 2–3 minutes, `kettles_per_day: 4`) and **an oven** (2–3 kW for 10–30 minutes, `ovens_per_day: 1.5`) between 7:00 and 23:00, each on one phase.
- **Meter noise** of ±50 W per phase per tick (`meter_noise_w`).
- The house never drops below 50 W per phase.

Times are Home Assistant's local time (the dev container itself runs on UTC). Each event is logged once when it starts (`World: oven 2600 W on L2 for 22.0 min.`), and the status line shows the sun, the PV and the events in progress. Everything random comes from one seed, logged at the start (`Grid & PV emulator started: seed 47, …`): the same seed and tick times give the same world, so a run can be replayed with `emulator_world.World` outside Home Assistant. Under the clear sky a late-November day gives about 1.25 kWh of PV per kWp (a clear day with passing clouds), about 15 clouds and a few kettles and ovens.

### Following the PV forecast

A panel whose solar panel setting has a FlexMeasures sensor (`fm_sensor_id`, set when the panel is provisioned) follows the latest forecast for that sensor, so the PV carries the real weather and the PV part of the deviation is a forecast error, as for the house. Every 15 minutes the emulator fetches the next 3 hours at 5 minutes through V2G Liberty's own FlexMeasures client (`get_app("v2g-app").fm_client`, so no login of its own) without a source filter: FlexMeasures then gives the forecast for every slot from now on. Between the middles of the slots the forecast is interpolated, so it has no steps.

On top come the drift and the clouds, the clouds centred so the PV averages out at the forecast: a forecast holds its clouds on average already, so between clouds the PV lies about 10 % above it. The clear-sky limit still holds: a forecast that still carries PV after sunset, as one trained on the old emulator does, gives nothing.

A panel without a forecast for now (no sensor, a gap in the forecast, or fetches failing for longer than the 3 hours fetched) falls back to the clear sky, and then the weather is the world's own: on a grey day FlexMeasures expects little PV while the clear sky gives a clear day's worth, a weather mismatch rather than a forecast error. A switch between the two is logged once (`PV follows the FlexMeasures forecast for panel(s) [1, 2], a clear sky for none.`), a failed fetch once until one succeeds again, and the status line shows the forecast next to the PV.

### Panels

The emulator writes `sensor.emulated_pv_power_<n>` for each panel in `pv_panels`, counting from 1. As soon as a solar panel in V2G Liberty's settings reads one of these sensors, that panel's peak power and phases come from the settings instead, so the meter and the settings agree (a three-phase panel is split equally over the phases, as the data monitor attributes it). A sensor named in the settings but not in `pv_panels` is added. The settings are read every tick, and a change of panels is logged once.

### Pausing the emulator

Turn on `input_boolean.emulator_paused` in Developer Tools → States to stop sensor updates. This is useful for testing the "no sensor activity" scenario in the grid entity validation UI.

Turn it off to resume.

### Making a deviation

`input_number.emulator_surprise_w` (dev dashboard, "Extra household load") is added to the household load, spread equally over the three phases, so the reaction engine sees a step the plan did not expect. An oven is +2500 W, a kettle +2000 W for a minute, a cloud that lifts -1500 W. Set it back to 0 to end the deviation. Each change is logged once by the emulator, so it can be found back next to the engine's log lines and the samples CSV.

Things to know when reading the result:

- **The world varies by itself.** The drift, clouds, kettles, ovens and meter noise of [the world](#the-world) give the engine a deviation without any extra load. A step of 1000 W or more stands out against the drift; for a clean step, set `house_drift_w`, `meter_noise_w` and the event rates to 0 under `world:`.
- **Fuse guard.** The fuse guard counts per phase. With the emulated 25 A fuse (5750 W per phase) and a 10 kW three-phase charger (3333 W per phase) there is about 1000 W of headroom per phase at the evening peak, so up to about +3000 W in total the fuse guard stays out of it. Above that it clips the charger, and the engine then sees the clipped charger power as well as the extra load. With a single-phase charger at full power the fuse guard is clipping already.
- **Rhythm.** The emulator ticks every `update_interval` seconds (10 by default) where a DSMR 5 meter gives a sample per second. A step shows up within a tick; a dip shorter than a tick cannot be made. For a meter-like rhythm set `update_interval: 1` in `apps.yaml`, at ten times the state writes to Home Assistant.
- **Force negative.** `input_boolean.emulator_force_negative` leaves the extra load out of the forced net value (it tests the grid dialog's warning, not the engine). Do not use the two together.

### Using with V2G Liberty

1. Start the app (it runs automatically with the V2G Liberty app via AppDaemon)
2. In the grid connection settings dialog, use the `sensor.emulated_*` entity IDs
3. The entity validation test will confirm they are emitting data
4. For charger phase detection testing: ensure the charger is connected and charging — the emulator will reflect the charger power on the correct phase

### Running outside the dev container (e.g. on pre-production)

The emulator is **dev-only** and is **stripped from the built add-on image** (`rm -rf …/dev_tools` in the `Dockerfile`), so a normal install never contains it.

**Recommended:** run it in the **dev container**, where it loads automatically from the repo. For most grid/PV UI, entity-validation and flow testing this is enough.

If you do want it on a pre-production host, you can add it by hand — and it now survives restarts:

1. Place the `dev_tools/` directory in the add-on's `/config/apps/` directory (on the host `/addon_configs/local_v2g-liberty/apps/`). In its `apps.yaml`, remove the `log:` lines (the named logs exist only in the dev container's AppDaemon config; with them AppDaemon cannot create the app), the apps for a charger mock that is not there, and point `charger_host` at the mock that is (e.g. via the add-on's file access or `docker cp` into the container). The startup copy only adds/overwrites from the image, and the cleanup no longer touches `dev_tools/`, so your folder is kept.
2. Restart AppDaemon / the add-on.
3. After ~10 seconds the `sensor.emulated_*` entities appear (Developer Tools → States). Use those entity IDs in the grid connection settings dialog; toggle `input_boolean.emulator_paused` to test the "no sensor activity" scenario.

No `appdaemon.yaml` edit is needed: `dev_tools` is no longer listed under `exclude_dirs`, so AppDaemon discovers `/config/apps/dev_tools/apps.yaml` once the folder is present. (On a normal install the folder isn't there, so nothing is loaded.)

> ⚠️ **Never place the emulator on a real production install** — it would emit fake meter/PV data.

**A test switch of the app itself, to compare plans with and without the reaction opt-in.** It is a file, looked for in the add-on's own config folder first (`/config` inside the add-on, which is `/addon_configs/local_v2g-liberty/` on the host, the folder that also holds `apps/` and `logs/`, reachable through the Samba or SSH add-on) and then in `/data` (the dev container's bind mount). It is read at every schedule request. Without it nothing changes, and a release does not ship it.

- `fm_reaction_off` — an empty file. While it exists, every schedule trigger is the one without the opt-in, as a server older than FlexMeasures 1.2.0 gets it.

Without the file, a server of FlexMeasures 1.2.0 or newer gets the opt-in by default: every schedule trigger carries `react: true` and the charger's operation modes (1400 W to the charger's maximum, idle in between), and its flex-context names the inflexible sensors: the Residential Load per phase under `inflexible-consumption` and each solar panel's power under `inflexible-production`, with `site-power-capacity`. FlexMeasures sums their forecasts into each slot's `reference`; without them the reference is 0. The panels are only sent together with the house: until the grid connection is provisioned (just after the first request after a start) neither is sent. They also change the plan: the scheduler then plans the house and the panels together with the car, so with unequal consumption and production prices it plans the car around the forecast surplus, and the aggregate it writes covers the whole site. The server's version is read at connecting, and the log says then what the trigger carries; a server older than 1.2.0, or one whose version cannot be read, gets the request without the opt-in, because it would answer 422 "Unknown field". If a server of 1.2.0 or newer refuses a request with the opt-in all the same, the app asks again at once without it and logs a warning with the server's message. If the server takes the request without it, the opt-in stays out until the next connection reads the version again; if that request fails too, the opt-in was not the cause and the next request carries it again.

## Charger Emulator

`charger_emulator.py` — Makes the static Wallbox Quasar Modbus mock (`quasar-mock`) **dynamic**, so V2G Liberty sees a charger that responds to its commands. This unblocks automatic charger-phase detection and lets charging, discharging, SoC and error handling be tested without real hardware.

### What it does

Acts as a **second Modbus client** to the mock and, every tick, mirrors V2G's setpoint onto the report registers:

- **Power mirror** — reads the requested power (register 260) and writes the actual power (526) and charger state (537): charging / discharging / paused.
- **Ramp** — actual power ramps up slowly and down fast, hard-clamped to the hardware max (never above it).
- **SoC** — integrates power over time into register 538, with a hardware taper at the physical bounds.

It only ever writes the report registers and never touches V2G's command registers `{81, 82, 83, 88, 257, 260}`, so it cannot fight V2G on the shared mock datastore. Per-tick status is logged to a dedicated log, `charger_emulator.log`.

`sensor.emulator_charger_control` shows who has control according to register 81: `V2G Liberty` or `Wallbox app`. It is also in the status line of the log (`control=…`). The emulator only follows the register: unlike a real Quasar it does not turn autostart (82) on, and does not start charging by itself, when the Wallbox app gets control.

### Configuration

Edit `dev_tools/apps.yaml` (`charger_emulator`):

```yaml
charger_emulator:
  module: dev_tools.charger_emulator
  class: ChargerEmulator
  charger_host: quasar-mock
  charger_port: 5020
  update_interval: 0.5          # tick, seconds
  soc_speedup: 1.0              # >1 accelerates the SoC ramp for testing
  ramp_up_seconds: 15           # time to reach full max power (slow)
  ramp_down_seconds: 2          # time to fall back to zero (fast)
  power_target_fraction: 0.92   # delivered = this fraction of the requested power
  battery_capacity_kwh: 58
  hw_soc_floor_pct: 10
  hw_soc_ceiling_pct: 97
  hw_max_charge_power_w: 5600
  hw_max_discharge_power_w: 5600
```

### Scenarios and controls

Pick a scenario and connect/disconnect the car via `input_select.emulator_charger_scenario` and `input_boolean.emulator_car_connected`. With the dev package + dashboard (`homeassistant/packages/dev_tools/`) these are interactive; otherwise change them in Developer Tools → States. A disconnect→connect triggers V2G's automatic phase detection and a fresh SoC read.

| Scenario | Simulates |
|--------|-------------|
| `normal` | Follows V2G's setpoint; SoC ramps. |
| `reduced_max_power` | Hardware max limited to 3700 W. |
| `max_power_32a` | Charger set to 32 A, reports 7600 W (more than its rated 7400 W). |
| `not_charging` | Car connected, takes commands but does not charge (state 4, power 0), no error. |
| `wrong_fingerprint` | Wrong charger signature (firmware = 0); the 359 connection test flags it (`not_recognised`), dev only shows it. Charger fingerprint, not car-ID recognition. |
| `error_state` | Charger error (state 7); held > 60 s → un-recoverable. |
| `internal_error` | A non-zero internal error register. |

### Crash / no-connection scenarios (container control)

Two failure modes are genuine communication losses that **cannot** be faked with registers — they need control of the mock **container**. Run these from `.devcontainer/` (where the compose file lives), or use `docker pause`/`stop` with the container name from `docker ps`:

| Scenario | Command | Effect | Restore |
|--------|-------------|--------|---------|
| **Hung charger** (comms lost) | `docker compose pause quasar-mock` | Modbus stops responding; V2G's reads time out. | `docker compose unpause quasar-mock` |
| **No connection** | `docker compose stop quasar-mock` | TCP refused; V2G cannot connect. | `docker compose start quasar-mock` |

V2G reacts by flagging communication loss (the `charger_communication_state_change` event) and, after persistent failure, its un-recoverable-error handling. Restoring the container clears it (communication restored). Watch `v2g_liberty_main.log` for the transition.

> ⚠️ **Dev-only** — like the grid/PV emulator, `charger_emulator.py` is stripped from the built add-on image.

## EVtec BiDiPro Emulator

`charger_emulator_evtec.py` — The same idea for the **EVtec BiDiPro** (ECP4 / Modbus 2.0 register map): makes the static EVtec mock (`evtec-mock`, host port 5021) dynamic for the `evtec_bidipro` driver. It shares the tick loop, power ramp and SoC logic with the Quasar emulator (`charger_emulator_base.py`) and maps them onto the EVtec register model. The register layout, enums, device profile and scenarios live in `charger_scenarios_evtec.py` (pure data, importable by pytest); they follow the hardware-tested EVtec Modbus 2.0 contract.

### What it does

Connector `X` lives at base address `X*100` (default connector 9, like the lab charger); all multi-register values are big-endian.

- **Command** — every tick reads V2G's setpoint `X+86` (int32 W, negative = discharge). `X+88` (suspend mode) is read but **ignored**: it is a no-op on the real charger, so only a setpoint of 0 stops power flow — a driver that relies on `X+88` to stop keeps (dis)charging here, exactly as on hardware.
- **Report** — writes connector state `X+00` (7 charging, 8 discharging, 10 idle, 11 full, 1 no car), session state `X+02`, measured power `X+10` and present consumption `X+46` (float32 W), SoC `X+12` in **per-mille**, energy counters `X+18`/`X+20`, the car id `X+76` (empty when disconnected), the ChargePoint identity (model contains `crema`) and the accept windows `X+22`/`X+30`/`X+38`.
- **Interlocks** — a discharge request while the session type (`X+04`) is not v2xDynamic (3) / bidirectional (5), or while `X+22 >= 0` (V2G not offered), delivers **0 W and logs a WARNING**: a correct driver never gets there. Requests are clamped into the accept windows `[X+22, 0]` and `[X+38, X+30]`.
- Values are written per contiguous run with FC16, so an int32/float32 can never be read half-updated. It never writes `X+86..X+89` (V2G's commands), 38/39 (fallback power) or 42/43 (communication timeout, written by V2G).

Per-tick status goes to `charger_emulator_evtec.log`.

### Configuration

Edit `dev_tools/apps.yaml` (`charger_emulator_evtec`):

```yaml
charger_emulator_evtec:
  module: dev_tools.charger_emulator_evtec
  class: EVtecChargerEmulator
  charger_host: evtec-mock
  charger_port: 5020
  connector: 9                  # bound connector (base address 900)
  update_interval: 0.5          # tick, seconds
  soc_speedup: 1.0              # >1 accelerates the SoC ramp for testing
  ramp_up_seconds: 15
  ramp_down_seconds: 2
  power_target_fraction: 0.92
  battery_capacity_wh: 58000
  hw_soc_floor_pct: 10
  hw_soc_ceiling_pct: 97
  hw_max_charge_power_w: 10000  # X+30 upper limit
  hw_max_discharge_power_w: 10000
```

Further profile fields (`session_type`, `discharge_floor_w` = X+22, `car_id`, `model`, `serial`, `version`, `min_battery_capacity_wh`, `power_jitter_w`) can be set the same way.

### Scenarios and controls

Own entities, so both emulators can run side by side: `input_select.emulator_evtec_scenario`, `input_boolean.emulator_evtec_car_connected`, `input_number.emulator_evtec_soc` (interactive with the dev package + dashboard, otherwise via Developer Tools → States).

| Scenario | Simulates |
|--------|-------------|
| `normal` | Bidirectional session, V2G offered; follows V2G's setpoint, SoC ramps. |
| `v2g_not_offered` | `X+22 >= 0`: V2G not offered right now. Charging still works; a discharge request is refused (0 W + warning). Not an error. |
| `session_not_bidirectional` | Session type 1 (default): a discharge request is refused (0 W + warning). |
| `not_recognised` | Model string without `crema` — the connection test must report `not_recognised`. |
| `booting_connector` | Connector state 0 while offsets 2/4 are set: discovery on offset 0 only misses it; scan 0/2/4. Frozen. |
| `error_state` | Connector state 12 (error), power 0. Frozen. |
| `internal_error` | Error bitmask `X+54` non-zero (bit 0 = powerUnitError), decode unsigned. Frozen. |
| `other_car` | Like `normal`, but the car reports EvccId `GUEST-EVCCID-99` instead of the profile's `car_id`. With an id registered in the car settings, a disconnect → connect makes the driver report an unknown car and the app pause. |
| `no_car_id` | Like `normal`, but X+76 stays empty, as on a car or firmware that reports its id late or never. The driver must fail open — connect as usual, no unknown car, no pause — and re-read the id while polling. Switch back to `normal` within ~1 minute of reconnecting to see the retry pick it up; the retries are bounded, so after that only a reconnect compares again. |

Communication loss is faked with the container, as for the Quasar mock: `docker compose pause evtec-mock` (hung charger) / `docker compose stop evtec-mock` (no connection), from `.devcontainer/`.

> ⚠️ **Dev-only** — stripped from the built add-on image together with the rest of `dev_tools`.

### Loopback check (on demand)

`loopback_check_evtec.py` — starts an in-process Modbus TCP server, points the emulator at it and plays the part of the `evtec_bidipro` driver with a second client, using that driver's read/write patterns (model at address 26, connector discovery over 1..10 on offsets 0/2/4, one block read of `X+0..X+57`, FC16 writes to `X+86`/`X+88`).

```bash
python3 rootfs/root/appdaemon/apps/dev_tools/loopback_check_evtec.py [--port N]
```

It exits non-zero on the first failed check, so it can be wired into a script. Run it after changing the register model, the encoders or the write path.

**Why it is a script and not a test:** every test under `tests/` drives Modbus through an in-memory fake, and none of them binds a socket. This check deliberately does the opposite — it exercises the real pymodbus serialisation, the big-endian word order, block reads across the object boundary and the FC16 write path, which a fake cannot cover. That realism costs a bound port and a few seconds of settling time, so it stays out of the suite (`pytest rootfs/root/appdaemon/tests/dev_tools`, ~1 s) where it would be slow and flaky.

## Reaction sample recorder

Writes the reaction engine's verdict per meter sample to `/config/logs/reaction_samples.csv` (in the dev container: `v2g-liberty/logs/` in the repository), so a probe can follow the file live. Columns `time,surprise,raw_setpoint,clipped_setpoint,phase,plan,react,reference,band_lo,band_hi,band`: ISO 8601 with offset and milliseconds (when the engine evaluated the sample), then W, then the phase whose sample it was, then the rule in force for that sample (the plan in W, the share `react`, the reference in W, the band's outer ends in W and the whole band as `lo:hi` ranges joined by `|`, for example `-11000:-1400|0:0|1400:11000`, the gaps between them the dead zone), so every row can be read on its own whichever schedule was in force, and the rounding of `clipped_setpoint` can be checked from it. The first four column names are those of Seita's probe (`--deviation-csv FILE --surprise-unit W --follow`), which ignores extra columns; the engine calls the second one deviation. A file still headed by an older set of columns is rotated aside at start, so the numbered files of one run may differ in their columns: a script joining them reads each file's own header. If that rotation fails, the recorder warns once and records nothing, as for an unwritable path.

- One row per evaluated sample: a three-phase meter gives one per phase per second, the other two phases still at their previous values, so keep the rows of the last phase for one complete row per second. Only while the engine has rules (a schedule with a `reaction` array); without rules the file is not created.
- About 1 MB per hour on a one-second meter (a tenth of that on the emulator's 10 s tick). Rotated like a log file: at `max_bytes` (1 MB) the file becomes `.1`, older ones shift up, and at most `max_files` (100) are kept, so a forgotten run stays under about 100 MB. The live file keeps its name and starts afresh with its header. A follower must reopen the file by name: `tail -F` does, `tail -f` stays on the renamed `.1`. Seita's probe (`--follow`) reopens it on every poll and reads a shorter file from its start, so it carries on; it misses only the rows written between its last poll and the rotation (a few seconds per MB, at most the 15 s of the copy script when it reads the shared copy), and those are in `.1`. Collect all numbered files for the whole-period analysis.
- The row is written on the event loop, inside the engine's publish call. On a slow disk that shows up as a slow engine; acceptable for a dev tool, not something to copy into the add-on.
- Each row is flushed, and the file is opened per row, so you can delete it while the app runs to start afresh. An unwritable path gives one warning and no further attempts.
- Configuration: `path` in `apps.yaml`. The app depends on `v2g-app`, whose event bus it listens to (`reaction_sample` and `schedule_request`), so it reloads with it.
- **Schedule requests.** Next to the samples, in the same folder, `schedule_requests.csv` gets one row per request for a schedule (`requests_path` in `apps.yaml` to put it elsewhere), so the samples can be read against the plans that came and why they were asked for. Columns `sent,reason,outcome,arrived,schedule_start,rules`:
  - `sent` and `arrived` are ISO 8601 with offset and milliseconds. `arrived` is when a schedule came in, just before it was processed; whether it was put in force is in `outcome`. Its first slot is `schedule_start`, which lies after `arrived` when the request went out in the second half of a five-minute slot (the engine keeps the previous rule until then).
  - `reason` is what asked for the request: `timer` (the refresh 15 minutes after the previous call), `significant_soc_change` (a step of 2 % in the state of charge), `settings_change`, `initialise` (the start of the app), `handle_car_connect`, `__handle_charge_mode_change`, `changed v2g_events` (the calendar), `deferred_schedule_request` and so on.
  - `outcome` says what came of the request:
    - `schedule`: a schedule came in and was put in force, its timers set and its reaction rules handed to the engine (usually within a second of `arrived`; later when it had to wait for another schedule that was being processed). Only this one means a new plan.
    - `rejected`: a schedule came in and was turned away: the charge mode was no longer Automatic, the car was disconnected, the state of charge was unknown, a boost to the minimum SoC was running, the schedule came without values, duration or start, or it was invalid. The timers and the rules stay as they were, which after a change of charge mode or a disconnect means none.
    - `error`: a schedule came in and processing it raised an exception; whether it is in force is not known. The error log has the traceback.
    - `none`: the request went out and no schedule came of it: FlexMeasures gave none, or the request failed (a timeout, a network error).
    - `not_sent`: nothing went out, because the FlexMeasures client was not ready, as at a start before the login.
    - `waiting`: nothing went out, because another request was in flight; the request that follows that one has the reason `deferred_schedule_request`.
  - `rules` is 1 when the schedule carries reaction rules, 0 when not, whatever came of it: with `rejected` they were not installed.
  - A row is written when its request is over, so a request refused meanwhile (`waiting`) stands above the one that was in flight. Sort on `sent` for the order in which they were made.
  - About 100 rows a day; rotated like the samples. The 0.9.2 retriggers (a band exit, drift, a target) will show up here as reasons of their own.
- Like the emulators it is stripped from the add-on image; on a pre-production host it can be placed by hand as described above.
