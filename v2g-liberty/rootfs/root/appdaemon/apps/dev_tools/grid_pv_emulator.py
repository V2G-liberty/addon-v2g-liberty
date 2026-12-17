"""Grid & PV sensor emulator for the dev environment.

Creates emulated smart meter and PV inverter sensor entities in Home Assistant.
Updates them every ~10 seconds with realistic values, including:
- Household load per phase: a day profile with a slow drift, kettles and
  ovens on one phase, and meter noise (the world, see emulator_world.py)
- Charger power on the correct phase(s) (read from actual charger state)
- PV production per panel as the solar panel settings describe it (apps.yaml
  fills in the rest): the latest FlexMeasures forecast for the panel's
  sensor, fetched every 15 minutes through the app's FM client, or a clear
  sky without one; a slow drift and clouds on top
- Grid production (feed-in) when PV surplus exceeds consumption
- A signed net-power sensor per phase (import positive, export negative) to
  test the grid dialog's "negative value" warning. It goes negative during PV
  surplus, or always when `input_boolean.emulator_force_negative` is on.
- A deviation on demand: `input_number.emulator_surprise_w` is added to the
  household load, spread equally over the three phases, so the reaction
  engine sees a step the plan did not expect (an oven: +2500 W; a cloud
  that lifts: -1500 W). At ordinary values the fuse guard stays out of it;
  the README has the numbers. The force-negative sensor leaves it out.
- Cumulative import/export energy registers per tariff (DSMR 1.8.x / 2.8.x),
  total_increasing kWh. These integrate the CROSS-PHASE net (summed over the
  phases, then gated) — like a real meter, and unlike summing the per-phase
  channels — so they exercise the aggregate consumption/production feature.

These entities can be selected in the grid connection / solar panel settings
dialogs to test the full data pipeline without real hardware.

Dev-only: this app is not included in the production Docker image.
"""

import random
from datetime import UTC, datetime, timedelta

import appdaemon.plugins.hass.hassapi as hass
from dev_tools.emulator_world import (
    PHASES,
    ForecastSeries,
    World,
    WorldParams,
    panels_from,
)
from v2g_liberty import constants as c


