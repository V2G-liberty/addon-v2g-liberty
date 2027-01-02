"""Module to collect and monitor charge data at regular intervals."""

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Union

from appdaemon.plugins.hass.hassapi import Hass
from astral import Observer
from astral.sun import elevation as solar_elevation

from . import constants as c
from .grid_connection.power_tracker import PowerTracker
from .grid_connection.meter_energy import (
    interval_delta,
    normalise_to_kwh,
    sum_register_readings,
)
from .log_wrapper import get_class_method_logger
from .v2g_globals import get_local_now, time_ceil, time_round
from .event_bus import EventBus


class DataMonitor:
    """
    This class monitors data changes and collects charge metrics at regular intervals.

    It tracks:
    + Average charge power in kW
    + Availability of car and charger for automatic charging (% of time)
    + SoC of the car battery

    Power changes occur at irregular intervals (readings): usually about 15 seconds apart but
    sometimes hours. We derive a time series of readings with a regular interval (that is, with a
    fixed period): we chose 5 minutes.

    "Visual representation":
    Power changes:         |  |  |    || |                        |   | |  |   |  |
    5 minute intervals:     |                |                |                |
    epochs_of_equal_power: || |  |    || |   |                |   |   | |  |   |  |


    The availability is how much of the time of an interval (again 1/12th of an hour or 5min)
    the charger and car where available for automatic (dis-)charging.

    The State of Charge is a % that is a momentary measure, no calculations are performed as
    the SoC does not change very often in an interval.
    """

    event_bus: EventBus = None

    # CONSTANTS
    EMPTY_STATES = [None, "unknown", "unavailable", ""]
    # Solar elevation (degrees) below which a PV entity without a value counts
    # as an inverter that is off, 0 W, rather than as unknown. Many inverters
    # sleep before sunset and wake after sunrise; this low, the yield is
    # negligible.
    PV_OFF_BELOW_ELEVATION = 3.0
    # The part of an interval a term of the house load must be known for. An
    # average over a small part does not stand for the whole: a meter that
    # fails 10 s into an interval in which the car starts gave a house load
    # of -3.15 kW where it was 0.3 kW.
    MIN_COVERAGE = 0.9
    # A production (feed-in) channel without a value counts as 0 in the house
    # load when its last value was below this (kW), or when it never gave
    # one: a meter that only reports export while there is export, or an MQTT
    # sensor without a retained message. After a higher value it stays
    # unknown: counting a failure during feed-in as 0 would make the house
    # load kilowatts too high and look right. So a meter that becomes
    # unavailable right after feeding in leaves the house load of its phase
    # empty until it reports again; one that falls silent without becoming
    # unavailable keeps counting its last value (the tracker cannot tell).
    PRODUCTION_OFF_BELOW_KW = 0.05

    # App state priority: lower number = higher priority
    STATE_PRIORITY = {
        "error": 1,
        "not_connected": 2,
        "max_boost": 3,
        "charge": 4,
        "discharge": 4,
        "pause": 4,
        "automatic": 4,
        "unknown": 5,
    }

    # Mapping from HA charge_mode to app_state
    CHARGE_MODE_TO_APP_STATE = {
        "Max boost now": "charge",
        "Max discharge now": "discharge",
        "Stop": "pause",
        "Automatic": "automatic",
    }

    # Variables to help calculate average power over the last readings_resolution minutes
    current_power_since: datetime
    current_power: int = 0
    # Duration between two changes in power (epochs_of_equal_power) in seconds
    power_period_duration: int = 0

    # This variable is used to add "energy" of all the epochs_of_equal_power.
    # At the end of the fixed interval this is divided by the length of the interval to calculate
    # the average power in the fixed interval
    period_power_x_duration: int = 0

    # Total seconds that charger and car have been available in the current hour.
    current_availability: bool
    availability_duration_in_current_interval: int = 0
    un_availability_duration_in_current_interval: int = 0
    current_availability_since: datetime

    # State of Charge (SoC) of connected car battery. If not connected set to None.
    connected_car_soc: Union[int, None] = None

    # App state tracking variables
    _current_charger_state: Union[int, None] = None
    _current_charge_mode: str = ""
    _current_app_state: str = "unknown"
    _current_app_state_since: datetime
    _app_state_durations: dict

    evse_client_app: object = None
    # For persisting interval data to local SQLite database
    data_store = None
    # For subscribing to calendar_change events
    reservations_client = None
    hass: Hass = None

    # Grid monitoring: PowerTracker per phase per direction
    _grid_consumption_trackers: dict[int, PowerTracker]
    _grid_production_trackers: dict[int, PowerTracker]
    # PV monitoring: PowerTracker per configured solar panel, keyed on panel id
    _pv_trackers: dict[str, PowerTracker]
    # The power entity each PV tracker listens to, keyed on panel id
    _pv_entities: dict[str, str]
    # Scale factors to convert each entity's reported value to kW. Looked
    # up at setup from the entity's unit_of_measurement (W → 0.001, kW →
    # 1.0, MW → 1000). Used in the corresponding handler before passing
    # the value to the tracker.
    _grid_consumption_scales: dict[int, float]
    _grid_production_scales: dict[int, float]
    _pv_scales: dict[str, float]
    # Meter energy: last cumulative kWh totals, used as the baseline for the
    # per-interval delta. Loaded from the DB at init so a restart neither loses
    # nor double-counts energy. None until the first successful read.
    _meter_import_baseline: float | None = None
    _meter_export_baseline: float | None = None
    # The (import, export) registers those baselines are the sums of. None
    # until the first comparison.
    _meter_registers: tuple[list[str], list[str]] | None = None

    def __init__(self, hass: Hass, event_bus: EventBus):
        self.hass = hass
        self.__log = get_class_method_logger(module_name="data_monitor")
        self.event_bus = event_bus
        # Clearing and registering the PV listeners again waits on HA; two
        # runs at once could leave a listener that is never cancelled.
        self._pv_setup_lock = asyncio.Lock()

    async def initialize(self):
        self.__log("Initialising DataMonitor.")

        local_now = get_local_now()

        # State initialisation — must come before availability check
        self.connected_car_soc = None
        # The driver announces the charger state only when it changes, the
        # first time during its first poll, before this. Starting from None
        # recorded "automatic" for a car that is not connected, or a charger
        # in error, until the state changed: often hours.
        reported_state = getattr(self.evse_client_app, "reported_charger_state", None)
        self._current_charger_state = (
            reported_state
            if isinstance(reported_state, int) and not isinstance(reported_state, bool)
            else None
        )
        charge_mode = await self.hass.get_state("input_select.charge_mode")
        self._current_charge_mode = (
            charge_mode if charge_mode not in self.EMPTY_STATES else ""
        )
        self._app_state_durations = {}
        self._current_app_state = self._derive_app_state()
        self._current_app_state_since = local_now

        # Power related initialisation
        self.current_power_since = local_now
        self.power_period_duration = 0
        self.period_power_x_duration = 0
        # The driver reports the charger's power only when it changes, the
        # first time during its first poll. That comes before this, as
        # kick_off_settings starts the charger: after a restart while
        # charging, starting at 0 W would count 0 W until the power changed.
        reported = getattr(self.evse_client_app, "reported_charge_power", None)
        is_number = isinstance(reported, (int, float)) and not isinstance(
            reported, bool
        )
        self.current_power = reported if is_number else 0
        self.__log(
            f"At the start: charger power {self.current_power} W, "
            f"charger state {self._current_charger_state}."
        )

        # Availability — after state is initialised
        self.availability_duration_in_current_interval = 0
        self.un_availability_duration_in_current_interval = 0
        self.current_availability = await self.__is_available()
        self.current_availability_since = local_now
        await self.__record_availability(True)

        # Event listeners
        self.event_bus.add_event_listener(
            "charger_state_change", self._handle_charger_state_change
        )
        await self.hass.listen_state(
            self.__handle_charge_mode_change,
            "input_select.charge_mode",
            attribute="all",
        )
        self.event_bus.add_event_listener(
            "charge_power_change", self._process_power_change
        )
        self.event_bus.add_event_listener("soc_change", self._process_soc_change)
        self.event_bus.add_event_listener(
            "grid_settings_changed", self._on_grid_settings_changed
        )
        self.event_bus.add_event_listener(
            "solar_panels_changed", self._on_solar_panels_changed
        )

        # Reservation logging
        if self.reservations_client is not None:
            self.reservations_client.add_listener(
                "calendar_change", self._handle_calendar_change
            )

        # Grid monitoring listeners
        self._grid_consumption_trackers = {}
        self._grid_production_trackers = {}
        self._grid_consumption_scales = {}
        self._grid_production_scales = {}
        await self._setup_grid_listeners(local_now)

        # PV monitoring listeners
        self._pv_trackers = {}
        self._pv_scales = {}
        self._pv_entities = {}
        async with self._pv_setup_lock:
            await self._setup_pv_listeners(local_now)

        # Meter energy baseline — restore from the DB so the first interval
        # after a restart computes a correct delta (no loss, no double-count).
        if self.data_store is not None:
            (
                self._meter_import_baseline,
                self._meter_export_baseline,
            ) = self.data_store.get_last_meter_totals()
        self._meter_registers = self._configured_meter_registers()

        runtime = time_ceil(local_now, c.EVENT_RESOLUTION)
        await self.hass.run_every(
            self.__conclude_interval, runtime, c.FM_EVENT_RESOLUTION_IN_MINUTES * 60
        )

        self.__log("Completed initialising DataMonitor")

    async def _process_soc_change(self, new_soc: int, old_soc: int):
        if new_soc in self.EMPTY_STATES:
            # Sometimes the charger returns "Unknown" or "Undefined" or "Unavailable"
            self.connected_car_soc = None
            self._update_app_state()
            return

        if isinstance(new_soc, int):
            self.connected_car_soc = new_soc
        else:
            self.connected_car_soc = None
            self._update_app_state()
            return
        self._update_app_state()
        await self.__record_availability()

    async def __handle_charge_mode_change(self, entity, attribute, old, new, kwargs):
        """Handle changes in charge mode (eg automatic, stop, etc.)"""
        # Track charge_mode for app_state derivation
        new_state = new.get("state", "") if isinstance(new, dict) else str(new)
        if new_state not in self.EMPTY_STATES:
            self._current_charge_mode = new_state
            self._update_app_state()
        await self.__record_availability()

    async def _handle_charger_state_change(
        self, new_charger_state: int, old_charger_state: int, new_charger_state_str: str
    ):
        """Handle changes in charger (car) state (eg not_connected, idle, charging, error, etc.)
        Ignore states with string "unavailable", this is not a value related to the availability
        that is recorded here.
        """
        # Track charger state for app_state derivation
        if new_charger_state not in self.EMPTY_STATES:
            self._current_charger_state = new_charger_state
            self._update_app_state()

        if (
            old_charger_state in self.EMPTY_STATES
            or new_charger_state in self.EMPTY_STATES
        ):
            # Ignore state changes related to unavailable. These are not of influence on
            # availability of charger/car.
            return
        await self.__record_availability()

    async def _handle_calendar_change(self, v2g_events=None, v2g_args=None):
        """Write reservation snapshots to the local database.

        Called when the calendar changes. Each active (non-dismissed) reservation
        is logged as a snapshot in reservation_log.
        """
        if self.data_store is None or v2g_events is None:
            return

        timestamp = datetime.now(timezone.utc).isoformat()

        for event in v2g_events:
            if event == "un-initiated":
                continue
            if event.get("dismissed"):
                continue

            start = time_round(event["start"], c.EVENT_RESOLUTION)
            end = time_round(event["end"], c.EVENT_RESOLUTION)
            target_soc_pct = event.get("target_soc_percent")

            try:
                self.data_store.insert_reservation(
                    timestamp=timestamp,
                    start_timestamp=start.astimezone(timezone.utc).isoformat(),
                    end_timestamp=end.astimezone(timezone.utc).isoformat(),
                    target_soc_pct=(
                        float(target_soc_pct) if target_soc_pct is not None else None
                    ),
                )
            except Exception as e:
                self.__log(
                    f"Failed to write reservation to DB: {e}",
                    level="WARNING",
                )

    async def __record_availability(self, conclude_interval=False):
        """Record (non_)availability durations of time in current interval.
        Called at charge_mode_change and charger_status_change
        Use __conclude_interval argument to conclude an interval (without changing the availability)
        """
        if (
            self.current_availability != await self.__is_available()
            or conclude_interval
        ):
            local_now = get_local_now()
            duration = int(
                (local_now - self.current_availability_since).total_seconds() * 1000
            )

            if self.current_availability:
                self.availability_duration_in_current_interval += duration
            else:
                self.un_availability_duration_in_current_interval += duration

            if conclude_interval is False:
                self.current_availability = not self.current_availability

            self.current_availability_since = local_now

    def _derive_app_state(self) -> str:
        """Derive app_state from charger_state, charge_mode and SoC.

        Priority: error (1) > not_connected (2) > max_boost (3) > charge_mode-based (4).
        """
        # Priority 1: error
        if (
            self._current_charger_state is not None
            and self.evse_client_app is not None
            and self._current_charger_state in self.evse_client_app.ERROR_STATES
        ):
            return "error"

        # Priority 2: not_connected
        if (
            self._current_charger_state is not None
            and self.evse_client_app is not None
            and self._current_charger_state in self.evse_client_app.DISCONNECTED_STATES
        ):
            return "not_connected"

        # Priority 3: max_boost (SoC below minimum, independent of charge_mode)
        if (
            isinstance(self.connected_car_soc, int)
            and self.connected_car_soc < c.CAR_MIN_SOC_IN_PERCENT
        ):
            return "max_boost"

        # Priority 4: from charge_mode
        return self.CHARGE_MODE_TO_APP_STATE.get(self._current_charge_mode, "unknown")

    def _update_app_state(self):
        """Recalculate app_state and track duration of previous state."""
        new_state = self._derive_app_state()
        if new_state == self._current_app_state:
            return

        local_now = get_local_now()
        duration_ms = int(
            (local_now - self._current_app_state_since).total_seconds() * 1000
        )
        self._app_state_durations[self._current_app_state] = (
            self._app_state_durations.get(self._current_app_state, 0) + duration_ms
        )
        self._current_app_state = new_state
        self._current_app_state_since = local_now

    def _conclude_app_state(self) -> str:
        """Close current state, pick winner for this interval, and reset.

        Winner: highest priority state that occurred. If multiple states
        share the same priority, the one with the longest duration wins.
        """
        # Close out the current state
        local_now = get_local_now()
        duration_ms = int(
            (local_now - self._current_app_state_since).total_seconds() * 1000
        )
        self._app_state_durations[self._current_app_state] = (
            self._app_state_durations.get(self._current_app_state, 0) + duration_ms
        )

        # Pick winner
        winner = self._pick_winning_state()

        # Reset for next interval
        self._app_state_durations = {}
        self._current_app_state_since = local_now

        return winner

    def _pick_winning_state(self) -> str:
        """Pick the winning app_state from tracked durations.

        Highest priority (lowest number) wins. Among equal priority,
        the state with the longest duration wins.
        """
        if not self._app_state_durations:
            return "unknown"

        min_prio = min(
            self.STATE_PRIORITY.get(s, 99) for s in self._app_state_durations
        )
        candidates = {
            s: d
            for s, d in self._app_state_durations.items()
            if self.STATE_PRIORITY.get(s, 99) == min_prio
        }
        return max(candidates, key=candidates.get)

    # ── Grid monitoring ─────────────────────────────────────────────────

    @classmethod
    def _as_number(cls, state) -> float | None:
        """The state as a number; None when it is none (unavailable, unknown,
        empty or text)."""
        if state in cls.EMPTY_STATES:
            return None
        try:
            return float(state)
        except (TypeError, ValueError):
            return None

    async def _get_power_scale(self, entity_id: str) -> float | None:
        """Return the multiplier that converts the entity's reported value to kW.

        Reads the entity's ``unit_of_measurement`` — DSMR/inverter sensors
        often report in W, some integrations use kW, a few (large industrial
        setups) use MW. An unknown unit defaults to 1.0 (assume kW) with a
        WARNING so the user can spot misconfigured sensors.

        Returns None when the entity does not exist yet: the unit is then
        decided at its first value (see _resolve_scale). Assuming kW for an
        entity that only appears after start-up, as an emulated or late
        integration sensor does, would read its W values a thousandfold,
        and the fuse guard would clamp the charger on a phantom overload.
        """
        unit = await self.hass.get_state(entity_id, attribute="unit_of_measurement")
        if unit == "W":
            return 0.001
        if unit == "kW":
            return 1.0
        if unit == "MW":
            return 1000.0
        if await self.hass.get_state(entity_id) is None:
            self.__log(
                f"Entity {entity_id} is not present yet; its unit is read at "
                "its first value."
            )
            return None
        self.__log(
            f"Entity {entity_id} reports unit '{unit}', assuming kW.",
            level="WARNING",
        )
        return 1.0

    async def _resolve_scale(self, scales: dict, key, entity_id: str) -> float:
        """The scale for a channel, read now if it was unknown at setup."""
        scale = scales.get(key)
        if scale is None:
            scale = await self._get_power_scale(entity_id)
            if scale is None:
                # The entity just reported a value, so this cannot happen;
                # keep the old assumption rather than drop the sample.
                scale = 1.0
            scales[key] = scale
        return scale

    async def _setup_grid_listeners(self, local_now: datetime):
        """Register listen_state for each configured grid entity."""
        if not c.GRID_CONSUMPTION_ENTITIES:
            self.__log("Grid monitoring not configured, skipping.")
            return

        # Defensive init — tests may instantiate the monitor without going
        # through initialize(); the scales dicts must exist before use.
        if not hasattr(self, "_grid_consumption_scales"):
            self._grid_consumption_scales = {}
        if not hasattr(self, "_grid_production_scales"):
            self._grid_production_scales = {}
        # Tracks which (direction, phase) channels have already warned about a
        # negative reading, so the warning fires once per channel per session.
        if not hasattr(self, "_grid_negative_warned"):
            self._grid_negative_warned = {}
        # Handles of the registered listeners, kept so they can be cancelled and
        # re-registered when grid settings change (see _on_grid_settings_changed).
        if not hasattr(self, "_grid_listener_handles"):
            self._grid_listener_handles = []

        for i, entity_id in enumerate(c.GRID_CONSUMPTION_ENTITIES, start=1):
            self._grid_consumption_scales[i] = await self._get_power_scale(entity_id)
            # Unknown until the seed below or the first change.
            self._grid_consumption_trackers[i] = PowerTracker()
            handle = await self.hass.listen_state(
                self._handle_grid_consumption_change, entity_id, phase=i
            )
            self._grid_listener_handles.append(handle)

        for i, entity_id in enumerate(c.GRID_PRODUCTION_ENTITIES, start=1):
            self._grid_production_scales[i] = await self._get_power_scale(entity_id)
            self._grid_production_trackers[i] = PowerTracker()
            handle = await self.hass.listen_state(
                self._handle_grid_production_change, entity_id, phase=i
            )
            self._grid_listener_handles.append(handle)

        # A first sample per phase from the entities' current states. The
        # listeners only fire on a change, and a phase that never changes,
        # such as the charger's own phase while it idles, would otherwise
        # never reach the fuse guard or the reaction engine.
        for phase in sorted(self._grid_consumption_trackers):
            await self._seed_grid_phase(phase, local_now)

        self.__log(
            f"Grid monitoring started: {len(c.GRID_CONSUMPTION_ENTITIES)} "
            f"consumption + {len(c.GRID_PRODUCTION_ENTITIES)} production entities."
        )

    async def _seed_grid_phase(self, phase: int, local_now: datetime):
        """Feed the trackers of a phase with the entities' current states and
        publish the sample; nothing when neither state is a number."""
        readings = 0
        channels = (
            (
                c.GRID_CONSUMPTION_ENTITIES,
                self._grid_consumption_trackers,
                self._grid_consumption_scales,
            ),
            (
                c.GRID_PRODUCTION_ENTITIES,
                self._grid_production_trackers,
                self._grid_production_scales,
            ),
        )
        for entities, trackers, scales in channels:
            if phase > len(entities) or phase not in trackers:
                continue
            entity_id = entities[phase - 1]
            power = self._as_number(await self.hass.get_state(entity_id))
            if power is None:
                continue
            scale = await self._resolve_scale(scales, phase, entity_id)
            trackers[phase].update(power * scale, local_now)
            readings += 1
        if readings:
            self._emit_grid_power_sample(phase)

    async def _teardown_grid_listeners(self):
        """Cancel the registered grid listeners and reset grid state.

        Leaves the trackers/scales empty so a subsequent _setup_grid_listeners
        rebuilds them for the new entities.
        """
        for handle in getattr(self, "_grid_listener_handles", []):
            try:
                await self.hass.cancel_listen_state(handle)
            except Exception as e:
                self.__log(f"Failed to cancel a grid listener: {e}", level="WARNING")
        self._grid_listener_handles = []
        self._grid_consumption_trackers = {}
        self._grid_production_trackers = {}
        self._grid_consumption_scales = {}
        self._grid_production_scales = {}
        # Re-arm negative warnings for the freshly (re)configured sensors.
        self._grid_negative_warned = {}

    async def _on_grid_settings_changed(self, *args, **kwargs):
        """Re-register grid listeners after grid settings were saved.

        Grid settings changes only update the c.GRID_* constants; the listeners
        still point at the old entities. Tear them down and register on the new
        entities so monitoring (and the negative-value warning) works without an
        app restart.

        The old meter baseline goes first, before anything that can fail or
        wait: after a restart it would come back from the database.
        """
        self._forget_baseline_of_changed_registers()
        self.__log("Grid settings changed, re-registering grid listeners.")
        await self._teardown_grid_listeners()
        await self._setup_grid_listeners(get_local_now())

    async def _handle_grid_consumption_change(
        self, entity, attribute, old, new, kwargs
    ):
        """Called when a grid consumption entity changes state."""
        phase = kwargs.get("phase", 1)
        tracker = self._grid_consumption_trackers.get(phase)
        if not tracker:
            return
        power = self._as_number(new)
        if power is None:
            # Unknown until the next value, rather than the last one held.
            # No sample: the fuse guard notices the silence itself.
            tracker.update(None, get_local_now())
            return
        scale = await self._resolve_scale(self._grid_consumption_scales, phase, entity)
        power_kw = power * scale
        await self._warn_if_negative_grid_power("consumption", phase, entity, power_kw)
        tracker.update(power_kw, get_local_now())
        self._emit_grid_power_sample(phase)

    async def _handle_grid_production_change(self, entity, attribute, old, new, kwargs):
        """Called when a grid production entity changes state."""
        phase = kwargs.get("phase", 1)
        tracker = self._grid_production_trackers.get(phase)
        if not tracker:
            return
        power = self._as_number(new)
        if power is None:
            # As for consumption: unknown until the next value, no sample.
            tracker.update(None, get_local_now())
            return
        scale = await self._resolve_scale(self._grid_production_scales, phase, entity)
        power_kw = power * scale
        await self._warn_if_negative_grid_power("production", phase, entity, power_kw)
        tracker.update(power_kw, get_local_now())
        self._emit_grid_power_sample(phase)

    def _emit_grid_power_sample(self, phase: int):
        """Publish the signed net power on a phase (W, import positive) after
        either of its channels changed. The fuse guard works on these; a
        DSMR 5 meter gives one per second per phase."""
        consumption = self._grid_consumption_trackers.get(phase)
        production = self._grid_production_trackers.get(phase)
        consumption_kw = consumption.current_power if consumption else 0.0
        production_kw = production.current_power if production else 0.0
        self.event_bus.emit_event(
            "grid_power_sample",
            phase=phase,
            net_power_w=round((consumption_kw - production_kw) * 1000),
        )

    async def _warn_if_negative_grid_power(
        self, direction: str, phase: int, entity: str, power_kw: float
    ):
        """Warn (once per channel) when a grid entity reports negative power.

        Consumption and production are directional channels and should never be
        negative. A negative value means a bidirectional/net sensor was selected
        (e.g. a CT clamp that also sees the car feeding back) or the wrong sensor
        entirely. Log a WARNING and raise a persistent notification so the user
        can correct the sensor selection.
        """
        if not hasattr(self, "_grid_negative_warned"):
            self._grid_negative_warned = {}

        if power_kw >= 0:
            return

        key = (direction, phase)
        if self._grid_negative_warned.get(key):
            return
        self._grid_negative_warned[key] = True

        self.__log(
            f"Grid {direction} L{phase} ({entity}) reported negative power "
            f"({power_kw} kW), which points at a wrong or net sensor.",
            level="WARNING",
        )
        await self.hass.call_service(
            "persistent_notification/create",
            title="V2G Liberty: check your grid sensors",
            message=(
                "A grid sensor is reporting a negative value. Consumption and "
                "production sensors should never be negative, so this points at "
                "a wrong sensor selection. Please open the grid connection "
                "settings to check and correct your grid sensors."
            ),
            notification_id="grid_sensor_negative",
        )

    def _conclude_grid_interval(
        self,
        timestamp: str,
        local_now: datetime,
        charger_power_kw: float | None,
        pv_avg_by_panel: dict,
    ):
        """Conclude grid trackers, derive per-phase residential load, persist.

        Residential (net household) load per phase is the energy balance
        consumption - production + solar - charger, with solar and charger
        attributed to phases. When an attribution is unknown for a source that
        actually had power this interval, residential is left None for every
        phase -- we cannot know which phase to charge it to. A phase whose
        consumption, production or solar is unknown, or known for less than
        MIN_COVERAGE of the interval, gets None as well; production that is
        unknown may count as 0 (see PRODUCTION_OFF_BELOW_KW). The stored
        consumption and production are the averages over their known parts.
        """
        if not getattr(self, "_grid_consumption_trackers", None):
            return

        pv_by_phase, pv_unknown = self._pv_by_phase(pv_avg_by_panel)
        charger_by_phase, charger_unknown = self._charger_by_phase(charger_power_kw)
        unknown_attribution = pv_unknown or charger_unknown
        interval_seconds = c.FM_EVENT_RESOLUTION_IN_MINUTES * 60

        for phase in self._grid_consumption_trackers:
            cons_avg, cons_coverage = self._grid_consumption_trackers[
                phase
            ].conclude_with_coverage(local_now, interval_seconds)
            prod_tracker = self._grid_production_trackers.get(phase)
            prod_avg = None
            if prod_tracker:
                prod_avg, prod_coverage = prod_tracker.conclude_with_coverage(
                    local_now, interval_seconds
                )

            if unknown_attribution:
                residential = None
            else:
                if prod_tracker is None:
                    prod_term = 0.0  # no production entity: nothing fed back
                elif prod_coverage >= self.MIN_COVERAGE:
                    prod_term = prod_avg
                elif self._unknown_production_is_none(prod_tracker):
                    prod_term = round((prod_avg or 0.0) * prod_coverage, 3)
                else:
                    prod_term = None
                residential = self._residential_load(
                    cons_avg if cons_coverage >= self.MIN_COVERAGE else None,
                    prod_term,
                    pv_by_phase.get(phase, 0.0),
                    charger_by_phase.get(phase, 0.0),
                )

            if self.data_store is not None:
                self.data_store.insert_grid_interval(
                    timestamp, phase, cons_avg, prod_avg, residential
                )

    def _unknown_production_is_none(self, tracker: PowerTracker) -> bool:
        """Whether the unknown time of a production channel counts as no
        production, 0 kW, in the house load: its last value was about 0, or
        it never gave one (current_power is then 0.0)."""
        return tracker.current_power < self.PRODUCTION_OFF_BELOW_KW

    @staticmethod
    def _residential_load(
        consumption_kw: float | None,
        production_kw: float | None,
        pv_kw: float | None,
        charger_kw: float,
    ) -> float | None:
        """Net household load on one phase (energy balance).

        residential = consumption - production + solar - charger, where charger
        is signed (+charging / -discharging). Returns None when consumption,
        production or solar is unknown for the phase: counting it as 0 would
        give a load that looks right and is not.
        """
        if consumption_kw is None or production_kw is None or pv_kw is None:
            return None
        return round(consumption_kw - production_kw + pv_kw - charger_kw, 3)

    def _charger_by_phase(self, charger_power_kw: float | None):
        """Distribute the signed charger power (kW) over the phase(s) it is on.

        Returns ``(charger_by_phase, unknown_active)``. ``unknown_active`` is
        True only on a 3-phase grid when the charger phase is not known and the
        car actually drew/returned power this interval.
        """
        charger_by_phase: dict[int, float] = {}
        power = charger_power_kw or 0.0

        if c.GRID_PHASES == 1:
            charger_by_phase[1] = power
            return charger_by_phase, False

        phase = c.CHARGER_CONNECTED_TO_PHASE
        if isinstance(phase, list) and phase:
            per_phase = power / len(phase)
            for p in phase:
                charger_by_phase[p] = charger_by_phase.get(p, 0.0) + per_phase
        elif phase in (1, 2, 3):
            charger_by_phase[phase] = power
        elif power != 0:
            return charger_by_phase, True

        return charger_by_phase, False

    def _pv_by_phase(self, pv_avg_by_panel: dict):
        """Distribute concluded per-panel PV power (kW) over the phase(s).

        Returns ``(pv_by_phase, unknown_active)``. A phase with a panel whose
        power is unknown this interval maps to None. ``unknown_active`` is True
        only on a 3-phase grid when a 1-phase panel's phase is not known and it
        produced, or may have produced, this interval.
        """
        pv_by_phase: dict[int, float | None] = {}
        unknown_active = False

        for panel in c.SOLAR_PANELS:
            power = pv_avg_by_panel.get(panel.get("id"))

            if c.GRID_PHASES == 1:
                phases = [1]
            elif panel.get("phases") == 3:
                phases = [1, 2, 3]
            elif panel.get("connected_to_phase") in (1, 2, 3):
                phases = [panel["connected_to_phase"]]
            else:
                if power != 0:
                    unknown_active = True
                continue

            for p in phases:
                if power is None or pv_by_phase.get(p, 0.0) is None:
                    pv_by_phase[p] = None
                else:
                    pv_by_phase[p] = pv_by_phase.get(p, 0.0) + power / len(phases)

        return pv_by_phase, unknown_active

    # ── Meter energy (aggregate import/export from cumulative registers) ─

    async def _read_register_sum(self, entity_ids: list) -> float | None:
        """Read and sum the cumulative energy registers (kWh).

        Returns None when any register is missing or unavailable — a partial
        sum would corrupt the interval delta (a dropped tariff register would
        look like a meter reset).
        """
        readings = []
        for entity_id in entity_ids:
            full = await self.hass.get_state(entity_id, attribute="all")
            if not full:
                return None
            state = full.get("state")
            if state in (None, "", "unknown", "unavailable"):
                return None
            unit = (full.get("attributes") or {}).get("unit_of_measurement")
            readings.append(normalise_to_kwh(state, unit))
        return sum_register_readings(readings)

    @staticmethod
    def _configured_meter_registers() -> tuple[list[str], list[str]]:
        """The (import, export) registers, sorted: their order does not change
        the sum."""
        return (
            sorted(c.METER_CONSUMPTION_REGISTERS),
            sorted(c.METER_PRODUCTION_REGISTERS),
        )

    def _forget_baseline_of_changed_registers(self):
        """Drop the baseline of a direction whose registers changed, in memory
        and in the database. The sum of other registers says nothing about the
        energy since: an added register would book its whole reading, often
        thousands of kWh, as the energy of one interval."""
        previous = self._meter_registers
        self._meter_registers = self._configured_meter_registers()
        if previous is None:
            return
        changed = [
            direction
            for direction, old, new in zip(
                ("import", "export"), previous, self._meter_registers
            )
            if old != new
        ]
        if "import" in changed:
            self._meter_import_baseline = None
        if "export" in changed:
            self._meter_export_baseline = None
        for direction in changed:
            self.__log(f"The {direction} meter registers changed; counting anew.")
            if self.data_store is not None:
                self.data_store.forget_meter_totals(direction)

    async def _conclude_meter_interval(self, timestamp: str):
        """Derive per-interval import/export energy from the cumulative meter
        registers and persist it.

        Boundary-sampled via get_state (no high-frequency listeners): the
        interval energy is the register total now minus the previous boundary
        total. Meter resets and unavailable reads are handled by meter_energy;
        the cumulative totals are stored as the baseline for the next interval.
        """
        self._forget_baseline_of_changed_registers()
        if not c.METER_CONSUMPTION_REGISTERS and not c.METER_PRODUCTION_REGISTERS:
            return

        registers = self._configured_meter_registers()
        current_import = await self._read_register_sum(c.METER_CONSUMPTION_REGISTERS)
        current_export = await self._read_register_sum(c.METER_PRODUCTION_REGISTERS)
        if self._configured_meter_registers() != registers:
            # Changed while reading: these sums may be of the old registers.
            # The next interval spans this one.
            return

        import_kwh, import_reset = interval_delta(
            current_import, self._meter_import_baseline
        )
        export_kwh, export_reset = interval_delta(
            current_export, self._meter_export_baseline
        )
        if import_reset:
            self.__log(
                "Import meter register dropped below the previous total "
                "(meter reset?); re-baselining, skipping this interval.",
                level="WARNING",
            )
        if export_reset:
            self.__log(
                "Export meter register dropped below the previous total "
                "(meter reset?); re-baselining, skipping this interval.",
                level="WARNING",
            )

        # Advance the baseline whenever a fresh reading is available (normal and
        # reset cases). Keep the old baseline on unavailable so the next
        # successful read spans the gap and no energy is lost.
        if current_import is not None:
            self._meter_import_baseline = current_import
        if current_export is not None:
            self._meter_export_baseline = current_export

        if current_import is None and current_export is None:
            return  # nothing readable this interval

        if self.data_store is not None:
            self.data_store.insert_meter_interval(
                timestamp, import_kwh, export_kwh, current_import, current_export
            )

    # ── PV monitoring ──────────────────────────────────────────────────

    async def _setup_pv_listeners(self, local_now: datetime):
        """Register listen_state for each configured solar panel.

        Skips silently when no panels are configured (plan task 16 guard).
        """
        if not c.SOLAR_PANELS:
            self.__log("PV monitoring not configured, skipping.")
            return

        # Defensive init — see _setup_grid_listeners.
        if not hasattr(self, "_pv_scales"):
            self._pv_scales = {}
        if not hasattr(self, "_pv_entities"):
            self._pv_entities = {}
        # Kept so they can be cancelled and registered again when a panel is
        # saved or removed (see _on_solar_panels_changed).
        if not hasattr(self, "_pv_listener_handles"):
            self._pv_listener_handles = []

        for panel in c.SOLAR_PANELS:
            panel_id = panel.get("id")
            entity_id = panel.get("power_entity_id")
            if not panel_id or not entity_id:
                continue
            self._pv_scales[panel_id] = await self._get_power_scale(entity_id)
            tracker = PowerTracker()
            self._pv_trackers[panel_id] = tracker
            self._pv_entities[panel_id] = entity_id
            handle = await self.hass.listen_state(
                self._handle_pv_power_change, entity_id, panel_id=panel_id
            )
            self._pv_listener_handles.append(handle)
            # A first value from the current state. The listener only fires
            # on a change, and a value that holds, such as 0 W through the
            # night, would otherwise count as unknown until it changes.
            power = self._as_number(await self.hass.get_state(entity_id))
            if power is not None:
                scale = await self._resolve_scale(self._pv_scales, panel_id, entity_id)
                tracker.update(power * scale, local_now)

        self.__log(f"PV monitoring started: {len(self._pv_trackers)} panel(s).")

    async def _teardown_pv_listeners(self):
        """Cancel the registered PV listeners and forget the panels."""
        for handle in getattr(self, "_pv_listener_handles", []):
            try:
                await self.hass.cancel_listen_state(handle)
            except Exception as e:
                self.__log(f"Failed to cancel a PV listener: {e}", level="WARNING")
        self._pv_listener_handles = []
        self._pv_trackers = {}
        self._pv_scales = {}
        self._pv_entities = {}

    async def _on_solar_panels_changed(self, *args, **kwargs):
        """Register the PV listeners again after a panel was saved or removed.

        The listeners are registered at start-up only. Without this, a panel
        added while running has no tracker until a restart, and the house
        load of its phases is unknown until then; a removed panel would keep
        being recorded.
        """
        self.__log("Solar panels changed, re-registering PV listeners.")
        async with self._pv_setup_lock:
            await self._teardown_pv_listeners()
            await self._setup_pv_listeners(get_local_now())

    async def _handle_pv_power_change(self, entity, attribute, old, new, kwargs):
        """Called when a solar panel's power entity changes state."""
        panel_id = kwargs.get("panel_id")
        tracker = self._pv_trackers.get(panel_id)
        if not tracker:
            return
        power = self._as_number(new)
        if power is None:
            # Unknown until the next value, rather than the last one held;
            # what that means at night is decided in _conclude_pv_interval.
            tracker.update(None, get_local_now())
            return
        scale = await self._resolve_scale(self._pv_scales, panel_id, entity)
        tracker.update(power * scale, get_local_now())

    async def _conclude_pv_interval(self, timestamp: str, local_now: datetime) -> dict:
        """Conclude PV trackers, persist, and return concluded power per panel.

        A panel whose power was unknown for the whole interval gets None, a
        gap, except when the sun is low (see _sun_is_low): an inverter that
        is there but gives no value is then off, and produces nothing, also
        for the unknown part of an interval. An entity that does not exist
        stays a gap, day and night.

        Returns a dict ``panel_id -> avg_kw`` so the caller can attribute solar
        to phases for the residential-load calculation; a panel known for
        less than MIN_COVERAGE of the interval is None there, while the
        average over its known part is stored. With the sun low the unknown
        part counts as off, so both are the average over the whole interval.
        """
        pv_avg_by_panel: dict = {}
        if not getattr(self, "_pv_trackers", None):
            return pv_avg_by_panel

        sun_is_low = await self._sun_is_low()
        interval_seconds = c.FM_EVENT_RESOLUTION_IN_MINUTES * 60
        # Copies: the loop can wait on HA, and a re-registration of the
        # panels may replace or fill these in the meantime.
        trackers = list(self._pv_trackers.items())
        entities = dict(getattr(self, "_pv_entities", {}))
        for panel_id, tracker in trackers:
            avg_kw, coverage = tracker.conclude_with_coverage(
                local_now, interval_seconds
            )
            if coverage < self.MIN_COVERAGE and sun_is_low:
                entity_id = entities.get(panel_id)
                if entity_id and await self.hass.get_state(entity_id) is not None:
                    avg_kw = round((avg_kw or 0.0) * coverage, 3)
                    coverage = 1.0
            pv_avg_by_panel[panel_id] = (
                avg_kw if coverage >= self.MIN_COVERAGE else None
            )
            if self.data_store is not None:
                self.data_store.insert_pv_interval(timestamp, panel_id, avg_kw)
        return pv_avg_by_panel

    async def _sun_is_low(self) -> bool:
        """Whether the sun is below PV_OFF_BELOW_ELEVATION at the home.

        Worked out from Home Assistant's home location (AppDaemon's own sun
        times use the fixed location in appdaemon.yaml), so it does not
        depend on sun.sun, which an installation without default_config does
        not have. Without a location, or with (0, 0), the one Home Assistant
        has when it was never set, it falls back to sun.sun: its elevation,
        else its state; without sun.sun the sun is never low."""
        lat, lon = c.HA_LATITUDE, c.HA_LONGITUDE
        if (
            isinstance(lat, (int, float))
            and isinstance(lon, (int, float))
            and (lat, lon) != (0, 0)
        ):
            altitude = solar_elevation(Observer(lat, lon), get_local_now())
            return altitude < self.PV_OFF_BELOW_ELEVATION
        sun = await self.hass.get_state("sun.sun", attribute="all")
        if not isinstance(sun, dict):
            return False
        elevation = (sun.get("attributes") or {}).get("elevation")
        if isinstance(elevation, (int, float)):
            return elevation < self.PV_OFF_BELOW_ELEVATION
        return sun.get("state") == "below_horizon"

    # ── Charger power monitoring ───────────────────────────────────────

    async def _process_power_change(self, new_power: int):
        """Keep track of updated power changes within a regular interval."""
        if not isinstance(new_power, (int, float)):
            return
        local_now = get_local_now()
        duration = int((local_now - self.current_power_since).total_seconds())
        # The time since the last change was at the power until now, not at
        # the new one: 240 s at 0 W and then 60 s at 3700 W is 740 W.
        self.period_power_x_duration += duration * self.current_power
        self.power_period_duration += duration
        self.current_power_since = local_now
        self.current_power = new_power

    async def __conclude_interval(self, *args):
        """Conclude a regular interval.
        Called every c.FM_EVENT_RESOLUTION_IN_MINUTES minutes (usually 5 minutes)
        """

        await self._process_power_change(self.current_power)
        await self.__record_availability(True)
        app_state = self._conclude_app_state()

        # At initialise there might be an incomplete period,
        # duration must be not more than 5% smaller than readings_resolution * 60
        total_interval_duration = (
            self.availability_duration_in_current_interval
            + self.un_availability_duration_in_current_interval
        )
        if total_interval_duration > (c.FM_EVENT_RESOLUTION_IN_MINUTES * 60 * 0.95):
            # Power related processing
            average_power_kw = 0.0
            # If duration = 0 it is assumed it can be skipped. Also prevent division by zero.
            if self.power_period_duration != 0:
                # Calculate average power and convert from Watt to kilowatt
                average_power_kw = round(
                    self.period_power_x_duration / self.power_period_duration / 1000,
                    3,
                )

            # Availability related processing
            availability_pct = round(
                100
                * (
                    self.availability_duration_in_current_interval
                    / (total_interval_duration)
                ),
                2,
            )
            if availability_pct > 100.00:
                # Prevent reading > 100% (due to rounding)
                availability_pct = 100.00

            # SoC does not change very quickly, so we just read it at conclude time and do not do
            # any calculation.
            soc = self.connected_car_soc

            # Calculate energy from average power and interval duration
            energy_kwh = round(
                average_power_kw * c.FM_EVENT_RESOLUTION_IN_MINUTES / 60, 6
            )

            # Persist interval data to local database
            timestamp = await self._write_interval_to_db(
                energy_kwh, availability_pct, soc, app_state
            )

            # Persist PV + grid monitoring data. PV is concluded first so its
            # per-panel values can be attributed to phases for the residential
            # (net household) load derived in the grid conclusion.
            if timestamp is not None:
                local_now = get_local_now()
                pv_avg_by_panel = await self._conclude_pv_interval(timestamp, local_now)
                self._conclude_grid_interval(
                    timestamp, local_now, average_power_kw, pv_avg_by_panel
                )
                await self._conclude_meter_interval(timestamp)

            # Notify listeners (e.g. naive charging simulator).
            if timestamp is not None:
                self.event_bus.emit_event("interval_concluded", timestamp=timestamp)

            # Update homepage sensors with today's totals
            await self._emit_today_totals()

        else:
            self.__log(
                f"Period duration too short: {self.power_period_duration} s, "
                f"discarding this reading."
            )

        # Reset power values
        self.period_power_x_duration = 0
        self.power_period_duration = 0

        # Reset availability values
        self.availability_duration_in_current_interval = 0
        self.un_availability_duration_in_current_interval = 0

    async def _write_interval_to_db(
        self,
        energy_kwh: float,
        availability_pct: float,
        soc: Union[int, None],
        app_state: str,
    ) -> str | None:
        """Write a concluded interval to the local SQLite database.

        Returns the UTC timestamp of the written interval, or None on failure.
        """
        if self.data_store is None:
            return None

        # Timestamp = start of the interval that just concluded, in UTC.
        interval_end = time_round(get_local_now(), c.EVENT_RESOLUTION)
        interval_start = interval_end - timedelta(
            minutes=c.FM_EVENT_RESOLUTION_IN_MINUTES
        )
        timestamp = interval_start.astimezone(timezone.utc).isoformat()

        try:
            self.data_store.insert_interval(
                timestamp=timestamp,
                energy_kwh=energy_kwh,
                app_state=app_state,
                soc_pct=float(soc) if soc is not None else None,
                availability_pct=availability_pct,
            )
            return timestamp
        except Exception as e:
            self.__log(
                f"Failed to write interval to DB: {e}",
                level="WARNING",
            )
            return None

    async def _emit_today_totals(self):
        """Query today's aggregated data and emit an event for homepage sensors."""
        if self.data_store is None:
            return

        now = get_local_now()
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        today_end = today_start + timedelta(days=1)

        try:
            result = self.data_store.get_aggregated_data(
                start=today_start.astimezone(timezone.utc).isoformat(),
                end=today_end.astimezone(timezone.utc).isoformat(),
                granularity="days",
            )
        except Exception as e:
            self.__log(
                f"Failed to query today's totals: {e}",
                level="WARNING",
            )
            return

        if result:
            day = result[0]
            charge_kwh = day["charge_kwh"]
            charge_cost = day["charge_cost"]
            discharge_kwh = day["discharge_kwh"]
            discharge_revenue = day["discharge_revenue"]
        else:
            charge_kwh = 0.0
            charge_cost = 0.0
            discharge_kwh = 0.0
            discharge_revenue = 0.0

        self.event_bus.emit_event(
            "today_energy_update",
            charge_kwh=charge_kwh,
            charge_cost=charge_cost,
            discharge_kwh=discharge_kwh,
            discharge_revenue=discharge_revenue,
        )

    async def __is_available(self):
        """Check if car and charger are available for automatic charging."""
        # TODO:
        # How to take an upcoming calendar item in to account?
        is_evse_and_car_available = (
            self.evse_client_app.is_available_for_automated_charging()
        )
        if is_evse_and_car_available and self._current_charge_mode == "Automatic":
            if self.connected_car_soc in self.EMPTY_STATES:
                # SoC is unknown. Rare after previous check. Unknown would normally mean,
                # disconnected or error.
                # NOTE: 2024-12-12 version 0.4.3, this changed from assume availability to
                # no-availability.
                return False
            else:
                return self.connected_car_soc >= c.CAR_MIN_SOC_IN_PERCENT
        return False
