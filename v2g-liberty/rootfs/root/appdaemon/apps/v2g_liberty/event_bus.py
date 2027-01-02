"""A centralised Event Bus module"""

import time
import inspect
import asyncio
from pyee.asyncio import AsyncIOEventEmitter
from appdaemon.plugins.hass.hassapi import Hass
from .log_wrapper import get_class_method_logger


class EventBus(AsyncIOEventEmitter):
    """
    A centralized Event Bus for loosely coupled communication.

    Publishers (emitters) and subscribers (listeners) communicate
    via this event bus without directly knowing each other.

    ### List of Events:

    #### Charger / car related

    - `charger_communication_state_change`:
        - **Description**: Update charger communication status (is functional communication
          possible). Kept up to date with polling frequency.
        - **Emitted by** the charger driver (wallbox_quasar_1)
        - **Arguments**:
            - `can_communicate` (bool): communication possible or not.

    - `update_charger_info`:
        - **Description**: Update general info about the charger such as name, firmware,
        serial number, etc. Mainly for debugging, usually set at startup.
        - **Emitted by** the charger driver (wallbox_quasar_1)
        - **Arguments**:
            - `charger_info` (str): General charger info.

    - `soc_change`:
        - **Description**: Monitors changes in the car's state of charge (SoC).
          When the SoC value changes, this event is emitted with the new and old values.
        - **Emitted by** the charger driver (wallbox_quasar_1)
        - **Arguments**:
            - `new_soc` (int): The new state of charge value (1–100).
            - `old_soc` (int): The previous state of charge value (1–100).
            Note that both of these can be 'unknown'.
        - **Example**:
          ```python
          def _handle_soc_change(new_soc, old_soc):
              print(f"State of Charge changed from {old_soc}% to {new_soc}%")
          event_bus.add_event_listener("soc_change", _handle_soc_change)
          ```

    - `charge_power_change`:
        - **Description**: Monitors changes in the chargers actual (real) charge power.
        - **Emitted by** the charger driver (wallbox_quasar_1)
        - **Arguments**:
            - `new_power` (int): The new power value (-8000 - 8000) in Watt, can be 'unavailable'.

    - `charger_state_change`:
        - **Description**: Monitors changes in the chargers state (charging, idle, error etc.).
        - **Emitted by** the charger driver (wallbox_quasar_1)
        - **Arguments**:
            - `new_charger_state` (int): The new state of the charger, can 'unavailable'.
            - `old_charger_state` (int): The old (previous) state of the charger, can 'unavailable'.
            - `new_charger_state_str` (str): text version to show in directly, can be 'unavailable'.

    - `charger_control_change`:
        - **Description**: Whether the user has given control of the charger to its own
          app ("released"). V2G Liberty then only reads from the charger. Emitted on
          every change, and when the charger is initialised.
        - **Emitted by** the charger driver (wallbox_quasar_1; never evtec_bidipro)
        - **Arguments**:
            - `is_released` (bool): True while the charger's own app has control.

    - `charger_handover_busy_change`:
        - **Description**: Whether control of the charger is changing hands, which can
          take up to a minute, and longer when a SoC reading has to finish first.
          The UI blocks the charge modes meanwhile.
        - **Emitted by** main_app, also at every start (False)
        - **Arguments**:
            - `is_busy` (bool): True from the request until the charger has answered.

    - `discharge_refused`:
        - **Description**: The charger accepted the connection and the car is plugged in,
          but it refuses to discharge right now. Emitted on every refusal and again with
          `reason=None` as soon as a discharge is accepted or the car leaves, so a
          listener can show and clear a message. Not an error: the charger is behaving
          within its contract.
        - **Emitted by** the charger driver (evtec_bidipro)
        - **Arguments**:
            - `reason` (str | None): why, or None when it no longer applies. One of
              `session_not_bidirectional` (the session type does not permit V2G),
              `v2g_not_offered` (the station offers no discharge window right now) or
              `window_unknown` (the window has not been read yet).
            - `is_manual` (bool): True when the request came from the user pressing
              "Max discharge now", False when it came from the schedule. The user is
              standing there in the first case and deserves to hear about it at once.

    - `evse_polled`:
        - **Description**: Monitors every (modbus) polling action to evse, a "heart-beat" that can
          change in frequency. Mainly aimed at showing in the UI.
        - **Emitted by** the charger driver (wallbox_quasar_1)
        - **Arguments**:
            - `stop` (bool): If True stop the poll indicator, set text to "".

    - `is_car_connected`:
        - **Description**: Monitors if a car is connected to the charger. True means a
          car V2G Liberty may act upon: on a charger that identifies cars (EVtec) a
          car with a matching id, no id registered, or an id not readable yet; on any
          other charger every car. False on every disconnect, also of an unknown car.
        - **Emitted by** the charger drivers (wallbox_quasar_1, evtec_bidipro)
        - **Arguments**:
            - `is_car_connected` (bool): connected state.

    - `unknown_car_connected`:
        - **Description**: A car connected whose readable id differs from the registered
          one (c.CAR_EV_ID). Emitted instead of `is_car_connected=True`, and before the
          connect SoC refresh so its listener is queued first. The main app pauses
          automatic charging and notifies the user.
        - **Emitted by** the charger driver (evtec_bidipro; never wallbox_quasar_1)
        - **Arguments**:
            - `ev_id` (str): the id of the connected car.

    - `known_car_connected`:
        - **Description**: The counterpart of `unknown_car_connected`: the standing
          car is confirmed to be the registered one (or nothing is registered, so no
          car can be unknown). Only emitted on a definitive verdict, never while the
          id is still unreadable. The main app needs it to drop a persisted unknown-car
          verdict that a swap during a restart has made stale.
        - **Emitted by** the charger driver (evtec_bidipro; never wallbox_quasar_1)
        - **Arguments**:
            - `ev_id` (str): the id of the connected car; empty if none is registered.

    - `unknown_car_connected_state`:
        - **Description**: The app-wide state "an unknown car is standing at the
          charger" (see `unknown_car_connected`). True when the main app forces its
          Stop, False when the car leaves or gets registered. The pause-at-reconnect
          monitor must neither prompt nor count down while it is True.
        - **Emitted by** main_app
        - **Arguments**:
            - `is_unknown_car` (bool): whether an unknown car is standing.

    #### FlexMeasures related

    - `fm_connection_status`:
        - **Description**: Monitors if V2G Liberty can communicate with FlexMeasures.
        - **Emitted by** fm_client
        - **Arguments**:
            - `state` (str): connected state.

    - `schedule_request`:
        - **Description**: One request for a schedule and what came of it, for
          a recorder (dev tools). Emitted when the request is over, and only
          when something listens: a normal installation has no recorder.
        - **Emitted by** main_app
        - **Arguments**:
            - `sent_at` (datetime): when the request went out, local time.
            - `reason` (str): what asked for it, the source named to
              `set_next_action`: `timer` for the 15-minute refresh,
              `significant_soc_change`, `settings_change`, `initialise`,
              `handle_car_connect`, `deferred_schedule_request` (the request
              that follows one refused while another was in flight) and so
              on; `unknown` when no source was named.
            - `outcome` (str): what came of it.
                - `schedule`: a schedule came in and was put in force (its
                  timers set, its reaction rules handed to the engine).
                - `rejected`: a schedule came in and was turned away: the
                  charge mode was no longer Automatic, the car was gone, the
                  SoC was unknown, a boost to the minimum SoC was running, or
                  the schedule was incomplete (no values, duration or start)
                  or invalid. The timers and the rules stay as they were.
                - `error`: a schedule came in and processing it raised;
                  whether it is in force is not known (see the error log).
                - `none`: the request went out and no schedule came of it:
                  FlexMeasures gave none, or the request failed.
                - `not_sent`: nothing went out, the FlexMeasures client was
                  not ready (a start, before the login).
                - `waiting`: nothing went out, another request was still in
                  flight; fm_client asks again once that one is in.
            - `arrived_at` (datetime | None): when the schedule came in, just
              before it was processed.
            - `schedule_start` (str | None): the schedule's start, as served.
            - `has_rules` (bool): whether it carries reaction rules, put in
              force or not.

    #### Data / stats related

    - `today_energy_update`:
        - **Description**: Emitted after each 5-min interval conclusion with
          today's aggregated energy totals. Used to update homepage sensors.
        - **Emitted by** data_monitor
        - **Arguments**:
            - `charge_kwh` (float): Total energy charged today in kWh.
            - `charge_cost` (float): Total charge cost today in currency.
            - `discharge_kwh` (float): Total energy discharged today in kWh.
            - `discharge_revenue` (float): Total discharge revenue today in currency.

    - `interval_concluded`:
        - **Description**: Emitted after a 5-min interval has been written to
          the database. Used by the naive charging simulator to update its
          state in real-time, and by the reaction log to close and post its
          figures of that interval.
        - **Emitted by** data_monitor
        - **Arguments**:
            - `timestamp` (str): ISO 8601 UTC timestamp of the interval start.

    - `repairer_complete`:
        - **Description**: Emitted after the data repairer finishes a repair
          run (full or incremental). Used to trigger batch naive charging
          simulation over repaired/imported rows.
        - **Emitted by** data_repairer

    #### Grid connection related

    - `grid_power_sample`:
        - **Description**: A fresh reading of the signed net power on one phase
          of the grid connection, import positive, export negative. Emitted on
          every state change of a grid consumption or production entity (a
          DSMR 5 meter gives one per second per phase). Consumed by the fuse
          guard and the reaction engine.
        - **Emitted by** data_monitor
        - **Arguments**:
            - `phase` (int): 1, 2 or 3 (1 on a 1-phase grid).
            - `net_power_w` (int): consumption minus production on that phase, in W.

    - `fuse_guard_limit_change`:
        - **Description**: The fuse guard moved a standing limit without being
          asked: lowered on an overload of a phase the charger is on, raised
          again when the headroom came back, bounded by the blind bound when
          the meter went stale (a lower limit stays), or freed from it when
          the meter came back. The main app re-applies its outstanding power
          request within the new bound.
        - **Emitted by** fuse_guard
        - **Arguments**:
            - `charge_limit_w` (int): the most the charger may charge with, in W.
            - `discharge_limit_w` (int): the most it may discharge with, in W (magnitude).
            - `phase` (int | None): the phase that binds, None when none does.
            - `reason` (str): why, for logging.

    #### Reaction engine related

    - `reaction_sample`:
        - **Description**: The reaction engine's verdict on one meter sample,
          for the reaction log (recourse/reaction_log.py), which counts
          switches, writes, deviation and coverage for FlexMeasures, and for
          the dev tools' recorder. Emitted on every `grid_power_sample` the
          engine evaluates with rules installed, when something listens.
        - **Emitted by** reaction_engine
        - **Arguments**:
            - `time` (datetime): when the engine evaluated the sample, local
              time; milliseconds after the meter read it.
            - `phase` (int): the phase whose sample this was; the other
              phases still hold their previous values.
            - `deviation_w` (int): (meter - charger) - reference.
            - `raw_w` (int): the setpoint before the band.
            - `setpoint_w` (int): the setpoint after the band.
            - `plan_w`, `meter_w`, `charger_w` (int): the slot's plan, the
              meter and the charger's realised power.
            - `react` (float): the slot's share, 0 (follow the plan) to 1.
            - `reference_w` (int): the uncontrolled power the plan is
              balanced against, as served for the slot.
            - `band_lo_w`, `band_hi_w` (int): the band's outer ends: the
              lowest and highest power the slot allows.
            - `band_w` (tuple of (int, int)): the whole band, its ranges in
              ascending order, so the holes between them (the dead zone)
              are known too.

    #### Settings related

    - `grid_settings_changed`:
        - **Description**: Emitted after grid connection settings were saved
          successfully (consumption/production entities or phases changed).
          Used by data_monitor to tear down and re-register its grid listeners
          on the new entities without an app restart, and to count anew for
          meter registers that changed. Listeners read the new
          `c.GRID_*` constants directly, so no arguments are passed.
        - **Emitted by** v2g_globals

    - `charger_phase_changed`:
        - **Description**: Emitted after the charger's phase was saved: found
          by the phase detection or chosen in the charger settings. Used by
          the fuse guard to write its sensor at once, so the charger card
          stops warning without waiting for the guard's next tick. Listeners
          read `c.CHARGER_CONNECTED_TO_PHASE` directly, so no arguments are
          passed. Not emitted when saving the grid settings clears the phase:
          `grid_settings_changed` covers that.
        - **Emitted by** v2g_globals

    - `solar_panels_changed`:
        - **Description**: Emitted after a solar panel was saved (added or
          changed) or removed. Used by data_monitor to cancel its PV
          listeners and register them on the panels as they are now, without
          an app restart. Listeners read `c.SOLAR_PANELS` directly, so no
          arguments are passed.
        - **Emitted by** v2g_globals

    """

    def __init__(self, hass: Hass):
        super().__init__()
        self.hass = hass
        self.__log = get_class_method_logger(module_name="event_bus")
        self.__log("EventBus initialized successfully.")

    def emit_event(self, event, *args, **kwargs):
        """
        Emit (aka fire or publish) an event with associated arguments.
        Warns if no listeners are registered for the event.
        """
        try:
            listeners = self.listeners(event)
            if not listeners:
                self.__log(f"Event '{event}' has no listeners.", level="WARNING")

            for listener in listeners:
                # Sync listener wrapper
                def run_sync_listener(listener=listener):
                    start = time.perf_counter()
                    try:
                        listener(*args, **kwargs)
                    except Exception as e:
                        self.__log(
                            f"Error in listener {listener} for '{event}': {e}",
                            level="WARNING",
                        )
                    elapsed_ms = (time.perf_counter() - start) * 1000
                    if elapsed_ms > 200:
                        self.__log(
                            f"Listener {listener} for '{event}' took {elapsed_ms:.2f} ms"
                        )

                if inspect.iscoroutinefunction(listener):
                    # Async listener wrapper
                    async def run_async_listener(listener=listener):
                        try:
                            await listener(*args, **kwargs)
                        except Exception as e:
                            self.__log(
                                f"Error in async listener {listener} for '{event}': {e}",
                                level="WARNING",
                            )

                    asyncio.create_task(run_async_listener())
                else:
                    run_sync_listener()

        except Exception as e:
            self.__log(f"Error while emitting event '{event}': {e}", level="WARNING")

    def add_event_listener(self, event, f):
        """
        Add a listener for a specific event (aka subscribe).
        Warns if the listener is already registered.
        """
        self.__log(f"Adding listener for event '{event}': {f}")
        try:
            if f in self.listeners(event):
                self.__log(
                    f"Listener '{f}' is already registered for event '{event}'!",
                    level="WARNING",
                )
                return
            self.on(event, f)
        except Exception as e:
            self.__log(
                f"Error while adding listener to event '{event}': {e}", level="WARNING"
            )

    def remove_event_listener(self, event, f):
        """
        Remove a specific listener for an event (aka un-subscribe).
        Warns if the listener is not found.
        """
        self.__log(f"Removing listener for event '{event}': {f}")
        try:
            if f not in self.listeners(event):
                self.__log(
                    f"Listener '{f}' not found for event '{event}'. Skipping removal.",
                    level="WARNING",
                )
                return
            self.remove_listener(event, f)
        except Exception as e:
            self.__log(
                f"Error while removing listener from event '{event}': {e}",
                level="WARNING",
            )