class GridPvEmulator(hass.Hass):
    """AppDaemon app that emulates grid and PV sensor entities."""

    _ENTITY_ATTRS_POWER = {
        "unit_of_measurement": "W",
        "device_class": "power",
        "state_class": "measurement",
    }

    _ENTITY_ATTRS_ENERGY = {
        "unit_of_measurement": "kWh",
        "device_class": "energy",
        "state_class": "total_increasing",
    }

    _PAUSE_ENTITY = "input_boolean.emulator_paused"
    _FORCE_NEGATIVE_ENTITY = "input_boolean.emulator_force_negative"
    _SURPRISE_ENTITY = "input_number.emulator_surprise_w"
    _last_surprise_w: float = 0.0
    _cycle: int = 0  # Alternating offset to ensure state changes
    _panels_logged: list | None = None
    _pv_numbers: frozenset = frozenset()  # the PV sensors written last tick
    _following_logged: frozenset | None = None  # panels on a forecast
    _forecast_failing: frozenset = frozenset()  # sensors whose fetch failed
    # The PV forecast: fetched this often, this far ahead, at this step.
    _FORECAST_EVERY_S = 15 * 60
    _FORECAST_AHEAD = "PT3H"
    _FORECAST_STEP = timedelta(minutes=5)

    def initialize(self):
        self._update_interval = int(self.args.get("update_interval", 10))
        self._pv_panels = self.args.get("pv_panels", [])
        self._base_load = self.args.get("base_load", {"l1": 800, "l2": 600, "l3": 400})

        # The world the meter measures. Without a seed in apps.yaml one is
        # chosen here; it is logged, so the run can be replayed.
        params, unknown = WorldParams.from_args(self.args.get("world"))
        if unknown:
            self.log(f"Unknown world settings ignored: {unknown}", level="WARNING")
        seed = self.args.get("seed")
        if seed is None:
            seed = random.SystemRandom().randrange(1_000_000)
        self._world = World(
            {p: float(self._base_load[f"l{p}"]) for p in PHASES}, params, int(seed)
        )
        # Per FlexMeasures sensor; the first fetch waits for the app's login.
        self._forecasts: dict[int, ForecastSeries] = {}
        self.run_every(
            self._refresh_forecasts,
            datetime.now(UTC) + timedelta(seconds=120),
            self._FORECAST_EVERY_S,
        )

        # Prefer real HA input entities (dev package) so the toggles are
        # interactive in the dev dashboard; create virtual fallbacks only when
        # absent, so the emulator still works standalone.
        if self.get_state(self._PAUSE_ENTITY) is None:
            self.set_state(
                self._PAUSE_ENTITY,
                state="off",
                attributes={"friendly_name": "Pause grid/PV emulator"},
            )
        if self.get_state(self._FORCE_NEGATIVE_ENTITY) is None:
            self.set_state(
                self._FORCE_NEGATIVE_ENTITY,
                state="off",
                attributes={"friendly_name": "Force emulator grid net negative"},
            )
        if self.get_state(self._SURPRISE_ENTITY) is None:
            self.set_state(
                self._SURPRISE_ENTITY,
                state=0,
                attributes={
                    "friendly_name": "Grid/PV emulator: extra household load",
                    "unit_of_measurement": "W",
                },
            )

        # Create a fuse threshold entity (DSMR OBIS 1-0:31.4.0)
        fuse_threshold = self.args.get("fuse_threshold", 25)
        self.set_state(
            "sensor.emulated_fuse_threshold_l1",
            state=fuse_threshold,
            attributes={
                "unit_of_measurement": "A",
                "device_class": "current",
                "friendly_name": "Emulated Fuse Threshold L1",
            },
        )

        # Cumulative energy registers, continued from the existing sensor value
        # across restarts so the reader does not see a spurious meter reset.
        self._energy = {
            "import_t1": self._init_energy(
                "sensor.emulated_energy_consumption_tarif_1", 6000.0
            ),
            "import_t2": self._init_energy(
                "sensor.emulated_energy_consumption_tarif_2", 4000.0
            ),
            "export_t1": self._init_energy(
                "sensor.emulated_energy_production_tarif_1", 1200.0
            ),
            "export_t2": self._init_energy(
                "sensor.emulated_energy_production_tarif_2", 800.0
            ),
        }

        # Throttled status heartbeat to the emulator log (0 = off).
        self._status_log_seconds = float(self.args.get("status_log_seconds", 30))
        self._status_every = (
            max(1, round(self._status_log_seconds / self._update_interval))
            if self._status_log_seconds > 0
            else 0
        )
        self._ticks_since_status = 0

        self.run_every(self._update_sensors, "now", self._update_interval)
        baseline = {k: round(v, 1) for k, v in self._energy.items()}
        self.log(
            f"Grid & PV emulator started: seed {self._world.seed}, "
            f"base_load {self._base_load} W, tick {self._update_interval}s, "
            f"fuse {fuse_threshold}A, energy baseline (kWh) {baseline}, "
            f"world {params}"
        )

    def _update_sensors(self, kwargs):
        if self.get_state(self._PAUSE_ENTITY) == "on":
            return

        now = self._local_now()
        # Alternating +1/-1 offset ensures state always changes,
        # even when the rounded value would be identical.
        self._cycle = 1 - self._cycle
        offset = self._cycle  # 0 or 1

        # Calculate components
        panels = self._current_panels()
        tick = self._world.step(
            now, self._update_interval, panels, self._forecast_at(panels, now)
        )
        following = frozenset(tick.forecast_w)
        if following != self._following_logged:
            on_the_sky = sorted(set(tick.pv_w) - following)
            self.log(
                f"PV follows the FlexMeasures forecast for panel(s) "
                f"{sorted(following) or 'none'}, a clear sky for "
                f"{on_the_sky or 'none'}."
            )
            self._following_logged = following
        for event in tick.started:
            self.log(
                f"World: {event.describe()} for {event.minutes_left(now):.1f} min."
            )
        base = tick.house_w
        extra_per_phase = self._surprise_w() / 3
        household = {p: base[p] + extra_per_phase for p in (1, 2, 3)}
        charger = self._calculate_charger_impact()
        pv_per_phase = tick.pv_by_phase

        force_negative = self.get_state(self._FORCE_NEGATIVE_ENTITY) == "on"

        # Per phase: net = household + charger - pv
        for phase in (1, 2, 3):
            total_consumption = household[phase] + charger[phase]
            pv_on_phase = pv_per_phase[phase]
            net = total_consumption - pv_on_phase

            if net > 0:
                grid_consumption = round(net) + offset
                grid_production = offset
            else:
                grid_consumption = offset
                grid_production = round(abs(net)) + offset

            self._set_sensor(
                f"sensor.emulated_grid_consumption_l{phase}",
                grid_consumption,
                f"Emulated Grid Consumption L{phase}",
            )
            self._set_sensor(
                f"sensor.emulated_grid_production_l{phase}",
                grid_production,
                f"Emulated Grid Production L{phase}",
            )

            # Signed net-power sensor (import positive, export negative) — the
            # kind of wrong/net sensor a user might accidentally pick. It goes
            # negative during PV surplus; the force toggle makes it clearly
            # negative regardless of time so the warning can be tested anytime.
            # The extra household load is left out of the forced value: it
            # would turn a step up into a step down.
            if force_negative:
                net_value = -(500 + round(base[phase])) + offset
            else:
                net_value = round(net) + offset
            self._set_sensor(
                f"sensor.emulated_grid_net_l{phase}",
                net_value,
                f"Emulated Grid Net L{phase}",
            )

        # PV sensors (total per panel, not per phase). One that is no longer
        # emulated (its panel left the settings) is set unavailable once, so
        # it does not hang at its last value.
        for number, power in tick.pv_w.items():
            self._set_sensor(
                f"sensor.emulated_pv_power_{number}",
                round(power),
                f"Emulated PV Power {number}",
            )
        for number in sorted(self._pv_numbers - set(tick.pv_w)):
            self.set_state(
                f"sensor.emulated_pv_power_{number}",
                state="unavailable",
                attributes={
                    **self._ENTITY_ATTRS_POWER,
                    "friendly_name": f"Emulated PV Power {number}",
                },
            )
        self._pv_numbers = frozenset(tick.pv_w)

        # Cumulative energy registers. The meter sums the phases at one instant,
        # gates the sign, then integrates — so use the CROSS-PHASE net, not the
        # per-phase channels (which would double-count opposing flows).
        total_net_w = sum(
            household[p] + charger[p] - pv_per_phase[p] for p in (1, 2, 3)
        )
        increment_kwh = abs(total_net_w) / 1000 * (self._update_interval / 3600)
        tariff = self._active_tariff(now)
        if total_net_w > 0:
            self._energy[f"import_t{tariff}"] += increment_kwh
        else:
            self._energy[f"export_t{tariff}"] += increment_kwh

        for key, entity_id, friendly in (
            (
                "import_t1",
                "sensor.emulated_energy_consumption_tarif_1",
                "Energy consumption (tarif 1)",
            ),
            (
                "import_t2",
                "sensor.emulated_energy_consumption_tarif_2",
                "Energy consumption (tarif 2)",
            ),
            (
                "export_t1",
                "sensor.emulated_energy_production_tarif_1",
                "Energy production (tarif 1)",
            ),
            (
                "export_t2",
                "sensor.emulated_energy_production_tarif_2",
                "Energy production (tarif 2)",
            ),
        ):
            self._set_energy_sensor(
                entity_id, self._energy[key], f"Emulated {friendly}"
            )

        self._ticks_since_status += 1
        if self._status_every and self._ticks_since_status >= self._status_every:
            self._ticks_since_status = 0
            self._log_status(
                household, charger, pv_per_phase, total_net_w, tariff, tick, now
            )

    def _set_sensor(self, entity_id: str, value: float, friendly_name: str):
        self.set_state(
            entity_id,
            state=value,
            attributes={
                **self._ENTITY_ATTRS_POWER,
                "friendly_name": friendly_name,
            },
        )

    def _set_energy_sensor(self, entity_id: str, value: float, friendly_name: str):
        self.set_state(
            entity_id,
            state=round(value, 3),
            attributes={
                **self._ENTITY_ATTRS_ENERGY,
                "friendly_name": friendly_name,
            },
        )

    def _init_energy(self, entity_id: str, default: float) -> float:
        """Continue an existing register across restarts; else start at default."""
        try:
            return float(self.get_state(entity_id))
        except (TypeError, ValueError):
            return float(default)

    @staticmethod
    def _active_tariff(now: datetime) -> int:
        """Dutch dual tariff: 2 (dal) at night, 1 (normaal) during the day."""
        return 2 if now.hour < 7 or now.hour >= 23 else 1

    def _log_status(
        self, household, charger, pv_per_phase, total_net_w, tariff, tick, now
    ):
        """Heartbeat: per-phase net, the cross-phase net + gate, the sun and
        the world's events, register totals."""
        per_phase = {
            p: round(household[p] + charger[p] - pv_per_phase[p]) for p in (1, 2, 3)
        }
        direction = "import" if total_net_w > 0 else "export"
        events = (
            "; ".join(
                f"{e.describe()} ({e.minutes_left(now):.1f} min left)"
                for e in tick.active
            )
            or "none"
        )
        pv = f"PV {round(sum(tick.pv_w.values()))} W"
        if tick.forecast_w:
            pv += f" (forecast {round(sum(tick.forecast_w.values()))} W)"
        self.log(
            f"net/phase (W) {per_phase} | cross-phase {round(total_net_w)} W -> "
            f"{direction} (tarif {tariff}) | sun {tick.elevation_deg:.1f}°, "
            f"{pv} | events: {events} | "
            f"registers (kWh) "
            f"cons_t1={round(self._energy['import_t1'], 3)} "
            f"cons_t2={round(self._energy['import_t2'], 3)} "
            f"prod_t1={round(self._energy['export_t1'], 3)} "
            f"prod_t2={round(self._energy['export_t2'], 3)}"
        )

    def _surprise_w(self) -> float:
        """The extra household load asked for on the dashboard, in W; a change
        is logged once so the step can be found back next to the engine's."""
        try:
            surprise_w = float(self.get_state(self._SURPRISE_ENTITY) or 0)
        except (TypeError, ValueError):
            surprise_w = 0.0
        if surprise_w != self._last_surprise_w:
            self.log(
                f"Extra household load {self._last_surprise_w:.0f} W -> "
                f"{surprise_w:.0f} W, spread over the three phases."
            )
            self._last_surprise_w = surprise_w
        return surprise_w

    @staticmethod
    def _local_now() -> datetime:
        """Home Assistant's local time (the container may run on UTC), for
        the day profile, the tariff and the sun."""
        return datetime.now(tz=c.TZ) if c.TZ else datetime.now().astimezone()

    def _current_panels(self):
        """The panels to emulate, from the solar panel settings with apps.yaml
        filling in; read every tick, as the settings can change while the
        emulator runs. A change is logged once."""
        panels = panels_from(self._pv_panels, c.SOLAR_PANELS)
        if panels != self._panels_logged:
            described = ", ".join(
                f"{p.number}: {p.peak_wp:.0f} Wp on "
                + "/".join(f"L{phase}" for phase in p.phases)
                for p in panels
            )
            self.log(f"PV panels: {described or 'none'}")
            self._panels_logged = panels
        return panels

    def _forecast_at(self, panels, now: datetime) -> dict[int, float]:
        """The PV forecast at ``now`` per panel number, for the panels whose
        sensor has one."""
        forecast_w = {}
        for panel in panels:
            series = self._forecasts.get(panel.fm_sensor_id)
            value = series.value_at(now) if series else None
            if value is not None:
                forecast_w[panel.number] = value
        return forecast_w

    async def _refresh_forecasts(self, kwargs):
        """Fetch the latest PV forecast for each emulated panel with a
        FlexMeasures sensor, through the app's FM client. Without a source
        filter FlexMeasures gives the measurements for the past and the
        forecast for the future, so the series starts at the current slot.
        A failed fetch keeps what was fetched before, which still covers
        the next hours; it is logged once until a fetch succeeds again."""
        sensor_ids = sorted(
            {
                p.fm_sensor_id
                for p in panels_from(self._pv_panels, c.SOLAR_PANELS)
                if p.fm_sensor_id
            }
        )
        if not sensor_ids:
            return
        fm_client = getattr(await self.get_app("v2g-app"), "fm_client", None)
        if fm_client is None:
            return
        now = self._local_now()
        start = now.replace(minute=now.minute - now.minute % 5, second=0, microsecond=0)
        forecasts = dict(self._forecasts)
        failing = set(self._forecast_failing)
        for sensor_id in sensor_ids:
            response = await fm_client.get_sensor_data(
                sensor_id=sensor_id,
                start=start.isoformat(),
                duration=self._FORECAST_AHEAD,
                uom="W",
                resolution="PT5M",
            )
            series = ForecastSeries.from_response(response, self._FORECAST_STEP)
            if series is None:
                if sensor_id not in failing:
                    self.log(
                        f"No PV forecast from FlexMeasures for sensor {sensor_id}; "
                        "keeping what was fetched before.",
                        level="WARNING",
                    )
                    failing.add(sensor_id)
                continue
            if sensor_id in failing:
                self.log(f"PV forecast for sensor {sensor_id} fetched again.")
                failing.discard(sensor_id)
            forecasts[sensor_id] = series
        self._forecasts = forecasts
        self._forecast_failing = frozenset(failing)

    def _calculate_charger_impact(self) -> dict[int, float]:
        """Read actual charger power and distribute over the correct phase(s)."""
        impact = {1: 0.0, 2: 0.0, 3: 0.0}

        charger_power_state = self.get_state("sensor.charger_real_charging_power")
        if charger_power_state in (None, "unknown", "unavailable"):
            return impact

        try:
            charger_power = float(charger_power_state)
        except (TypeError, ValueError):
            return impact

        charger_phase = c.CHARGER_CONNECTED_TO_PHASE
        if charger_phase is None:
            # Phase not yet detected, default to L1
            charger_phase = 1

        if isinstance(charger_phase, list):
            # 3-phase charger: distribute evenly
            per_phase = charger_power / len(charger_phase)
            for p in charger_phase:
                impact[p] = per_phase
        else:
            # 1-phase charger: all on that phase
            impact[charger_phase] = charger_power

        return impact
